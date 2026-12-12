# Axiomant Relay

A small platform for defining, running and comparing agent workflows. A control
plane owns revisions, leases and traces. Separately deployed runners poll it
for work that matches their assigned capability and owner. Axiomant's ticket
planner is the first example. Document triage uses the same protocol and DSL.

The routing, lease fencing, retry, context and knowledge access rules are native
Vernac 1.0.0. Java adapters provide HTTP, persistence, YAML/JSON, the model
client and the browser interface. The control plane stores its state in PostgreSQL.

## Run locally

Requires JDK 25, Maven 3.9 or later, and Docker with the Compose plugin.
The `local` Spring profile starts PostgreSQL 17 automatically from `compose.yml`.
Spring Boot supplies the JDBC connection to the dynamically published loopback
port. Flyway applies the schema migrations. The named Docker volume holds data
across restarts.

```sh
mvn verify

# Terminal 1
export RELAY_ADMIN_KEY=local-admin
export RELAY_WORKERS='[
  {"name":"catalog-worker","key":"local-catalog","targets":[{"capability":"module-planning","owner":"catalog"}]},
  {"name":"review-worker","key":"local-review","targets":[{"capability":"plan-review","owner":"review"}]},
  {"name":"intake-worker","key":"local-intake","targets":[{"capability":"document-classification","owner":"intake"}]}
]'
mvn spring-boot:run -Dspring-boot.run.profiles=local -Dspring-boot.run.arguments=control-plane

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

## Deployment

Deploy the same JAR and supply the backing service and credentials through
environment variables. The packaged control plane connects to external
PostgreSQL and applies Flyway migrations at startup. Its database role must
have permissions to run those migrations in the configured schema.

| Variable | Control plane configuration |
| --- | --- |
| `SPRING_DATASOURCE_URL` | JDBC URL, for example `jdbc:postgresql://db:5432/relay` |
| `SPRING_DATASOURCE_USERNAME` | Database user |
| `SPRING_DATASOURCE_PASSWORD` | Database password |
| `RELAY_ADMIN_KEY` | Control plane API and MCP bearer key |
| `RELAY_WORKERS` | JSON array of runner identities, keys and targets |
| `RELAY_BIND`, `RELAY_PORT` | HTTP bind address and port, defaulting to `127.0.0.1:8080` |

```sh
java -jar target/axiomant-relay-0.1.0-SNAPSHOT.jar control-plane
```

Runners need `RELAY_URL` and `RELAY_WORKER_KEY` and communicate with the control
plane over HTTP. Configure a TLS endpoint for remote runners. Each runner
instance should have a unique identity. Startup and application logs go to the
process streams.

Control plane instances share state in PostgreSQL. Claims use row locks and
skip rows locked by concurrent requests. Run transitions and their trace
entries commit together. Trace writes append individual rows keyed by run and
sequence. PostgreSQL supplies the clock for lease expiry across instances.

Traces contain raw prompts, inputs and tool data. The admin key grants full
trace access. Trace retention and redaction, environment promotion, branching,
human approvals and dataset-based scoring remain future work.

### Import a legacy JSON snapshot

Stop the old control plane before importing its last snapshot, and retain the
original file. Point the new JAR at an empty Relay database with the datasource
variables above and run:

```sh
RELAY_IMPORT_STATE=/path/to/state.json java -jar target/axiomant-relay-0.1.0-SNAPSHOT.jar import-state
```

The command runs Flyway and imports revisions, runs, leases, outputs and trace
events in one transaction. Run IDs and trace order are preserved. Start the new
control plane after the import exits successfully.

### PostgreSQL integration tests

Run `mvn verify` with `RELAY_TEST_JDBC_URL`, `RELAY_TEST_DB_USER` and
`RELAY_TEST_DB_PASSWORD` set to a disposable PostgreSQL database. The tests
create separate schemas to verify concurrent claims, restart behavior,
trace ordering and snapshot import. Without a configured test database,
the PostgreSQL tests are skipped.

## Repeatable Vernac experiment

The [lending desk experiment](experiments/vernac/README.md) replays a frozen
planning scenario with a bootstrap and three dependent tickets. It supports
fixture smoke tests and a commit handoff contract for repository-aware runners.

The [local Axiomant harness](examples/axiomant-harness/README.md) adds an
interactive planner, expert consultations, staged Git changes and review gates.
The Vernac experiment can drive this harness with its approved ticket chain.
