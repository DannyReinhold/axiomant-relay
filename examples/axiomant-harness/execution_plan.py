"""Validate the operator-facing execution proposal for a ticket."""

import re

from verification_contract import acceptance_runner


IMAGE_REFERENCE = re.compile(
    r"[a-z0-9][a-z0-9._/-]*(?::[a-zA-Z0-9_.-]+)?(?:@sha256:[0-9a-f]{64})?"
)
WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", re.IGNORECASE)


def validate_write_path(path, key="write"):
    if not isinstance(path, str) or not path or len(path) > 240:
        raise ValueError(f"Invalid {key} path")
    parts = path.split("/")
    if any(not part or part in (".", "..") or part.casefold() == ".git"
           or part.endswith((".", " ")) or WINDOWS_DEVICE.fullmatch(part)
           or re.search(r'[\\:*?"<>|\x00-\x1f\x7f-\x9f]', part) for part in parts):
        raise ValueError(f"Unsafe {key} path")
    return path


GATES = ("acceptance", "browser", "smoke", "regression", "quality")


def criterion_checks(ticket, *, required=False):
    result = {}
    seen = set()
    for criterion in ticket.get("acceptance") or []:
        if not isinstance(criterion, dict):
            if required:
                raise ValueError("Acceptance criteria need an ID and a verification object.")
            continue
        key = criterion.get("id")
        evidence = criterion.get("verification")
        if evidence is None and not required:
            continue
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("Use unique nonempty acceptance criterion IDs.")
        seen.add(key)
        if (not isinstance(evidence, dict) or evidence.get("gate") not in GATES
                or not isinstance(evidence.get("evidence"), str) or not evidence["evidence"].strip()):
            raise ValueError(f"{key} needs verification with a gate and concrete evidence.")
        description = " ".join(str(criterion.get(field, "")) for field in ("given", "when", "then"))
        if re.search(r"in (?:the |a )?browser|browser console|console (?:has no )?errors|horizontal scroll",
                     description, re.IGNORECASE) and evidence["gate"] != "browser":
            raise ValueError(f"{key} describes browser behavior and requires the browser gate.")
        result[key] = evidence
    return result


def browser_command(plan):
    command = plan.get("verificationCommand") or []
    return (plan.get("verificationChecks") or {}).get("browser") or (
        command if command and acceptance_runner(command) == "playwright" else None
    )


def playwright_config(command):
    if acceptance_runner(command) != "playwright":
        return None
    for index, arg in enumerate(command[3:], start=3):
        if arg in ("--config", "-c"):
            if index + 1 == len(command):
                raise ValueError("Playwright --config requires a path.")
            return validate_write_path(command[index + 1].removeprefix("./"), "Playwright config")
        if arg.startswith("--config="):
            return validate_write_path(arg.split("=", 1)[1].removeprefix("./"), "Playwright config")
    return None


def validate_bootstrap_criteria(ticket, *, required=False):
    evidence = criterion_checks(ticket, required=required)
    if ticket.get("kind") == "bootstrap" and any(item["gate"] == "browser" for item in evidence.values()):
        raise ValueError("Bootstrapping prepares tooling. Put browser acceptance criteria in a classic ticket "
                         "with a Test Engineer; it can depend on a setup-only bootstrap ticket.")
    return evidence


def validate_environment(value):
    """Describe prerequisites without embedding installation commands."""
    if not isinstance(value, dict) or set(value) - {"tools", "npmManifest"}:
        raise ValueError("environment accepts tools and npmManifest.")
    tools = value.get("tools", [])
    if not isinstance(tools, list) or len(tools) > 24 or any(
        not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,63}", name) for name in tools
    ):
        raise ValueError("environment.tools must be a list of executable names.")
    manifest = value.get("npmManifest")
    if manifest is not None and manifest != "package.json":
        raise ValueError("environment.npmManifest supports the project-root package.json.")
    return {**({"tools": list(dict.fromkeys(tools))} if tools else {}),
            **({"npmManifest": manifest} if manifest else {})}


