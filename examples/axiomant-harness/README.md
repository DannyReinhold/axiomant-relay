# Axiomant planning chat and implementation harness

This local reference harness executes the role prompts in [workflows.json](workflows.json)
directly. The Relay Control Plane workflow DSL currently provides ordered
model steps, while this harness also needs conversational planning, bounded
review loops and repository tools. Separate runner integration remains open.

## Team workflow

New planning sessions use the team workflow. Discuss the outcome with the
Planner. When the brief is ready, the Domain Expert creates independently
useful tickets and the Technical Expert specifies the architecture, tooling,
acceptance evidence and ordered assignments for each ticket. An independent
Domain Reviewer checks the confirmed brief and acceptance criteria before
technical planning. The Domain Expert corrects named criteria and the reviewer
checks the result again. Findings are saved for interrupted runs. The technical
assignment includes an example of a verification step with structured
acceptance IDs in `covers`. Use `/show ID`
to inspect the concepts and `/approve ID` to approve the assignments and their
prerequisites. Existing tickets keep their original workflow. Use
`--workflow classic` or `--workflow direct` to draft legacy tickets.

The confirmed brief, domain concept and each validated technical concept are
saved as planning progresses. Use `/resume-plan` after an interrupted planning
turn. Completed concepts are reused on the same base. Drafts are published for
approval when the complete planning batch is valid. Concept tools have a
structured schema. Assignment `covers` values refer to acceptance IDs, while
`done` describes completion in free text. Repeated validation errors trigger
one focused repair session with the rejected proposal and specific feedback.

The fixed catalog includes domain and technical planning, implementation,
testing, test and code review, DevOps, data, integration, UX, accessibility,
security, architecture, performance, documentation, release and product
review. Each role has a system prompt. Use `/role` to inspect model profiles
and `/role ROLE PROFILE` to override a role. Unassigned roles use the project
default profile. Optional project ownership notes live at
`.axiomant/ownership/ROLE.md`.

Coders and application specialists can write throughout `src`. Test authors
can write throughout `tests`. DevOps and release roles own build manifests,
container files, CI and scripts. Documentation roles own documentation
directories and files such as the root README. Review roles are read-only.
A project configuration can override activity scopes with `teamScopes`
(keys `source`, `tests`, `infrastructure`, `documentation`, `design`) and list
custom top-level directories in `teamDirectories`. Other configured roots
are exact file grants. Scope changes appear at approval.

Assignments consume named reports or file artifacts from preceding steps.
A verification step must name its required repository files and evidence.
Failing checks and reviews can send scoped feedback to their planned author,
with a bounded retry. Checks use the approved image and run offline. Accepted
domain and architecture knowledge is committed under `.axiomant/knowledge/`
alongside the finished delivery. Interrupted work can resume from a saved
assignment with `/approve ID`.

## Start an open planning session

Use Python 3, Git and an OpenAI-compatible Chat Completions endpoint with tool
calling. Set `RELAY_MODEL_ENDPOINT` to its complete URL and `RELAY_MODEL_KEY`
if needed.

```sh
python3 examples/axiomant-harness/harness.py \
  --repository /path/to/disposable.git --base FULL_COMMIT_ID \
  --model MODEL_ID --out /tmp/axiomant-new-project
```

When launched from a Git working tree, omit `--repository` to use that
repository. A new session defaults to its current HEAD if `--base` is omitted.
The harness keeps changes in its isolated checkout and publishes completed
tickets to the target repository as Git refs.


For the standard interactive session, `--out` can also be omitted:

```sh
python3 /path/to/axiomant-relay/examples/axiomant-harness/harness.py --model MODEL_ID --local
```

The harness opens the default session in the Git metadata directory under
`axiomant-harness/` (usually `.git/axiomant-harness/`). It resumes that session
on the next launch. Supply a separate `--out` to keep multiple sessions for
the same worktree. In a regular directory the harness initializes Git automatically. A newly
initialized repository gets an empty base commit
under a private harness ref; its checked-out branch and files are untouched.
The model endpoint is configured via `RELAY_MODEL_ENDPOINT`.

