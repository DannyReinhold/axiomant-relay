#!/usr/bin/env python3
"""Run the Axiomant planning chat and implementation workflow locally."""

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from urllib.request import Request, urlopen
import uuid


PROMPTS = json.loads(Path(__file__).with_name("workflows.json").read_text(encoding="utf-8"))
MAX_TEXT = 24000


def command(args, *, data=None, timeout=30):
    return subprocess.run(
        args, input=data, capture_output=True, timeout=timeout, check=True,
        encoding="utf-8", errors="replace",
    ).stdout


class Workspace:
    def __init__(self, path, image):
        self.path = path
        self.image = image

    def git(self, *args, data=None):
        return command(["git", "-C", str(self.path), *args], data=data)

    def verify(self):
        if not self.image:
            raise ValueError("Configure a trusted verification image with --image")
        args = [
            "docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
            "--pids-limit", "256", "--memory", "4g", "--read-only", "--tmpfs", "/tmp:rw",
            "--env", "HOME=/tmp", "--mount", f"type=bind,src={self.path},dst=/work,readonly",
            "--workdir", "/tmp", "--entrypoint", "/bin/sh", self.image, "-ec",
            "mkdir /tmp/project && cp -R /work/. /tmp/project/ && cd /tmp/project && "
            "java -version && mvn -o -B -Dmaven.repo.local=/opt/maven-repository verify",
        ]
        run = subprocess.run(args, capture_output=True, timeout=180, encoding="utf-8", errors="replace")
        return {"exitCode": run.returncode, "log": (run.stdout + run.stderr)[-MAX_TEXT:]}

    def changes(self, base):
        return self.git("diff", "--cached", "--no-renames", "--name-only", "-z", base).strip("\x00").split("\x00")

    def apply(self, patch, base, allowed, forbidden):
        self.git("apply", "--index", "--check", "-", data=patch)
        # Inspect the actual staged paths. Restore the exact previous index and tree on denial.
        before = self.git("write-tree").strip()
        self.git("apply", "--index", "-", data=patch)
        try:
            self.gate(base, allowed, forbidden)
        except (ValueError, subprocess.SubprocessError):
            self.git("read-tree", "--reset", "-u", before)
            raise
        return "Patch applied and path gate passed"

    def gate(self, base, allowed, forbidden):
        for path in filter(None, self.changes(base)):
            if not matches(path, allowed) or matches(path, forbidden):
                raise ValueError(f"Path gate denied {path}")
        for line in self.git("diff", "--cached", "--raw", "--no-renames", base).splitlines():
            if line.startswith(":") and line.split()[1] in {"120000", "160000"}:
                raise ValueError("Path gate denies new or changed symbolic links and submodules")


def matches(path, prefixes):
    return any(path == prefix.rstrip("/") or path.startswith(prefix.rstrip("/") + "/") for prefix in prefixes)


def tool(name, description, *parameters):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": {
            parameter: {"type": "string"} for parameter in parameters
        }, "required": list(parameters), "additionalProperties": False},
    }}


class Agent:
    def __init__(self, model, trace):
        self.model = model
        self.trace = trace
        self.endpoint = os.environ["RELAY_MODEL_ENDPOINT"]
        self.key = os.getenv("RELAY_MODEL_KEY")

    def event(self, role, kind, value):
        with self.trace.open("a", encoding="utf-8") as log:
            print(json.dumps({"role": role, "kind": kind, "value": value}, ensure_ascii=False), file=log)

    def run(self, role, context, tools):
        prompt = PROMPTS["planning"].get(role) or PROMPTS["implementation"][role]
        messages = [{"role": "system", "content": prompt}, {"role": "user", "content": json.dumps(context)}]
        for _ in range(16):
            body = {"model": self.model, "messages": messages}
            if tools:
                body["tools"] = [definition for definition, _ in tools.values()]
            headers = {"Content-Type": "application/json"}
            if self.key:
                headers["Authorization"] = f"Bearer {self.key}"
            self.event(role, "model.requested", body)
            request = Request(self.endpoint, json.dumps(body).encode(), headers)
            with urlopen(request, timeout=180) as response:
                result = json.load(response)
            message = result["choices"][0]["message"]
            visible = {key: message[key] for key in ("content", "tool_calls", "reasoning_content") if key in message}
            messages.append({"role": "assistant", **visible})
            self.event(role, "model.responded", {"message": visible, "usage": result.get("usage")})
            usage = result.get("usage")
            if usage:
                print(f"  [{role}] tokens: prompt={usage.get('prompt_tokens')} "
                      f"completion={usage.get('completion_tokens')} total={usage.get('total_tokens')}", flush=True)
            reasoning = message.get("reasoning_content")
            if reasoning:
                print(f"  [{role}] thinking: {reasoning}", flush=True)
            if not message.get("tool_calls"):
                return message.get("content") or ""
            for call in message["tool_calls"]:
                name = call["function"]["name"]
                self.event(role, "tool.proposed", call)
                try:
                    output = tools[name][1](**json.loads(call["function"]["arguments"]))
                except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
                    output = {"error": str(error)}
                self.event(role, "tool.result", {"name": name, "result": output})
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(output)})
        raise RuntimeError(f"{role} exhausted its model call budget")


