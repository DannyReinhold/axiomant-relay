# Axiomant Relay

A small platform for defining, running and comparing agent workflows. A control
plane owns revisions, leases and traces. Separately deployed runners poll it
for work that matches their assigned capability and owner. Axiomant's ticket
planner is the first example. Document triage uses the same protocol and DSL.

The routing, lease fencing, retry, context and knowledge access rules are native
Vernac 1.0.0. Java adapters provide HTTP, persistence, YAML/JSON, the model
client and the browser interface. One JAR has two separately runnable roles.

## Run locally

Requires JDK 25 and Maven 3.9 or later.

```sh
mvn verify
JAR=target/axiomant-relay-0.1.0-SNAPSHOT.jar

# Terminal 1
export RELAY_ADMIN_KEY=local-admin
export RELAY_WORKERS='[
  {"name":"catalog-worker","key":"local-catalog","targets":[{"capability":"module-planning","owner":"catalog"}]},
  {"name":"review-worker","key":"local-review","targets":[{"capability":"plan-review","owner":"review"}]},
  {"name":"intake-worker","key":"local-intake","targets":[{"capability":"document-classification","owner":"intake"}]}
]'
java -jar "$JAR" control-plane

# Terminal 2
RELAY_WORKER_KEY=local-catalog java -jar target/axiomant-relay-0.1.0-SNAPSHOT.jar runner

# Terminal 3
RELAY_WORKER_KEY=local-review java -jar target/axiomant-relay-0.1.0-SNAPSHOT.jar runner
```

Open <http://127.0.0.1:8080/> and enter `local-admin`. Register both YAML files
from `examples/axiomant-{full,bare}.yaml`. For a test or comparison, use
`axiomant-ticket/full-1` and `axiomant-ticket/bare-1` with an input such as
`{"ticket":"Show the catalog record's display name"}`. Refresh the run list,
inspect an individual run or compare both traces after they finish.

The fixture model makes the example repeatable without credentials. It asks for
module knowledge once when enabled and returns a fixed response. To exercise a
real model, publish a new revision with an explicit provider model ID in each
relevant step. Set `RELAY_MODEL_ENDPOINT` on its runners to the complete
OpenAI-compatible Chat Completions URL and set `RELAY_MODEL_KEY` if needed.

## Workflow semantics

- A workflow revision is immutable after registration. Each run stores its
  revision, input and step outputs. An experiment creates two test runs
  atomically from the same input. A comparison reports the first difference in
  the event sequences and shows both traces.
- The initial DSL runs ordered steps. Step IDs are unique per revision. A step
  declares a capability, an owner, a model, a prompt, a context mode, whether
  the knowledge tool is enabled, and an optional maximum attempt count.
- `full` includes the assigned owner's knowledge in the initial model context.
  `bare` omits it from that initial context. The separate `knowledgeTool` flag
  controls retrieval in either mode. The Axiomant fixtures vary only the first
  step's initial context. Both also exercise retrieval. Prior step outputs
  are intentional handoffs to subsequent steps.
- The control plane binds worker credentials to a list of exact
  capability/owner pairs. A runner receives only the assigned owner's knowledge
  **content**, alongside the source names needed to explain context selection.
  The bundled runner rechecks ownership at tool invocation. No shell, repository
  writes or arbitrary tool execution are exposed by the bundled runner.
- Runners claim one step at a time. A lease expires after two minutes. A
  subsequent poll reconciles expired leases and retries eligible steps.
  Completion and trace writes require the current lease and worker identity.
  Model calls can repeat when a lease expires or a step is retried.
- Both run modes record the context policy, the effective model request and
  observable response, model usage when reported, tool proposals, tool decisions,
  tool results, retries and outputs. The comparison skips timing and runner
  placement data. A difference identifies a point to investigate and does not
  establish causality.

## API and MCP

Use `Authorization: Bearer <RELAY_ADMIN_KEY>` for these operations.

| Method | Path | Input |
| --- | --- | --- |
| GET | `/api/workflows` | — |
| POST | `/api/workflows` | Raw YAML |
| GET | `/api/runs` | — |
| POST | `/api/runs` | JSON with `workflow`, `mode` (`test` or `production`) and `input` |
| GET | `/api/runs/{id}` | — |
| POST | `/api/experiments` | JSON with `baseline` and `candidate` revision keys and shared `input` |
| POST | `/api/compare` | JSON with `baseline` and `candidate` run IDs |

Configure an MCP client with the Streamable HTTP URL
`http://127.0.0.1:8080/mcp` and the same bearer header. The stateless endpoint
offers listing, revision registration, test and experiment submission, trace
inspection and comparison. Production run submission is exposed via REST.

Axiomant can register its workflow revisions, start a run with a ticket as
`input`, and poll its run endpoint for status and outputs. Start with one
capability/owner pair per module and a separate review step. The initial
example delegates planning and review. Wiring repository-aware Axiomant
executors is a follow-up integration.

## Deployment scope

Run one control-plane process per state file. Set `RELAY_STATE` to a mounted
path on a filesystem with atomic rename. Restarting the process reloads
revisions, runs and traces. Runners are separate processes configured via
`RELAY_URL` and `RELAY_WORKER_KEY`. Each runner instance should have a unique
identity. Bind to loopback by default or configure `RELAY_BIND` and
`RELAY_PORT` behind a TLS endpoint for remote runners.

This first slice is for trusted development environments. The local state
contains raw prompts, inputs and tool data. The admin key grants full trace
access and needs to be protected. Durable multi-instance storage, trace
retention and redaction, environment promotion, branching, human approvals
and dataset-based scoring remain future work.
