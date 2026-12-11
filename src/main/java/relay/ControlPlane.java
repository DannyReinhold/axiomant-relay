package relay;
import relay.domain.StepTarget;
import relay.domain.StepOutcome;

import com.fasterxml.jackson.databind.JsonNode;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Clock;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

final class ControlPlane {
    static final long LEASE_MILLIS = 120_000L;

    record State(Map<String, Workflow> workflows, Map<String, Run> runs) {}
    record Target(String capability, String owner) {}
    record Worker(String name, String key, List<Target> targets) {}
    record Job(String runId, String token, String mode, Workflow.Step step, JsonNode input,
               List<JsonNode> outputs, String knowledge, List<String> availableOwners) {}

    private final Path file;
    private final Clock clock;
    private State state;

    ControlPlane(Path file, Clock clock) throws IOException {
        this.file = file;
        this.clock = clock;
        Files.createDirectories(file.toAbsolutePath().getParent());
        state = Files.exists(file) ? Main.JSON.readValue(file.toFile(), State.class)
                : new State(Map.of(), Map.of());
    }

    synchronized Workflow publish(String yaml) throws IOException {
        Workflow workflow = Main.YAML.readValue(yaml, Workflow.class);
        Workflow existing = state.workflows().get(workflow.key());
        if (existing != null) {
            if (existing.equals(workflow)) return existing;
            throw new Conflict("A revision is immutable: " + workflow.key());
        }
        var workflows = new LinkedHashMap<>(state.workflows());
        workflows.put(workflow.key(), workflow);
        commit(new State(workflows, state.runs()));
        return workflow;
    }

    synchronized List<String> workflows() {
        return List.copyOf(state.workflows().keySet());
    }

    synchronized Run start(String workflow, String mode, JsonNode input) throws IOException {
        if (!List.of("test", "production").contains(mode)) throw new IllegalArgumentException("Invalid run mode");
        Run run = newRun(requireWorkflow(workflow), mode, input);
        save(run);
        return run;
    }

    synchronized Map<String, String> experiment(String baseline, String candidate, JsonNode input) throws IOException {
        Run left = newRun(requireWorkflow(baseline), "test", input);
        Run right = newRun(requireWorkflow(candidate), "test", input);
        var runs = new LinkedHashMap<>(state.runs());
        runs.put(left.id(), left);
        runs.put(right.id(), right);
        commit(new State(state.workflows(), runs));
        return Map.of("baseline", left.id(), "candidate", right.id());
    }

    private Run newRun(Workflow workflow, String mode, JsonNode input) {
        return new Run(UUID.randomUUID().toString(), workflow, mode, input, 0, 0,
                "queued", null, List.of(), List.of())
                .event("run.started", Main.JSON.createObjectNode().put("revision", workflow.key()).put("mode", mode),
                        clock.millis());
    }

    private Workflow requireWorkflow(String key) {
        Workflow workflow = state.workflows().get(key);
        if (workflow == null) throw new Missing("Unknown workflow " + key);
        return workflow;
    }

    synchronized Run get(String id) {
        Run run = state.runs().get(id);
        if (run == null) throw new Missing("Unknown run " + id);
        return run;
    }

    synchronized List<Map<String, String>> runs() {
        return state.runs().values().stream()
                .map(run -> Map.of("id", run.id(), "workflow", run.workflow().key(),
                        "status", run.status(), "mode", run.mode()))
                .toList();
    }

    synchronized Job claim(Worker worker) throws IOException {
        long now = clock.millis();
        for (String id : List.copyOf(state.runs().keySet())) {
            Run run = state.runs().get(id);
            if (run.claim() != null && run.claim().lease().expired(now)) {
                run = fail(run, "lease.expired", Main.JSON.createObjectNode().put("runner", run.claim().runner()), now);
                save(run);
            }
            if (!run.status().equals("queued")) continue;
            Workflow.Step step = run.workflow().steps().get(run.step());
            StepTarget target = StepTarget.of(step.capability(), step.owner());
            if (worker.targets().stream().noneMatch(offer -> target.accepts(offer.capability(), offer.owner()))) continue;

            var claim = new Run.Claim(worker.name(), UUID.randomUUID().toString(), now + LEASE_MILLIS);
            Run claimed = run.change(run.step(), run.attempt() + 1, "running", claim, run.outputs())
                    .event("step.claimed", Main.JSON.createObjectNode().put("runner", worker.name())
                            .put("capability", step.capability()).put("owner", step.owner()), now);
            save(claimed);
            return new Job(run.id(), claim.token(), run.mode(), step, run.input(), run.outputs(),
                    run.workflow().knowledge().get(step.owner()), run.workflow().knowledge().keySet().stream().sorted().toList());
        }
        return null;
    }

    synchronized void event(String id, Worker worker, String token, String kind, JsonNode details) throws IOException {
        long now = clock.millis();
        if (!List.of("context.selected", "model.requested", "model.responded", "tool.proposed",
                "tool.allowed", "tool.denied", "tool.executed").contains(kind)) {
            throw new IllegalArgumentException("Unsupported runner event");
        }
        save(active(id, worker, token, now).event(kind, details, now));
    }

    synchronized void finish(String id, Worker worker, String token, boolean successful, JsonNode result) throws IOException {
        long now = clock.millis();
        Run run = active(id, worker, token, now);
        if (!successful) {
            save(fail(run, "step.failed", result, now));
            return;
        }
        var outputs = new ArrayList<>(run.outputs());
        outputs.add(result);
        int next = run.step() + 1;
        boolean done = next == run.workflow().steps().size();
        Run updated = run.event("step.completed", result, now)
                .change(next, 0, done ? "completed" : "queued", null, List.copyOf(outputs));
        if (done) updated = updated.event("run.completed", Main.JSON.createObjectNode(), now);
        save(updated);
    }

    private Run active(String id, Worker worker, String token, long now) {
        Run run = get(id);
        if (run.claim() == null || !run.claim().runner().equals(worker.name())
                || !run.claim().lease().accepts(token, now)) {
            throw new Conflict("Step lease is no longer active");
        }
        return run;
    }

    private Run fail(Run run, String kind, JsonNode details, long now) {
        int maxAttempts = run.workflow().steps().get(run.step()).maxAttempts();
        boolean retry = StepOutcome.of(false, run.attempt(), maxAttempts).retry();
        return run.event(kind, details, now)
                .event("step.retry-decision", Main.JSON.createObjectNode().put("retry", retry)
                        .put("maxAttempts", maxAttempts), now)
                .change(run.step(), run.attempt(), retry ? "queued" : "failed", null, run.outputs());
    }

    private void save(Run run) throws IOException {
        var runs = new LinkedHashMap<>(state.runs());
        runs.put(run.id(), run);
        commit(new State(state.workflows(), runs));
    }

    private void commit(State next) throws IOException {
        Path tmp = Files.createTempFile(file.toAbsolutePath().getParent(), "relay-", ".tmp");
        try {
            Main.JSON.writeValue(tmp.toFile(), next);
            try (var channel = java.nio.channels.FileChannel.open(tmp, java.nio.file.StandardOpenOption.WRITE)) {
                channel.force(true);
            }
            Files.move(tmp, file, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
            state = next;
        } finally {
            Files.deleteIfExists(tmp);
        }
    }

    static final class Conflict extends RuntimeException {
        Conflict(String message) { super(message); }
    }
    static final class Missing extends RuntimeException {
        Missing(String message) { super(message); }
    }
}
