"""Role catalog and validation for the team workflow."""
from dataclasses import dataclass
import re

from verification_contract import acceptance_runner
from execution_plan import validate_command, validate_environment, validate_write_path, IMAGE_REFERENCE


@dataclass(frozen=True)
class Role:
    scope: str | None
    mission: str


ROLES = {
    "domain-expert": Role(None, "Own the domain model, vocabulary, business rules and MVP ticket sequence. "
                                "Define observable acceptance criteria and propose updates to domain knowledge."),
    "domain-reviewer": Role(None, "Independently review the domain concept against the confirmed brief. "
                                  "Check business rules, actors, state transitions and observable acceptance outcomes. "
                                  "Follow the scenario from given through when to then and check who acts next. "
                                  "Identify contradictions by ticket and criterion. Preserve confirmed product decisions. "
                                  "Approve when there are no material factual defects or contradictions."),
    "technical-expert": Role(None, "Own technology selection, architecture, integration contracts and the DV concept. "
                                   "Plan ordered assignments and their handoffs. Propose updates to architecture knowledge. "
                                   "Use DevOps for setup and manifests. Declare environment.tools and npmManifest "
                                   "when needed, with a matching image for browser checks. A future test fixture "
                                   "belongs after its author step. Use project-wide role scopes and specify files "
                                   "only where a handoff or check needs a concrete path. Keep each ticket small."),
    "coder": Role("source", "Own implementation across application layers. Preserve public contracts and approved tests. "
                            "Choose internal file boundaries and keep behavior consistent across layers."),
    "test-engineer": Role("tests", "Own observable acceptance and regression tests, test configuration and fixtures. "
                                   "Keep product behavior in production code and distinguish setup failure from valid red."),
    "test-reviewer": Role(None, "Review the author's test delta against the assigned scenarios. Check fixture reachability, "
                                "false positives, false negatives and meaningful red evidence."),
    "reviewer": Role(None, "Review the implementation delta for contract compliance, correctness and maintainability. "
                           "Use verification evidence and attach actionable findings."),
    "devops": Role("infrastructure", "Own build files, dependency manifests, containers, CI and reproducible bootstrap. "
                                     "Keep dependency preparation separate from offline verification."),
    "data-engineer": Role("source", "Own schema evolution, migrations, data invariants and recovery behavior. "
                                    "Specify compatibility assumptions and check rollback or forward recovery."),
    "integration-engineer": Role("source", "Own adapters, external interfaces and contract compatibility. "
                                           "Handle timeouts, versioning and failure semantics."),
    "ux-designer": Role("design", "Own interaction flows, UI states, accessibility requirements and design artifacts."),
    "accessibility-reviewer": Role(None, "Review keyboard access, focus, semantics and observable accessibility evidence."),
    "security-reviewer": Role(None, "Review trust boundaries, permissions, secrets and defensive mitigations. "
                                    "Report findings and corrective guidance without developing exploits."),
    "architecture-reviewer": Role(None, "Review boundaries, dependency direction, compatibility and architecture decisions."),
    "performance-engineer": Role("tests", "Own reproducible benchmarks and performance regression evidence."),
    "documentation-writer": Role("documentation", "Own user and developer documentation. Verify commands against the delivery."),
    "release-engineer": Role("infrastructure", "Own release artifacts, build reproducibility and deployment configuration. "
                                               "Escalate real external publishing or deployment decisions."),
    "product-reviewer": Role(None, "Check the delivered user journey and stated outcomes against the assigned domain criteria."),
}

DEFAULT_SCOPES = {
    "source": ("src",),
    "tests": ("tests",),
    "design": ("design",),
    "documentation": ("docs", "README.md", "CHANGELOG.md", "CONTRIBUTING.md"),
    "infrastructure": (".github", "scripts", "Dockerfile", ".dockerignore", ".gitignore", "compose.yaml",
                       "docker-compose.yml", "Makefile", "package.json", "package-lock.json", "pnpm-lock.yaml",
                       "yarn.lock", "vite.config.js", "vite.config.ts", "tsconfig.json", "pom.xml",
                       "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
                       "gradlew", "gradlew.bat", "gradle", "pyproject.toml", "requirements.txt", "uv.lock"),
}
CORE_REVIEWERS = {"test-reviewer", "reviewer", "accessibility-reviewer", "security-reviewer",
                  "architecture-reviewer", "product-reviewer"}