def read_tools(workspace, base):
    def read(path):
        if not path or path.startswith("/") or ".." in PurePosixPath(path).parts:
            raise ValueError("Use a repository-relative path")
        return workspace.git("show", f":{path}")[:MAX_TEXT]

    return {
        "list_files": (tool("list_files", "List tracked files"), lambda: workspace.git("ls-files")[:MAX_TEXT]),
        "read_file": (tool("read_file", "Read a tracked file as text", "path"), read),
        "read_diff": (tool("read_diff", "Read the staged diff against the input commit"),
                      lambda: workspace.git("diff", "--cached", "--no-ext-diff", "--no-textconv", base)[:MAX_TEXT]),
    }


def plan(agent, workspace, base, project, history, drafts):
    tools = {}
    for name in ("ux", "security", "code-analysis"):
        worker = name

        def consult(question, worker=worker):
            context = {"question": question, "conversation": history, "project": project}
            return agent.run(worker, context, read_tools(workspace, base) if worker == "code-analysis" else {})

        name = "inspect_code" if name == "code-analysis" else f"consult_{name}"
        tools[name] = (tool(name, f"Ask the {worker} expert", "question"), consult)

    def draft(ticket_json):
        ticket = json.loads(ticket_json)
        if not isinstance(ticket, dict) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", ticket.get("id", "")):
            raise ValueError("Provide a structured ticket with a stable ID")
        if ticket.get("owner") not in project["owners"]:
            raise ValueError("Choose an owner declared in the project configuration")
        if not ticket.get("specification") or not ticket.get("acceptance") or not ticket.get("title"):
            raise ValueError("Include title, specification and acceptance criteria")
        drafts[ticket["id"]] = ticket
        return {"draft": ticket["id"], "awaitingOperatorApproval": True}

    tools["draft_ticket"] = (tool("draft_ticket", "Save a ticket draft for operator approval", "ticket_json"), draft)
    return agent.run("planner", {"project": project, "conversation": history, "drafts": drafts}, tools)