def validated_execution_plan(value, ticket, image_override=None, *, workflow="classic"):
    if not isinstance(value, dict):
        raise ValueError("Execution proposal must be a JSON object")

    def paths(key):
        raw = value.get(key)
        if not isinstance(raw, list) or len(raw) > 40:
            raise ValueError(f"{key} must be a list of repository-relative paths")
        result = []
        for path in raw:
            result.append(validate_write_path(path, key))
        return list(dict.fromkeys(result))

    implementation = paths("implementation")
    tests = paths("tests")
    if not implementation:
        raise ValueError("The proposal needs at least one implementation path")
    bootstrap = ticket.get("kind") == "bootstrap"
    direct = workflow == "direct" or ticket.get("kind") == "direct"
    if bootstrap and tests:
        raise ValueError("Bootstrap uses implementation paths only; set tests to an empty list")
    if not bootstrap and not tests and not direct:
        raise ValueError("The proposal needs separate test paths for a regular ticket")

    for implementation_path in implementation:
        for test_path in tests:
            left, right = implementation_path.casefold(), test_path.casefold()
            if left == right or left.startswith(right + "/") or right.startswith(left + "/"):
                raise ValueError("Implementation and test scopes must not overlap")

    image = image_override if image_override is not None else value.get("image")
    if not isinstance(image, str) or not IMAGE_REFERENCE.fullmatch(image):
        raise ValueError("Provide a Docker image name or digest without flags")

    declared = validate_environment(ticket.get("environment", {}))
    environment = validate_environment(value.get("environment", declared))
    if declared and (declared.get("npmManifest") != environment.get("npmManifest")
                     or not set(declared.get("tools", ())) <= set(environment.get("tools", ()))):
        raise ValueError("The execution plan must carry forward the ticket environment.")
    command = validate_command(value.get("verificationCommand"))
    checks = value.get("verificationChecks", {})
    if not isinstance(checks, dict) or set(checks) - {"setup", "smoke", "regression", "quality", "browser"}:
        raise ValueError("Optional verificationChecks may contain setup, browser, smoke, regression and quality commands.")
    checks = {category: validate_command(args) for category, args in checks.items()}
    setup_paths = paths("setupPaths") if "setupPaths" in value else []
    if setup_paths and ("setup" not in checks or bootstrap or direct):
        raise ValueError("Inline setupPaths require a classic ticket and a setup check.")
    for path in setup_paths:
        if not any(path == scope or path.startswith(scope + "/") for scope in implementation):
            raise ValueError(f"Setup path {path} needs approved implementation write access.")
    if not bootstrap and not direct and command[:2] == ["sh", "-c"] and len(command) == 3:
        # Split this common proposal so the red gate reaches npm test and build runs on green.
        if re.fullmatch(r"npm run build\s*&&\s*npm (?:run )?test", command[2].strip()):
            command = ["npm", "test"]
            build = ["npm", "run", "build"]
            if checks.get("quality", build) != build:
                raise ValueError("List npm test as the primary command and preserve the build in verificationChecks.")
            checks["quality"] = build
    if not bootstrap and not direct and not acceptance_runner(command):
        raise ValueError("A test-first ticket requires a test runner in verificationCommand. "
                         "For project setup use a bootstrap ticket with a smoke check. "
                         "For acceptance tests use a supported offline runner and include the approved test paths.")
    if not bootstrap and not direct and acceptance_runner(command) == "node" and any(
            argument.startswith("-") for argument in command[2:]):
        raise ValueError("Use node --test followed by test files or directories, without test filters.")
    if not bootstrap and not direct and any(arg in (
            "--passWithNoTests", "--test-only", "--skipTests", "-DskipTests", "-Dmaven.test.skip=true"
    ) for arg in command[1:]):
        raise ValueError("Acceptance verification must run the full selected suite.")

    if "browser" in checks and acceptance_runner(checks["browser"]) != "playwright":
        raise ValueError("The browser gate needs an offline Playwright test command: npx --no-install playwright test.")
    available = set(checks)
    primary_runner = acceptance_runner(command)
    available.add("acceptance" if primary_runner else "smoke")
    if primary_runner == "playwright":
        playwright_config(command)
        available.add("browser")
    if "browser" in checks:
        playwright_config(checks["browser"])
    for key, verification in validate_bootstrap_criteria(ticket).items():
        if verification["gate"] not in available:
            raise ValueError(f"Acceptance criterion {key} requires the {verification['gate']} gate before approval.")
    if "browser" in available and not image.startswith("mcr.microsoft.com/playwright:") and image_override is None:
        raise ValueError("Propose a pinned Playwright browser image, or supply a configured browser image with --image.")

    return {"implementation": implementation, "tests": tests, "image": image,
            "verificationCommand": command, **({"verificationChecks": checks} if checks else {}),
            **({"setupPaths": setup_paths} if setup_paths else {}),
            **({"environment": environment} if environment else {})}


def validate_command(command):
    if (not isinstance(command, list) or not 1 <= len(command) <= 32
            or any(not isinstance(arg, str) or not arg.strip() or len(arg) > 4096
                   or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in arg)
                   for arg in command)
            or command[0].startswith("-")):
        raise ValueError("Verification commands must be lists of executable arguments")
    return command


def execution_project(ticket, proposal):
    owner = ticket["owner"]
    return {
        "owners": {owner: {key: proposal[key] for key in ("implementation", "tests")}},
        "bootstrapOwner": owner if ticket.get("kind") == "bootstrap" else None,
    }



def confirm_execution(ticket_id, *, allow_npm=None, read_line=None):
    question = (f"Run {ticket_id} and allow npm downloads for this project?"
                if allow_npm else f"Apply these settings and run {ticket_id}?")
    read_line = read_line or input
    while True:
        try:
            answer = read_line(question + " [Y/n] ").strip().casefold()
        except (EOFError, KeyboardInterrupt):
            return False
        if answer in ("", "y", "yes"):
            if allow_npm:
                allow_npm()
            return True
        if answer in ("n", "no"):
            return False
        print("Please enter y or n.")