Describe the product in chat. Omitting `--project` starts with no predefined
product or technology. The planner can consult specialists and save drafts
with logical owner IDs. Use a fresh `--out` for a new product. Reusing an
output directory restores its conversation and drafts.

Run `/approve ID` to prepare implementation inside the same session.
The harness proposes the implementation and test paths, Docker image and
verification command for that ticket. It displays the exact settings
before making changes. At the `[Y/n]` prompt, press Enter to approve or type
`n` to cancel. Docker is needed for execution, and an explicit
`--image` overrides the proposed image name.

Confirmed settings are saved with the ticket and base commit in `state.json`.
A retry with an identical ticket and base reuses the proposal and asks for
confirmation again. A new ticket can build on a previous plan for its owner,
but its scope is reviewed separately. Tests can live outside a single-file
deliverable. Verification runs in the existing offline container sandbox on a
writable copy of the snapshot.

For automated runs or a project with an existing ownership policy, explicitly
pass `--project` and `--image`. A project file can omit `brief` and supply only
an `owners` map and a `verificationCommand` argument array. Existing project
files and `--ticket` runs continue to use their configured execution settings.

Before any implementation role starts, the harness checks that the approved
verifier executable is available in the approved image. A repository-relative
verifier is checked at execution time because the ticket may create it.
The test and implementation roles receive the exact image and command.
An expected test assertion failure remains a test result. An unavailable
executable or container startup failure stops implementation as a tooling issue.
In an open session, rerun `/approve ID` to propose corrected settings for the
same draft. An explicit `--image` still takes precedence.


## Run the Vernac lending desk example

Passing [project.json](project.json) explicitly loads the example brief and its
owners. Existing project files without `verificationCommand` continue to use
the offline Maven verifier. Use the example's trusted Docker image with JDK 25,
Maven, and the Vernac dependencies cached in `/opt/maven-repository`.

Build the image from the repository root:

```sh
docker build -f examples/axiomant-harness/Dockerfile -t vernac-build:latest .
```

The [Dockerfile](Dockerfile) pre-populates `/opt/maven-repository` with all
project dependencies, including the Vernac compiler plugin and runtime.

```sh
python3 examples/axiomant-harness/harness.py \
  --repository /path/to/disposable.git --base FULL_COMMIT_ID \
  --project examples/axiomant-harness/project.json --model MODEL_ID \
  --image vernac-build:latest --out /tmp/axiomant-harness-01
```

Talk to the Planner. Use `/drafts` to see structured drafts and `/approve ID`
to start implementation. The Planner delegates repository questions to a
read-only analyst and can call UX and Security. The analyst sees the current
snapshot and can list and read tracked files and inspect diffs. The other
planning roles receive the conversation and any configured project brief. Include relevant
Vernac reference excerpts and architecture information in the project
configuration for the prototype.

### Terminal display

For styled output and multiline editing, install the optional terminal dependencies with the
same Python interpreter that runs the harness:

```sh
python -m pip install -r examples/axiomant-harness/requirements.txt
```

### Paste screenshots into Planner chat

Copy a screenshot to your clipboard and press **Ctrl+G** at the Axiomant
prompt, or enter `/paste` in the line-oriented interface. Add your question
and press Enter. Pressing Enter with no text asks the Planner to inspect the
image. Pasting another screenshot replaces the current attachment.
`/clear-image` removes it.

The selected Planner endpoint must accept multimodal Chat Completions
requests. Axiomant attaches one PNG per message, scaled to at most 1600
pixels on the longest side. It sends the image when you submit and omits the
raw image from session history and the request trace.


Enter submits. Shift+Enter adds a line when the terminal reports it separately
from Enter. Ctrl+J also adds a line in the interactive editor. For line-by-line
composition, use `/compose`, then type `/send` on its own line to submit or
`/cancel` to discard.

Use `/tickets` for the ticket list with draft, blocked and implemented statuses,
`/show ID` for one complete ticket, and `/status` for the session settings.
`/drafts` still prints all drafts as JSON. Use `/approve ID` to execute a draft
or `/help` for the command list.


