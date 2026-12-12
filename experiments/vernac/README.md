# Vernac lending desk experiment

The [planner dialogue](planner-talk.md) is a simulated planning session.
[tickets.json](tickets.json) is its frozen output. It describes a bootstrap
and three dependent tickets for catalog, lending and desk. Criterion IDs are
stable so a separate verifier can score results against the same expectations.

## Relay smoke test

Start Relay and the catalog and review fixture runners as shown in the root
README. Publish both example revisions, then run with Python 3 and the same
admin key. Each variant submits four runs and waits for each predecessor.
An unsuccessful run blocks its dependents and makes the command exit nonzero.

```sh
python3 experiments/vernac/run.py \
  --baseline axiomant-ticket/full-1 --candidate axiomant-ticket/bare-1 \
  --smoke --out /tmp/vernac-smoke-01
```

This measures Relay request, polling and trace collection with fixture steps.
Smoke completion says that the workflow ran. The fixture returns canned
outputs and produces no repository changes.

## Repository-backed replay

Use a disposable Git repository and pin its initial commit. An empty root
commit is sufficient for the bootstrap. Publish the two implementation
workflow revisions and configure repository-aware workers for their steps.
The bundled Relay runner currently implements only the knowledge tool.
Repository preparation, editing, role gates, planner chat and compiler/tool
execution require the corresponding runner and harness integration.

```sh
python3 experiments/vernac/run.py \
  --baseline your-workflow/baseline --candidate your-workflow/candidate \
  --repository /path/to/disposable.git --base FULL_COMMIT_ID \
  --out /tmp/vernac-replay-01
```

The runner receives `input.repository.path`, `input.repository.baseCommit`
and the structured ticket. It should use isolated workspaces, keep its
commits reachable in the shared Git object store and return the following
structured result from the final step after its gates and review:

```json
{"artifact":{"baseCommit":"<input commit>","commit":"<accepted commit>"}}
```

The harness validates both commit IDs and checks ancestry. It passes the
accepted commit into the next ticket, and starts both variants from the same
initial commit. Stage-level traces and outputs belong to the workflow run.
For comparisons where you want identical per-ticket starting commits, compare
the bootstrap directly and use a later experiment with common pinned snapshots.
In a chain, later differences may originate in an earlier ticket.

For independent verification, pass a trusted executable using `--verifier`.
It receives the absolute Git repository path, accepted commit and absolute
request JSON path. It should check out the commit in a disposable isolated
environment and run the checks for that ticket. Exit zero to accept, or
nonzero to fail and block dependents. Its output is saved in
`verification.log`. Without it, `artifact-verified` means the Git handoff
was verified. The report makes no claim about acceptance criteria in that case.

The output directory must be new. It retains the dataset, requests, run IDs,
traces and summary with wall time, model response counts, reported usage and
denied tool calls. Keep reports local if traces contain private project data.