def implementation(agent, workspace, initial, project, ticket):
    owner = project["owners"][ticket["owner"]]
    all_tests = tuple(path for item in project["owners"].values() for path in item.get("tests", []))
    context = {"ticket": ticket, "project": project.get("brief", ""), "moduleKnowledge": owner.get("knowledge", "")}

    def write(role, base, allowed, forbidden, feedback):
        tools = read_tools(workspace, initial)
        tools["apply_patch"] = (
            tool("apply_patch", "Apply a unified Git patch subject to the role path policy", "patch"),
            lambda patch: workspace.apply(patch, base, allowed, forbidden),
        )
        tools["verify"] = (tool("verify", "Run the configured offline build"), workspace.verify)
        report = agent.run(role, {**context, "allowedPaths": allowed, "feedback": feedback}, tools)
        workspace.gate(base, allowed, forbidden)
        if not any(workspace.changes(base)):
            raise ValueError(f"{role} produced no changes")
        agent.event(role, "gate.passed", {"base": base, "paths": workspace.changes(base)})
        workspace.git("-c", "user.name=Relay Harness", "-c", "user.email=harness@localhost",
                      "-c", "core.hooksPath=/dev/null", "commit", "-m", f"{ticket['id']}: {role}")
        return workspace.git("rev-parse", "HEAD").strip(), report

    def review(role, preceding):
        verdict = {}

        def submit(decision, findings):
            valid = {"approve", "changes"}
            if role == "reviewer":
                valid.add("tests")
            if decision not in valid:
                raise ValueError(f"Choose one of {sorted(valid)}")
            verdict.update(decision=decision, findings=findings)
            return "Verdict recorded"

        tools = read_tools(workspace, initial)
        tools["submit_verdict"] = (tool("submit_verdict", "Record your decision and concrete findings", "decision", "findings"), submit)
        agent.run(role, {**context, "preceding": preceding}, tools)
        if not verdict:
            raise ValueError(f"{role} supplied no verdict")
        print(f"{role}: {verdict['decision']} — {verdict['findings']}")
        return verdict

    def check_build():
        result = workspace.verify()
        agent.event("verification", "build.completed", result)
        if result["exitCode"] != 0:
            raise ValueError("Build verification failed. See the trace.")

    if ticket.get("kind") == "bootstrap":
        if ticket["owner"] != project.get("bootstrapOwner"):
            raise ValueError("Bootstrap requires the configured bootstrap owner")
        commit, _ = write("bootstrap", initial, owner["implementation"], (), "")
        check_build()
        return commit

    test_base = initial
    feedback = ""
    for _ in range(3):
        test_commit, test_report = write("test-engineer", test_base, owner["tests"], (), feedback)
        verdict = review("test-reviewer", test_report)
        if verdict["decision"] != "approve":
            test_base = test_commit
            feedback = verdict["findings"]
            continue
        coder_base = test_commit
        feedback = ""
        for _ in range(3):
            commit, report = write("coder", coder_base, owner["implementation"], all_tests, feedback)
            workspace.gate(test_commit, owner["implementation"], all_tests)
            verdict = review("reviewer", report)
            if verdict["decision"] == "approve":
                check_build()
                return commit
            feedback = verdict["findings"]
            if verdict["decision"] == "tests":
                workspace.git("reset", "--hard", test_commit)
                test_base = test_commit
                break
            coder_base = commit
        else:
            raise ValueError("Implementation review budget exhausted")
    raise ValueError("Test review budget exhausted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--base", required=True, help="pinned Git commit")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--image", help="trusted JDK 25 and Maven image with cached Vernac dependencies")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ticket", type=Path, help="run one already approved ticket without chat")
    args = parser.parse_args()
    project = json.loads(args.project.read_text(encoding="utf-8"))
    repository = args.repository.resolve(strict=True)
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", args.base):
        parser.error("--base requires a full commit ID")
    args.out.mkdir(parents=True)
    agent = Agent(args.model, args.out / "trace.jsonl")
    base = args.base
    history = []
    drafts = {}
    approved = set()

    with tempfile.TemporaryDirectory(prefix="axiomant-harness-") as directory:
        path = Path(directory) / "workspace"
        command(["git", "clone", "--no-checkout", "--no-hardlinks", "--", str(repository), str(path)])
        workspace = Workspace(path, args.image)
        workspace.git("checkout", "--detach", base)

        def execute(ticket):
            nonlocal base
            workspace.git("reset", "--hard", base)
            commit = implementation(agent, workspace, base, project, ticket)
            ref = f"refs/relay/harness/{uuid.uuid4().hex}"
            workspace.git("push", "--", str(repository), f"{commit}:{ref}")
            result = {"artifact": {"baseCommit": base, "commit": commit}, "ref": ref, "ticket": ticket["id"]}
            with (args.out / "results.jsonl").open("a", encoding="utf-8") as file:
                print(json.dumps(result), file=file)
            print(json.dumps(result))
            approved.add(ticket["id"])
            base = commit

        if args.ticket:
            execute(json.loads(args.ticket.read_text(encoding="utf-8")))
            return
        print("Planner chat. /drafts lists drafts, /approve ID runs implementation, /quit exits.")
        while True:
            try:
                line = input("You> ").strip()
            except EOFError:
                break
            if line == "/quit":
                break
            if line == "/drafts":
                print(json.dumps(drafts, indent=2, ensure_ascii=False))
                continue
            if line.startswith("/approve "):
                key = line.split(maxsplit=1)[1]
                try:
                    ticket = drafts[key]
                    if key in approved or not set(ticket.get("dependsOn", [])) <= approved:
                        raise ValueError("Ticket already completed or dependencies are missing")
                    execute(ticket)
                except (KeyError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
                    workspace.git("reset", "--hard", base)
                    agent.event("harness", "implementation.failed", str(error))
                    print(f"Implementation failed: {error}")
                continue
            if line:
                history.append({"role": "operator", "text": line})
                answer = plan(agent, workspace, base, project, history, drafts)
                history.append({"role": "planner", "text": answer})
                print(f"Planner> {answer}")


if __name__ == "__main__":
    main()