Responses render as live Markdown, with a separate subdued panel for
provider-supplied thinking. Tool calls show compact argument and result previews,
status and duration. Full tool payloads remain in `trace.jsonl`. Redirected
output, terminals without rendering support and `--plain` use text output.

During each model request, the interactive view pins a status row below the
stream. It shows the active role, elapsed time, input context size, time
to first output and a live rate for streamed text. A tilde marks estimates. The live text rate uses four characters per token. This can differ considerably for code,
JSON and different tokenizers. The context value includes message history
and tool definitions. Actual prompt tokens replace the estimate when reported.

Use `--stream-usage` if your endpoint supports the Chat Completions
`stream_options.include_usage` option. With provider completion counts,
the final summary can report observed tokens per second from the first output
to completion. This includes transport delays and differs from server-side
generation timing. The live text estimate covers streamed reasoning and
answer text. Counts, elapsed time and observed rates are available in the
trace when reported or calculable.


### Thinking effort

The harness sends `reasoning_effort: low` by default on model calls, including
specialists. Context compaction requests disabled thinking where supported. Start it with `--thinking-level high` for
a different default, or use `/thinking high` in chat to change subsequent
calls for the current process. The choices are `none`, `low`, `medium`, `high`
and `provider`. Use `provider` to omit the field if the endpoint does not
support it or to apply the server's own default. The provider may implement
these levels differently for each model. `--hide-reasoning` only changes
terminal display. It does not change model effort.


### Context management

Set `--context-window` to the effective context size configured at the model
server. The harness defaults to 16,384 tokens, with 4,096 reserved and allowed
for each response. Adjust the reservation with `--response-reserve`. For
example, use `--context-window 32768 --response-reserve 4096` if the server
actually accepts a 32k context. The harness does not infer a provider limit
from the model name. Usage reports consumed tokens, not the available window.

The status row shows remaining input capacity after reserving the response.
Before sending, the harness estimates the prompt from UTF-8 bytes and adjusts
its estimate upward when provider counts indicate higher token use. When
actual prompt usage is available it replaces the estimate in the row.

At 80% of the input budget, the planner incrementally summarizes older
conversation while keeping recent messages verbatim. Compaction uses the
regular response reserve, checks that the summary reduces the prompt, and
continues with the current context if compaction fails and the prompt still
fits the input budget. The summary and the full
conversation are saved with the session. Specialist calls receive a focused
question and optional project brief. Drafts are indexed in the planner prompt
and available in full through `read_draft`. If a tool loop runs out of budget,
Relay removes older exchanges as a unit or shortens large tool results while
retaining their complete trace. A request that still exceeds the estimated
hard budget reports an error instead of silently dropping the user's task.


### Observe a local model

Add `--local` to the harness command for a 600-second model socket timeout.
`--model-timeout SECONDS` sets an explicit timeout. Without either option the
timeout is 180 seconds. This is a timeout for blocking socket operations,
including waiting for response headers or for further stream data.

The harness requests streaming by default. It prints provider-supplied
reasoning and response text as they arrive, labels requests by role and turn,
and shows model and tool durations. While waiting it prints status updates.
Reasoning is available only if the endpoint includes it in its response.
For an endpoint that rejects streaming, use `--no-stream`. JSON responses
remain visible once received. Use `--hide-reasoning` to suppress reasoning in
the terminal. The trace still records provider-supplied reasoning and model
payloads, so handle the output directory accordingly.

`trace.jsonl` records correlated request, headers, first output, completion
and failure events with elapsed times. Usage appears when supplied by the
provider. The planner calls specialists when their findings affect the ticket.
Specialist failures are returned to the planner, and a failed specialist is
skipped for the rest of that planning turn. A planner failure leaves the chat
open and keeps drafts already saved in that session. Use `/retry` to submit the
failed operator request again with the current drafts, including after a restart
with the same output directory. With `finish_reason=length`, unfinished tool
calls are discarded. Shorten the request or increase `--response-reserve`.