PLANNING_ROLES = {"domain-expert", "domain-reviewer", "technical-expert"}
DIRECTORY_ROOTS = {"src", "tests", "design", "docs", "scripts", ".github", "gradle"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def role_prompt(role):
    return ROLES[role].mission + (
        " Use the assigned context and relevant ownership notes. Keep handoffs factual and concise. "
        "Only use tools provided by the harness. A phase succeeds only through its submission tool."
    )


def required_text(value, label, limit=5000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{label} must be nonempty text of at most {limit} characters.")
    return value.strip()


def identifier(value, label):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError(f"Invalid {label}.")
    return value


def sequence(value, label, limit=40):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"{label} must be a list of at most {limit} items.")
    return value


def scope_paths(role, project=None):
    scope = ROLES[role].scope
    if scope is None:
        return ()
    configured = (project or {}).get("teamScopes", {})
    if not isinstance(configured, dict) or set(configured) - set(DEFAULT_SCOPES):
        raise ValueError("teamScopes must map the known activities to top-level write scopes.")
    paths = configured.get(scope, DEFAULT_SCOPES[scope])
    if not isinstance(paths, (tuple, list)) or not paths:
        raise ValueError(f"{scope} must have at least one configured top-level write scope.")
    result = []
    for path in paths:
        path = validate_write_path(path)
        if "/" in path or path.casefold() == ".axiomant":
            raise ValueError("Team write scopes must name top-level directories or root files.")
        if path not in result:
            result.append(path)
    return tuple(result)


def directory_scope(path, project=None):
    custom = (project or {}).get("teamDirectories", [])
    if not isinstance(custom, list) or any("/" in validate_write_path(item) for item in custom):
        raise ValueError("teamDirectories must name top-level directories.")
    return path in DIRECTORY_ROOTS or path in custom


def within(path, roots, project=None):
    return any(path == root or (directory_scope(root, project) and path.startswith(root + "/")) for root in roots)


def concept_schema(criteria=None):
    """Expose the actual payload as tool parameters, including its local ID enum."""
    def string(description=""):
        return {"type": "string", "description": description}

    def array(items):
        return {"type": "array", "items": items}

    def obj(properties, required=()):
        return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}

    if criteria is None:
        acceptance = obj({key: string() for key in ("given", "when", "then")}, ("given", "when", "then"))
        ticket = obj({"id": string(), "title": string(), "specification": string(), "userOutcome": string(),
                      "acceptance": array(acceptance), "dependsOn": array(string()),
                      "knowledge": string("Domain knowledge as one Markdown string.")},
                     ("id", "title", "specification", "userOutcome", "acceptance", "knowledge"))
        return obj({"tickets": array(ticket)}, ("tickets",))

    artifact = obj({"id": string(), "contract": string(),
                    "path": string("Repository-relative path. Omit for a report."),
                    "pathKind": {**string("file for one file, directory for a module tree."), "enum": ["file", "directory"]}},
                   ("id", "contract"))
    step = obj({
        "id": string(), "role": {**string(), "enum": sorted(set(ROLES) - PLANNING_ROLES | {"verification"})},
        "task": string(), "done": string("Free-text completion conditions."),
        "inputs": array(string("An artifact ID from an earlier step.")), "outputs": array(artifact),
        "covers": array({**string("An existing acceptance criterion ID."), "enum": sorted(criteria)}),
        "reviews": string("The earlier author step ID."),
        "command": array(string("One argv token.")),
        "requiresFiles": array(string()), "expected": {**string(), "enum": ["red", "green"]},
        "onFailure": string("The earlier author step that can repair this check."),
    }, ("id", "role", "task", "done", "outputs"))
    environment = obj({"tools": array(string()), "npmManifest": {**string(), "enum": ["package.json"]}})
    return obj({"architecture": string("Architecture concept as one Markdown string."),
                "knowledge": string("Architecture knowledge as one Markdown string."),
                "image": string("Docker image. Omit for a plan without verification."),
                "environment": environment, "steps": array(step)},
               ("architecture", "knowledge", "steps"))


def inferred_test_coverage(steps, missing):
    """Route a test author's criteria to the unique green check consuming its suite."""
    candidates = {}
    gates = [step for step in steps if step["role"] == "verification"
             and step["expected"] == "green" and not step["covers"]
             and acceptance_runner(step["command"])]
    for author in steps:
        if author["role"] != "test-engineer" or not author["covers"]:
            continue
        files = [artifact for artifact in author["outputs"] if "path" in artifact]
        if not files:
            continue
        for gate in gates:
            if all(artifact["id"] in gate["inputs"] and artifact["path"] in gate["requiresFiles"]
                   for artifact in files):
                for criterion in missing.intersection(author["covers"]):
                    candidates.setdefault(criterion, set()).add(gate["id"])
    return {criterion: next(iter(targets)) for criterion, targets in candidates.items() if len(targets) == 1}


