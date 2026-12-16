"""Verification evidence for test-first execution."""

from pathlib import PurePosixPath
import re
import shlex


def acceptance_runner(command):
    executable = PurePosixPath(command[0]).name
    args = command[1:]
    if args[:2] == ["--no-install", "playwright"] and executable == "npx" and args[2:3] == ["test"]:
        return "playwright"
    if executable == "node" and args and args[0] == "--test":
        return "node"
    if executable == "npm" and (args[:1] == ["test"] or args[:2] == ["run", "test"]):
        return "npm"
    if (executable == "vitest" or executable == "npx" and "vitest" in args
            or executable == "node" and args and PurePosixPath(args[0]).name == "vitest.mjs"):
        if "run" in args:
            return "vitest"
    if executable == "pytest" or executable.startswith("python") and args[:2] == ["-m", "pytest"]:
        return "pytest"
    if executable.startswith("python") and args[:2] == ["-m", "unittest"]:
        return "unittest"
    if executable in ("mvn", "mvnw") and {"test", "verify"}.intersection(args):
        return "maven"
    return None


def plain_log(log):
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", log).replace("\\", "/")


def browser_evidence(log):
    log = plain_log(log)
    if not re.search(r"(?m)^Running \d+ tests? using ", log):
        return 0
    return sum(map(int, re.findall(r"(?m)^\s*(\d+) (?:passed|failed|flaky)\b", log)))


def acceptance_evidence(log):
    log = plain_log(log)
    browser_tests = browser_evidence(log)
    if browser_tests:
        return browser_tests
    counts = re.findall(r"(?m)^[#ℹ] tests (\d+)\s*$", log)
    if counts:
        skipped = re.findall(r"(?m)^[#ℹ] (?:skipped|todo) (\d+)\s*$", log)
        return max(0, int(counts[-1]) - sum(map(int, skipped)))
    summaries = re.findall(r"(?m)^\s*Tests\s+([^\n]*?)\((\d+)\)\s*$", log)
    if summaries:
        totals, count = summaries[-1]
        skipped = re.findall(r"(\d+) (?:skipped|todo)\b", totals)
        return max(0, int(count) - sum(map(int, skipped)))
    counts = re.findall(r"(?m)^Ran (\d+) tests? in ", log)
    if counts:
        skips = re.findall(r"\bskipped=(\d+)", log)
        return max(0, int(counts[-1]) - (int(skips[-1]) if skips else 0))
    counts = re.findall(r"Tests run: (\d+), Failures: \d+, Errors: \d+, Skipped: (\d+)", log)
    if counts:
        return max(int(total) - int(skips) for total, skips in counts)
    summaries = re.findall(r"(?m)^=+ ([^\n]+) in [\d.]+s =+\s*$", log)
    if summaries:
        return sum(map(int, re.findall(r"(\d+) (?:passed|failed|xpassed)\b", summaries[-1])))
    return 0


def uncovered_node_tests(command, test_paths):
    """Check that Node's explicit test selection includes the staged suites."""
    if acceptance_runner(command) != "node":
        return []
    args = command[2:]
    if any(arg.startswith("-") for arg in args):
        return list(test_paths)
    targets = [str(PurePosixPath(arg)) for arg in args]
    return [
        path for path in test_paths
        if not any(path == target or path.startswith(target + "/") for target in targets)
        and (targets or not re.search(r"(^|/)test/|(?:^|/|[._-])test\.[cm]?js$", path))
    ]


def uncovered_test_suites(command, test_paths, log):
    """Match changed suites against runner selection or reported suites."""
    runner = acceptance_runner(command)
    if runner == "node":
        return uncovered_node_tests(command, test_paths)
    log = plain_log(log)
    if runner == "npm":
        if re.search(r"(?m)^> (?:npx )?vitest\b", log):
            runner = "vitest"
        for line in log.splitlines():
            if line.startswith("> node --test"):
                try:
                    node_command = shlex.split(line[2:])
                except ValueError:
                    break
                return uncovered_node_tests(node_command, test_paths)
    missing = []
    for path in test_paths:
        if runner == "maven":
            shown = re.search(r"(?m)^.*?Running [^\n]*\b" + re.escape(PurePosixPath(path).stem) + r"\s*$", log)
        elif runner == "vitest":
            shown = re.search(r"(?m)(?<![\w./-])(?:\./)?" + re.escape(path) + r"\s+\(([1-9]\d*) tests?\b", log)
        elif runner == "unittest":
            shown = re.search(r"(?m)^test[^\n]*\([^\n]*\b" +
                              re.escape(PurePosixPath(path).stem) + r"\.", log)
        else:
            shown = re.search(r"(?m)(?<![\w./-])(?:\./)?" + re.escape(path) + r"(?=[: )\t]|$)", log)
        if not shown:
            missing.append(path)
    return missing