Implementation proceeds through Test Engineer, Test Reviewer, Coder and
Reviewer. Test changes and implementation changes are staged through a
path-restricted patch tool and checked before creating Git commits. Reviewers
get read tools and a verdict tool. Their verdicts can route back to the
appropriate author. The bootstrap path uses its own configured owner and
build gate. Final acceptance requires a successful independent Maven run.
The approved commit is stored under a new local `refs/relay/harness/` ref,
and becomes the starting point for the next approved ticket. Branches and
the input working copy are left intact. The output contains JSONL tool/model
traces and accepted artifacts. An already approved ticket can be supplied
with `--ticket` to skip chat.

If a writing role hits the provider output limit, the recovery request offers
one write tool. The Test Engineer uses `append_test` and the Coder uses
`edit_text`. To create a file, submit empty `old_text`. To change a staged
file, submit an exact text fragment that occurs once. The harness generates
the diff and applies the same path gate as for `apply_patch`. Use
`read_file_lines` to fetch the lines around a specific failure. The harness
requests disabled thinking where supported and limits recovery edits to
1800 UTF-8 bytes (1200 for `append_test`, which allows 8192 in regular calls). After a successful recovery the role
continues with its normal tools. Up to three separated recoveries are possible
within the role's turn limit. A second consecutive truncation stops the
attempt unless a progress review authorizes continuation. Earlier completed
tool calls remain in effect during recovery. The trace records up to 800
characters from each text channel when a model request fails or is cancelled.
For long Node TAP verification logs, the next role receives a summary of the
failed tests with their assertion details. The full log remains available
through `read_gate_log`.

Git recounts hunk line counts while still checking patch context and write
scope. Writing roles default to 24 model calls per invocation; other roles
default to 16. Use `--model-call-budget` to change this limit. It is separate
from the output token budget of a single response.


In interactive mode, Ctrl+C interrupts the current model request or ticket
execution and returns to the prompt. Drafts created before the interruption
are saved. Use `/retry` to repeat an interrupted planning request or enter
a corrected request. During implementation, the harness checkpoints completed
test, coding, verification and review steps. It stores the next step and
remaining attempt counters in the session and keeps the source commit under
a local `refs/relay/harness-checkpoints/` Git ref.

Use `/approve ID` with the same `--out` to resume, even after restarting the
harness. A checkpoint is reused for the same ticket, base, repository and
execution settings. Work from the interrupted step is discarded and that step
starts again. For example, an interrupted final review resumes review on the
verified commit. Whether a model server stops computing when the HTTP
connection closes depends on the server.


Before the Test Reviewer runs, the harness executes the approved verification
command on the test-only commit. An unexpectedly green run goes back to the
Test Engineer. On a red run, the Test Reviewer inspects the log to check that
the failure is relevant to the acceptance criteria. The reviewer also checks
coverage, appropriate public test boundaries, and specified edge cases.

After each Coder attempt, the harness checks the write scope and requires a
green verification result before final review. A red result returns the
verification log to the Coder. Each writing role has one initial attempt and
up to two repairs. Missing tools or container failures stop execution.

Both reviewers can read files and diffs and submit a verdict. They receive
the relevant gate result. Reviewers can approve, request a targeted repair,
or escalate. A clear test defect found in final review can return to the
Test Engineer while repair attempts remain. Escalations and exhausted budgets
save the findings, commit and gate evidence for the Planner. Ask the Planner
to revise the escalated ticket in chat. The unchanged ticket stays paused.


When a writer reaches its call interval, a read-only progress reviewer checks
staged changes and recent tool outcomes. The harness grants up to six calls
per approved extension with a configurable ceiling. Unfinished work is kept
in a checkpoint. The Planner can dispatch a focused recovery under the
approved write scope. The operator chooses when the next step requires a
decision or permission beyond that scope.


## Approve a ticket with prerequisites

`/approve T5` includes the pending tickets in `T5`'s transitive `dependsOn`
list. Axiomant displays their execution order, write scopes and verification
commands for one confirmation. Tickets run sequentially, using the previous
successful snapshot as their base. Completed tickets are skipped. Unrelated
tickets are outside the chain even when their IDs sort before `T5`.