class MissingCoverage(ValueError):
    def __init__(self, missing, steps):
        self.missing = sorted(missing)
        self.steps = steps
        evidence_steps = [step["id"] for step in steps if step["role"] in CORE_REVIEWERS | {"verification"}]
        super().__init__("Missing acceptance evidence for " + ", ".join(self.missing) +
                         ". Put these IDs in covers on the specific verification or review step that proves them. "
                         "Available evidence steps: " + (", ".join(evidence_steps) or "none"))


def validate_technical(value, project=None, existing=(), criteria=(), *, existing_directories=()):
    existing_directories = tuple(existing_directories)
    if not isinstance(value, dict):
        raise ValueError("Submit a technical concept object.")
    architecture = required_text(value.get("architecture"), "architecture")
    image = value.get("image")
    if image is not None and (not isinstance(image, str) or not IMAGE_REFERENCE.fullmatch(image)):
        raise ValueError("Choose a concrete Docker image.")
    environment = validate_environment(value.get("environment", {}))
    steps = []
    outputs = {}
    seen = {}
    existing = set(existing)
    covered = set()
    owners = {}
    required_paths = set()
    for raw in sequence(value.get("steps"), "steps"):
        if not isinstance(raw, dict):
            raise ValueError("Each step must be an object.")
        key = identifier(raw.get("id"), "step ID")
        role = raw.get("role")
        if key in seen or not isinstance(role, str) or role not in {*ROLES, "verification"} - PLANNING_ROLES:
            raise ValueError(f"Duplicate step or unknown execution role: {key} ({role}).")
        inputs = sequence(raw.get("inputs", []), f"{key}.inputs")
        if any(not isinstance(item, str) or item not in outputs for item in inputs):
            raise ValueError(f"{key} may only consume artifacts produced by earlier steps.")
        step = {"id": key, "role": role, "task": required_text(raw.get("task"), f"{key}.task"),
                "done": required_text(raw.get("done"), f"{key}.done"), "inputs": inputs}
        if "criteria" in raw:
            raise ValueError(f"{key}.criteria is unsupported (received {repr(raw['criteria'])[:180]}). "
                             "Use done for free text and covers for these IDs: "
                             + ", ".join(sorted(criteria)))
        covers = sequence(raw.get("covers", []), f"{key}.covers")
        for criterion in covers:
            if not isinstance(criterion, str) or criterion not in criteria:
                raise ValueError(f"{key}.covers contains {criterion!r}. Allowed acceptance IDs: "
                                 + ", ".join(sorted(criteria)))
        step["covers"] = covers
        if role == "verification" or role in CORE_REVIEWERS:
            covered.update(covers)
        if role != "verification" and ROLES[role].scope:
            for path in scope_paths(role, project):
                previous_scope = owners.setdefault(path.casefold(), ROLES[role].scope)
                if previous_scope != ROLES[role].scope:
                    raise ValueError(f"Different activities have overlapping write access to {path}.")
        if role == "verification":
            if not image:
                raise ValueError("A verification step needs a Docker image.")
            step["command"] = validate_command(raw.get("command"))
            required = sequence(raw.get("requiresFiles", []), f"{key}.requiresFiles")
            produced = [outputs[item] for item in inputs if "path" in outputs[item]]
            for path in required:
                validate_write_path(path)
                if path in existing or any(path.startswith(root + "/") for root in existing_directories):
                    continue
                if any((artifact["path"] == path and artifact.get("pathKind") != "directory")
                       or (artifact.get("pathKind") == "directory" and path.startswith(artifact["path"] + "/"))
                       for artifact in produced):
                    continue
                # Migrate saved untyped outputs when a consumer explicitly needs a child file.
                parent = next((artifact for artifact in produced if "pathKind" not in artifact
                               and artifact["path"] not in required_paths and artifact["path"] not in required
                               and path.startswith(artifact["path"] + "/")
                               and any(directory_scope(root, project) and
                                       (artifact["path"] == root or artifact["path"].startswith(root + "/"))
                                       for root in scope_paths(seen[artifact["producer"]], project))), None)
                if parent is not None:
                    parent["pathKind"] = "directory"
                    continue
                raise ValueError(f"{key} needs {path} before it runs. Consume its producer's file or directory artifact.")
            required_paths.update(required)
            step["requiresFiles"] = required
            expected = raw.get("expected", "green")
            if expected not in ("green", "red") or (expected == "red" and not acceptance_runner(step["command"])):
                raise ValueError(f"{key} needs a supported test runner to verify expected red.")
            step["expected"] = expected
            if "onFailure" in raw:
                author = raw["onFailure"]
                if not isinstance(author, str) or author not in seen or not ROLES[seen[author]].scope:
                    raise ValueError(f"{key}.onFailure must name an earlier author step.")
                if not any(outputs[item]["producer"] == author for item in inputs):
                    raise ValueError(f"{key} must consume an artifact from the author receiving failures.")
                step["onFailure"] = author
        if role in CORE_REVIEWERS:
            author = raw.get("reviews")
            if not isinstance(author, str) or author not in seen or not ROLES[seen[author]].scope:
                raise ValueError(f"{key}.reviews must name an earlier author step.")
            if role == "test-reviewer" and seen[author] not in ("test-engineer", "performance-engineer"):
                raise ValueError("Test Reviewer must review a test author.")
            author_outputs = [name for name, artifact in outputs.items() if artifact["producer"] == author]
            if not any(item in author_outputs for item in inputs):
                if len(author_outputs) != 1:
                    raise ValueError(f"{key} must consume an artifact from {author}. Available artifacts: "
                                     + ", ".join(author_outputs))
                step["inputs"] = [*inputs, author_outputs[0]]
            step["reviews"] = author
        deliverables = []
        for output in sequence(raw.get("outputs"), f"{key}.outputs"):
            if not isinstance(output, dict):
                raise ValueError("Use structured artifact declarations.")
            name = identifier(output.get("id"), "artifact ID")
            if name in outputs:
                raise ValueError(f"Duplicate artifact {name}.")
            item = {"id": name, "contract": required_text(output.get("contract"), f"{name}.contract"),
                    "producer": key}
            if "path" in output:
                path = validate_write_path(output["path"])
                if role == "verification" or not within(path, scope_paths(role, project), project):
                    raise ValueError(f"{role} cannot deliver {path} within its project write scope.")
                if "pathKind" in output:
                    kind = output["pathKind"]
                    if kind not in ("file", "directory"):
                        raise ValueError(f"{name}.pathKind must be file or directory.")
                    if kind == "directory" and not any(directory_scope(root, project) and
                            (path == root or path.startswith(root + "/")) for root in scope_paths(role, project)):
                        raise ValueError(f"{name} needs directory write access for {path}.")
                    item["pathKind"] = kind
                item["path"] = path
            elif "pathKind" in output:
                raise ValueError(f"{name}.pathKind requires a path.")
            outputs[name] = item
            deliverables.append(item)
        if not deliverables:
            raise ValueError(f"{key} must deliver at least one named artifact.")
        step["outputs"] = deliverables
        steps.append(step)
        seen[key] = role
    if not steps:
        raise ValueError("Plan at least one execution step.")
    missing = set(criteria) - covered
    inferred = inferred_test_coverage(steps, missing)
    for step in steps:
        extra = sorted(criterion for criterion, target in inferred.items() if target == step["id"])
        if extra:
            step["covers"].extend(extra)
            step["inferredCoverage"] = extra
    missing -= inferred.keys()
    knowledge = required_text(value.get("knowledge"), "architecture knowledge")
    if missing:
        raise MissingCoverage(missing, steps)
    return {"architecture": architecture, "image": image, "environment": environment, "steps": steps,
            "knowledge": knowledge}


def knowledge_paths(ticket_id):
    return [f".axiomant/knowledge/{area}/{ticket_id}.md" for area in ("domain", "architecture")]


def proposal_for_team(ticket, project=None, image_override=None):
    """Build the approval view from the validated role assignments."""
    concept = ticket["team"]
    scopes = {"implementation": [], "tests": []}
    commands = {}
    for step in concept["steps"]:
        role = step["role"]
        if role == "verification":
            commands[step["id"]] = step["command"]
            continue
        paths = scope_paths(role, project)
        field = "tests" if ROLES[role].scope == "tests" else "implementation"
        scopes[field].extend(path for path in paths if path not in scopes[field])
    scopes["implementation"].extend(knowledge_paths(ticket["id"]))
    primary = next(iter(commands), None)
    command = commands.pop(primary) if primary else []
    return {**scopes, "image": image_override or concept["image"], "verificationCommand": command,
            "verificationChecks": commands, "environment": concept["environment"],
            "assignments": [{"id": step["id"], "role": step["role"],
                             "writes": list(scope_paths(step["role"], project)) if step["role"] != "verification" else [],
                             "inputs": step["inputs"], "outputs": [item["id"] for item in step["outputs"]]}
                            for step in concept["steps"]]}
