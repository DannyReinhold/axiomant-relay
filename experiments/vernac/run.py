#!/usr/bin/env python3
"""Replay a pinned Vernac ticket chain through Relay and save the complete traces."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import Request, urlopen


HERE = Path(__file__).resolve().parent
COMMIT = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE
    ).strip()


def verify_commit(repo, revision):
    if not isinstance(revision, str) or not COMMIT.fullmatch(revision):
        raise ValueError("Expected a complete Git commit ID")
    if git(repo, "cat-file", "-t", revision) != "commit":
        raise ValueError(f"{revision} is not a commit")
    return revision


class Relay:
    def __init__(self, base, key):
        self.base = base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def request(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        with urlopen(Request(self.base + path, data=data, headers=self.headers), timeout=15) as result:
            return json.load(result)

    def wait(self, run_id, timeout, save):
        deadline = time.monotonic() + timeout
        while True:
            run = self.request(f"/api/runs/{run_id}")
            save(run)
            if run["status"] in ("failed", "completed"):
                return run
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Relay run {run_id} still {run['status']}")
            time.sleep(min(1, remaining))


def write_json(path, value):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    pending.replace(path)


def run_ticket(relay, workflow, payload, result_dir, timeout):
    request = {"workflow": workflow, "mode": "test", "input": payload}
    write_json(result_dir / "request.json", request)
    started = time.monotonic()
    run_id = relay.request("/api/runs", request)["id"]
    write_json(result_dir / "run.json", {"id": run_id})
    print(f"{result_dir.name} · Relay run {run_id}", flush=True)
    run = relay.wait(run_id, timeout, lambda state: write_json(result_dir / "trace.json", state))
    model_events = [event["details"] for event in run["trace"] if event["kind"] == "model.responded"]
    return run, {
        "runId": run_id,
        "relayStatus": run["status"],
        "elapsedSeconds": round(time.monotonic() - started, 2),
        "modelResponses": len(model_events),
        "modelUsage": [event["usage"] for event in model_events if event.get("usage") is not None],
        "deniedToolCalls": sum(event["kind"] == "tool.denied" for event in run["trace"]),
    }


def run_local(args, model, payload, result_dir):
    harness = HERE.parents[1] / "examples" / "axiomant-harness" / "harness.py"
    write_json(result_dir / "request.json", {"model": model, "input": payload})
    ticket_file = result_dir / "ticket.json"
    write_json(ticket_file, payload["ticket"])
    output = result_dir / "harness"
    started = time.monotonic()
    with (result_dir / "harness.log").open("wb") as log:
        process = subprocess.run(
            [sys.executable, str(harness), "--repository", str(args.repository),
             "--base", payload["repository"]["baseCommit"], "--project", str(args.local_project),
             "--model", model, "--image", args.image, "--out", str(output), "--ticket", str(ticket_file)],
            stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout, check=False,
        )
    trace_file = output / "trace.jsonl"
    events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()] if trace_file.exists() else []
    responses = [event["value"] for event in events if event["kind"] == "model.responded"]
    status = "completed" if process.returncode == 0 else "failed"
    outputs = []
    if status == "completed":
        outputs = [json.loads(line) for line in (output / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    return {"status": status, "outputs": outputs}, {
        "harnessStatus": status,
        "elapsedSeconds": round(time.monotonic() - started, 2),
        "modelResponses": len(responses),
        "modelUsage": [value["usage"] for value in responses if value.get("usage") is not None],
    }


def accepted_commit(repo, run, base):
    # This field is a trusted runner artifact. Assistant message text is never parsed as evidence.
    final = run["outputs"][-1]
    artifact = final.get("artifact", {})
    if artifact.get("baseCommit") != base:
        raise ValueError("Runner artifact is missing or names a different base commit")
    commit = verify_commit(repo, artifact.get("commit"))
    if commit == base:
        raise ValueError("Runner produced no new commit")
    git(repo, "merge-base", "--is-ancestor", base, commit)
    return commit


def replay(relay, args, dataset, variant, workflow, root, initial, summary):
    completed = set()
    revision = initial
    verification_failed = False
    for ticket in dataset["tickets"]:
        row = {"ticket": ticket["id"]}
        summary["variants"][variant].append(row)
        if not set(ticket["dependsOn"]) <= completed:
            row["result"] = "dependency-blocked"
            write_json(root / "summary.json", summary)
            continue
        result_dir = (root / variant / ticket["id"]).resolve()
        result_dir.mkdir(parents=True)
        payload = {
            "experiment": dataset["id"],
            "scenario": dataset["scenario"],
            "toolchain": dataset["toolchain"],
            "architecture": dataset["architecture"],
            "ticket": ticket,
        }
        if args.repository:
            payload["repository"] = {"path": str(args.repository), "baseCommit": revision}
        try:
            if args.local_project:
                run, metrics = run_local(args, workflow, payload, result_dir)
            else:
                run, metrics = run_ticket(relay, workflow, payload, result_dir, args.timeout)
            row.update(metrics)
            if run["status"] != "completed":
                row["result"] = "workflow-failed"
            elif args.smoke:
                row["result"] = "smoke-completed"
                completed.add(ticket["id"])
            else:
                revision = accepted_commit(args.repository, run, revision)
                row.update(result="artifact-verified", commit=revision)
                if args.verifier:
                    with (result_dir / "verification.log").open("wb") as log:
                        verdict = subprocess.run(
                            [str(args.verifier), str(args.repository), revision, str(result_dir / "request.json")],
                            stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout, check=False,
                        )
                    row["verifierExitCode"] = verdict.returncode
                    row["result"] = "checks-passed" if verdict.returncode == 0 else "checks-failed"
                if row["result"] != "checks-failed":
                    completed.add(ticket["id"])
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            row.update(result="experiment-error", error=str(error))
            verification_failed = True
        write_json(root / "summary.json", summary)
    return not verification_failed and len(completed) == len(dataset["tickets"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="Relay revision or local harness model ID")
    parser.add_argument("--candidate", help="optional second Relay revision or local harness model ID")
    parser.add_argument("--out", type=Path, required=True, help="new directory for the report")
    parser.add_argument("--timeout", type=int, default=600, help="seconds per Relay run")
    parser.add_argument("--smoke", action="store_true", help="run without Git artifact verification")
    parser.add_argument("--repository", type=Path, help="shared Git object store available to runner and harness")
    parser.add_argument("--base", help="pinned starting commit for both variants")
    parser.add_argument("--verifier", type=Path, help="trusted executable receiving repository, commit and request JSON")
    parser.add_argument("--local-project", type=Path, help="execute through the local harness using this project configuration")
    parser.add_argument("--image", help="verification image for the local harness")
    args = parser.parse_args()
    if args.local_project and (args.smoke or not args.image):
        parser.error("--local-project requires Git inputs and --image")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.smoke and (args.repository or args.base or args.verifier):
        parser.error("--smoke cannot be combined with Git inputs or a verifier")
    if not args.smoke and not (args.repository and args.base):
        parser.error("provide --repository and --base, or use --smoke")
    key = os.environ.get("RELAY_ADMIN_KEY")
    if not key and not args.local_project:
        parser.error("set RELAY_ADMIN_KEY")

    if args.verifier:
        args.verifier = args.verifier.resolve(strict=True)
        if not args.verifier.is_file() or not os.access(args.verifier, os.X_OK):
            parser.error("--verifier must be an executable file")
    initial = None
    if args.repository:
        args.repository = args.repository.resolve()
        initial = verify_commit(args.repository, args.base)
    relay = Relay(os.environ.get("RELAY_URL", "http://127.0.0.1:8080"), key)
    dataset = json.loads((HERE / "tickets.json").read_text(encoding="utf-8"))
    variants = {"baseline": args.baseline}
    if args.candidate:
        variants["candidate"] = args.candidate
    args.out.mkdir(parents=True)
    write_json(args.out / "dataset.json", dataset)
    summary = {
        "dataset": dataset["id"],
        "mode": "local-harness" if args.local_project else "smoke" if args.smoke else "git-artifact",
        "baseCommit": initial,
        "workflows": variants,
        "variants": {variant: [] for variant in variants},
    }
    outcomes = [
        replay(relay, args, dataset, variant, workflow, args.out, initial, summary)
        for variant, workflow in variants.items()
    ]
    return 0 if all(outcomes) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