If a ticket fails, needs a decision, or is interrupted, the chain stops there.
Resolve the issue and use `/approve T5` to continue with the remaining tickets.
Completed results and eligible checkpoints remain available. Once the chain
finishes, `/apply T5` brings the cumulative snapshot into the working tree.

## Resume a chat session

The output directory may be reused. Session state — conversation history,
ticket drafts, approved tickets and the current base commit — is saved to
`state.json` in the output directory after every turn. Quit with `/quit`
and restart with the same `--out` to continue where you left off:

```sh
python3 examples/axiomant-harness/harness.py \
  --repository /path/to/disposable.git --base FULL_COMMIT_ID \
  --project examples/axiomant-harness/project.json --model MODEL_ID \
  --image vernac-build:latest --out /tmp/axiomant-harness-01   # same --out again
```

### Focused role handoffs

The standard path keeps the test and implementation gates. Writers finish
with a short handoff. The Coder and final Reviewer receive the approved test
commit and findings. The final review diff starts at that test commit. Long
verification logs are summarized by excerpt in the role context and available
in full through a read-only tool. The harness performs the mandatory checks;
writer calls to `verify` are useful for specific troubleshooting.

Deployment is an on-demand Planner consultation for runtime, rollout or
migration questions. It uses read-only repository tools and does not deploy.
Keep established business and architecture decisions in the ticket or
reference their source. A straightforward local change can follow the
standard path without deployment consultation or extra concept documents.


## Automated comparison

Use the [Vernac experiment](../../experiments/vernac/README.md) with
`--local-project` and `--image`. Baseline and candidate then refer to model
IDs on the configured endpoint. Each variant starts at the same commit.

```sh
python3 experiments/vernac/run.py \
  --baseline BASE_MODEL_ID --candidate CANDIDATE_MODEL_ID \
  --local-project examples/axiomant-harness/project.json \
  --image vernac-build:latest \
  --repository /path/to/disposable.git --base FULL_COMMIT_ID \
  --out /tmp/axiomant-experiment-01
```

## Compare a direct workflow with test-first

Start the harness as usual with `--workflow direct` and a separate session
directory. For example, from the project directory on Windows:

```powershell
py -3.13 C:\path\to\axiomant-relay\examples\axiomant-harness\harness.py --model Qwen4-35B-A3B-UD-Q4_K_XL --local --workflow direct --out .git/axiomant-direct
```

Draft or submit the same ticket and pin the same starting commit with
`--base` when comparing runs. Keep the model settings and the external
acceptance check the same. In direct mode the Coder implements the ticket
and the harness runs the approved offline verification command. A red result
goes back to the Coder for bounded repair. Existing test paths are protected.
Without a pre-existing suite, approve a smoke check against the deliverable.
A smoke check only establishes the properties it actually checks, so apply
the same behavioral acceptance check to the Pi and harness artifacts.

Use a separate session directory with `--workflow classic` for the
test-first workflow with role reviews. For timing, read the first
`verification / build.completed` trace entry with `expected: green` and
`passed: true`. Its `activeSeconds` includes preflight, coding, and
verification for the current attempt to execute or resume the workflow,
starting after planning and operator approval. Compare fresh runs for
end-to-end implementation timing. Correlate checks via `runId`.

## Disputing a failing test

On a red implementation gate in the classic workflow, the Coder can submit
`submit_test_objection` with the failing assertion and concrete evidence.
This can be done without editing a file. The read-only Reviewer checks the
objection. A confirmed fixture or test defect goes to the Test Engineer;
a valid test goes back to the Coder; an unresolved conflict goes to the
Planner. The ticket stays open and the prior implementation stays in Git.

The Test Engineer repairs the test on the existing implementation commit.
The harness checks the repaired suite against that implementation, and the
Test Reviewer checks the assertions and fixture wiring. A green check still
requires the final code review. If the test now exposes a genuine code defect,
the Coder gets the new failure. Test repairs use their own attempt budget.

