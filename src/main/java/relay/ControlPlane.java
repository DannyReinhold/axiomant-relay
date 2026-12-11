package relay;
import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.jdbc.support.JdbcTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import relay.domain.StepOutcome;
import relay.domain.StepTarget;

import javax.sql.DataSource;
import java.io.IOException;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.function.LongSupplier;

final class ControlPlane {
    static final long LEASE_MILLIS = 120_000L;

    record State(Map<String, Workflow> workflows, Map<String, Run> runs) {}
    record Target(String capability, String owner) {}
    record Worker(String name, String key, List<Target> targets) {}
    record Job(String runId, String token, String mode, Workflow.Step step, JsonNode input,
               List<JsonNode> outputs, String knowledge, List<String> availableOwners) {}

    private final RelayDatabase database;
    private final TransactionTemplate transactions;
    private final LongSupplier clock;

    ControlPlane(DataSource dataSource, LongSupplier clock) {
        database = new RelayDatabase(dataSource);
        transactions = new TransactionTemplate(new JdbcTransactionManager(dataSource));
        this.clock = clock == null ? database::now : clock;
    }

    Workflow publish(String yaml) throws IOException {
        Workflow workflow = Main.YAML.readValue(yaml, Workflow.class);
        return transactions.execute(status -> database.register(workflow));
    }

    List<String> workflows() {
        return database.workflows();
    }

    Run start(String workflow, String mode, JsonNode input) {
        if (!List.of("test", "production").contains(mode)) throw new IllegalArgumentException("Invalid run mode");
        return transactions.execute(status -> {
            long now = clock.getAsLong();
            Run run = newRun(database.workflow(workflow), mode, input, now);
            database.insert(run, now);
            return run;
        });
    }

    Map<String, String> experiment(String baseline, String candidate, JsonNode input) {
        return transactions.execute(status -> {
            long now = clock.getAsLong();
            Run left = newRun(database.workflow(baseline), "test", input, now);
            Run right = newRun(database.workflow(candidate), "test", input, now);
            database.insert(left, now);
            database.insert(right, now);
            return Map.of("baseline", left.id(), "candidate", right.id());
        });
    }

    void importSnapshot(Path file) throws IOException {
        State snapshot = Main.JSON.readValue(file.toFile(), State.class);
        transactions.executeWithoutResult(status -> {
            database.requireEmptyForImport();
            snapshot.workflows().values().forEach(database::register);
            for (Run run : snapshot.runs().values()) {
                if (!database.workflow(run.workflow().key()).equals(run.workflow())) {
                    throw new IllegalArgumentException("Snapshot has inconsistent workflow for run " + run.id());
                }
                database.insert(run, run.trace().getFirst().time());
            }
        });
    }

    private Run newRun(Workflow workflow, String mode, JsonNode input, long now) {
        return new Run(UUID.randomUUID().toString(), workflow, mode, input, 0, 0,
                "queued", null, List.of(), List.of())
                .event("run.started", Main.JSON.createObjectNode().put("revision", workflow.key()).put("mode", mode),
                        now);
    }

    Run get(String id) {
        return database.inspect(id);
    }

    List<Map<String, String>> runs() {
        return database.runs();
    }

    Job claim(Worker worker) {
        return transactions.execute(status -> {
            long now = clock.getAsLong();
            for (Run expired : database.expired(now)) {
                if (expired.claim().lease().expired(now)) {
                    database.update(fail(expired, "lease.expired",
                            Main.JSON.createObjectNode().put("runner", expired.claim().runner()), now));
                }
            }

            Run run = database.queued(worker.targets());
            if (run == null) return null;
            Workflow.Step step = run.workflow().steps().get(run.step());
            StepTarget target = StepTarget.of(step.capability(), step.owner());
            if (worker.targets().stream().noneMatch(offer -> target.accepts(offer.capability(), offer.owner()))) {
                throw new IllegalStateException("Stored queue target does not match workflow");
            }

            long claimedAt = clock.getAsLong();
            var claim = new Run.Claim(worker.name(), UUID.randomUUID().toString(), claimedAt + LEASE_MILLIS);
            Run claimed = run.change(run.step(), run.attempt() + 1, "running", claim, run.outputs())
                    .event("step.claimed", Main.JSON.createObjectNode().put("runner", worker.name())
                            .put("capability", step.capability()).put("owner", step.owner()), claimedAt);
            database.update(claimed);
            return new Job(run.id(), claim.token(), run.mode(), step, run.input(), run.outputs(),
                    run.workflow().knowledge().get(step.owner()), run.workflow().knowledge().keySet().stream().sorted().toList());
        });
    }

    void event(String id, Worker worker, String token, String kind, JsonNode details) {
        if (!List.of("context.selected", "model.requested", "model.responded", "tool.proposed",
                "tool.allowed", "tool.denied", "tool.executed").contains(kind)) {
            throw new IllegalArgumentException("Unsupported runner event");
        }
        transactions.executeWithoutResult(status -> {
            Run run = database.lock(id);
            long now = clock.getAsLong();
            checkLease(run, worker, token, now);
            database.append(run.event(kind, details, now));
        });
    }

    void finish(String id, Worker worker, String token, boolean successful, JsonNode result) {
        transactions.executeWithoutResult(status -> {
            Run run = database.lock(id);
            long now = clock.getAsLong();
            checkLease(run, worker, token, now);
            if (!successful) {
                database.update(fail(run, "step.failed", result, now));
                return;
            }
            var outputs = new ArrayList<>(run.outputs());
            outputs.add(result);
            int next = run.step() + 1;
            boolean done = next == run.workflow().steps().size();
            Run updated = run.event("step.completed", result, now)
                    .change(next, 0, done ? "completed" : "queued", null, List.copyOf(outputs));
            if (done) updated = updated.event("run.completed", Main.JSON.createObjectNode(), now);
            database.update(updated);
        });
    }

    private static void checkLease(Run run, Worker worker, String token, long now) {
        if (run.claim() == null || !run.claim().runner().equals(worker.name())
                || !run.claim().lease().accepts(token, now)) {
            throw new Conflict("Step lease is no longer active");
        }
    }

    private Run fail(Run run, String kind, JsonNode details, long now) {
        int maxAttempts = run.workflow().steps().get(run.step()).maxAttempts();
        boolean retry = StepOutcome.of(false, run.attempt(), maxAttempts).retry();
        return run.event(kind, details, now)
                .event("step.retry-decision", Main.JSON.createObjectNode().put("retry", retry)
                        .put("maxAttempts", maxAttempts), now)
                .change(run.step(), run.attempt(), retry ? "queued" : "failed", null, run.outputs());
    }

    static final class Conflict extends RuntimeException {
        Conflict(String message) { super(message); }
    }
    static final class Missing extends RuntimeException {
        Missing(String message) { super(message); }
    }
}