When a final review finds both test and implementation defects, the Reviewer
uses `submit_mixed_verdict` to record the two sets of findings. The workflow
checkpoints the code findings while the Test Engineer repairs the tests.
Once the Test Reviewer approves the repair, the Coder receives the pending
code findings even if the gate is already green. Verification and final
review run again on the resulting commit.

Default budgets are 131072 context tokens and 65536 response tokens.
With `--local`, the harness also requests an 8192-token llama.cpp
`thinking_budget_tokens` budget. Override it with `--reasoning-budget`;
use `--reasoning-budget -1` to omit the provider-specific field. The model
server and chat template must support and honor it.

The Planner sees the saved execution status separately from ticket drafts.
Use `/show ID` to see the last recorded failure or interruption and the
next stage of a saved checkpoint. A resumable execution can be started again
with `/approve ID`. A Planner escalation requires resolving the recorded
issue before the ticket can proceed.

Use `/apply ID` to bring a ticket's latest saved checkpoint or completed
result into the project working tree. When only one ticket has a saved
result or checkpoint, `/apply` is enough. An unverified checkpoint can be
applied for inspection. Run the command again when a newer stand is saved.
The command applies a Git diff to the working tree, leaving the index
and branch alone. It refuses to overwrite conflicting local edits.

In the classic workflow, an exhausted test or code repair budget first goes
to the Planner. It can authorize one scoped recovery per ticket run, or pause
with a question for the operator. The checkpoint, verification evidence and
Planner decision are retained. The selected role continues under the existing
write scope, and the normal gates and reviews still apply. An existing
checkpoint paused solely because its repair budget ran out can be resumed
with `/approve ID` to take this recovery path.

Use `/project PATH` to switch the active project, or `/project` to display
its directory. Relative paths start at the active project, and paths with
spaces can be quoted. The directory must exist. The harness uses its Git
root or initializes Git there if it is outside an existing repository.
Each project resumes its own drafts, history, checkpoints and results
from its Git directory. At startup, the current directory selects the
project unless `--repository` is set. Startup overrides such as `--out`
and `--project` belong to the initial project for that invocation.

### Project defaults and role models

Use `/settings` to see effective values and the settings file location.
For example, `/settings set thinking low` or
`/settings set response-reserve 32768` saves a default for the current
project. Other numeric settings are `context-window`, `timeout` in seconds
and `reasoning-budget` (use `-1` to omit the reasoning budget).
`/thinking LEVEL` is a temporary session override.

The default settings file is `.git/axiomant-harness/settings.json` or
`settings.json` under an explicit `--out`. Ticket history and checkpoints
remain in `state.json` in the same directory.

With no model profile selected, all roles use the startup model and the
`RELAY_MODEL_ENDPOINT` and optional `RELAY_MODEL_KEY` environment variables.
To configure a different model for a role:

```text
/model add remote-review model-id https://provider.example/v1/chat/completions REVIEW_API_KEY
/role reviewer remote-review
```

Profiles use the OpenAI-compatible Chat Completions API. The final optional
argument names an environment variable that holds the API key. Set the key
in the environment before launching the Harness. The settings file and trace
contain no API key values. Use `/model use NAME` to change the default for
unassigned roles, `/model use startup` to restore the CLI settings as default,
and `/role reviewer default` to remove a particular role assignment.

### Ticket workflows and verification

The Planner sets a ticket's kind. A setup-only `bootstrap` ticket provisions
the project and runs a smoke or build check. A small `direct` ticket uses
the Coder with a smoke check or an existing suite. `classic` and `repair` run
test-first, with a reproducer for a repair. The first user-facing milestone
should run through the normal entry point with the infrastructure it needs.

Bootstrap tickets can declare `environment.tools` (executables supplied
by the chosen image) and `environment.npmManifest` (the root `package.json`).
List the packages and version requirements in the ticket specification.
The execution proposal carries these prerequisites through approval.
Approving an explicit npm manifest authorizes dependency preparation for
that ticket unless the project policy is set to `ask`. All check containers
stay offline, even when a command wraps the dependency-consuming tools
in Bash or Node. Use the prepared modules directly in the checks.

The disposable Git clone uses LF checkout defaults even on Windows.
Each gate command gets its own offline container. Follow-up checks inherit
the primary npm command's prepared dependencies. A smoke probe must start
its own service, wait with a deadline, check the response and clean up on
both success and failure.

A failed bootstrap check goes back to the bootstrap owner for up to two
repairs with the failing command and log. Every repair reruns the full gate.
Older paused bootstrap gate failures are rechecked once on resume. During
recovery, an available worker receives technical work even if the Planner
returns a plain operator handoff. Decisions and file permissions use the
dedicated question and path approval tools. Retry limits still apply.

When an approved npm test command needs a manifest on a new project,
the harness prepares the test tooling first, using only approved setup
paths. Product behavior still goes through the red and green gates.
A build command belongs in the green quality checks when the tests need
to run on their own before implementation.

For test-first execution, approve an actual test command. Common supported
runners include Node's test runner, Vitest, pytest, unittest and Maven.
For Node tests, use `node --test` with the relevant files or directories.
Leave normal test summaries enabled. A structural smoke command or a run
without test evidence does not count as a successful acceptance gate.
In proposals, `verificationChecks` can declare optional `smoke`,
`regression` and `quality` argument arrays. They run after the primary
check passes. The verifier runs in the approved offline container.

Test Engineers, Coders and bootstrap workers get a progress review when
they reach their call interval. Use `--model-call-budget` for the interval
and `--progress-extensions` for the maximum number of extra intervals per
writer attempt. `--ticket-model-call-budget` caps requests across roles per
ticket attempt. If the work needs a recovery decision, staged changes
are kept and the Planner evaluates the checkpoint before involving the
operator. Routine repair escalations receive up to two scoped automatic
retries. Exhaustion leaves a checkpoint and a blocker report. A retry in
the current scope does not require an operator choice. Review notes marked minor or suggestion need no repair.

`ticket-metrics.jsonl` contains attempt timings, tool failure rates, review
rework, gate evidence, first implementation edit and first green verification.
The metrics record provider costs only when the model endpoint reports them.
An accepted user outcome records a workflow milestone. It does not measure
when a person first used the application.


New ticket drafts map each acceptance criterion to a verification gate and
concrete evidence. The approval screen shows that mapping with the commands.
Browser criteria use Playwright with a browser image and locally available
runner dependencies. The final gate needs an executed browser test summary.
For a first web feature, include a real HTTP startup and interaction check.
Approved browser checks follow the dependency chain as regression checks.
Already saved tickets without a mapping can still use their original plans.


Execution approval also shows the expected toolchain, where an npm manifest
comes from, and the project's download policy. Cache resolution happens
when the manifest is available. If a writer's verification hits a missing
dependency, the harness checkpoints staged work. After a download approval,
it retries the same command against that checkpoint before the writer resumes.


Use a setup-only bootstrap ticket when browser tooling is shared across
multiple features. A classic ticket with new browser tests can also prepare
Playwright before the Test Engineer runs. Assign the Playwright configuration
to its owner explicitly. For example, a config under an approved test path
is written by the Test Engineer.

When no npm policy is saved, the approval asks whether to start the run
and allow project-wide npm dependency downloads. Yes is the default.
Set `/permissions npm-download ask` to approve individual cache misses. Dependency
preparation stays isolated from the source checkout, and tests run offline.
Changing only npm scripts does not invalidate the prepared dependency image.


Plan an environment readiness check before feature work whenever a project
needs new runtimes, dependencies or services. For shared setup, use a dedicated
bootstrap ticket and make the feature tickets depend on it. Its primary
verification checks readiness. For inline setup, declare `setupPaths` inside
the approved implementation scope and `verificationChecks.setup` as an
argument array. The setup command runs offline before acceptance tests.
For browser work the server readiness check must work before feature pages
exist. Put assertions about those pages in the browser tests. In a mixed
browser and Node suite, give Node regression an explicit file or directory
selection so each gate owns its assigned suites.
