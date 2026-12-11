package relay;
import relay.domain.KnowledgeAccess;

import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;

import static org.junit.jupiter.api.Assertions.*;

class ControlPlaneTest {
    @TempDir Path temp;

    @Test
    @EnabledIfEnvironmentVariable(named = "RELAY_TEST_JDBC_URL", matches = ".+")
    void routesByOwnerAndRejectsLateCompletionAfterRestart() throws Exception {
        var dataSource = migrateDatabase();
        var clock = new AdjustableClock();
        var store = new ControlPlane(dataSource, clock::millis);
        store.publish(WORKFLOW);
        var catalog = worker("catalog");
        var review = worker("review");
        String id = store.start("demo/first", "test", Main.JSON.createObjectNode()).id();
        assertNull(store.claim(review));
        var first = store.claim(catalog);
        assertEquals("catalog facts", first.knowledge());
        assertNull(store.claim(catalog));

        clock.millis += ControlPlane.LEASE_MILLIS;
        var restarted = new ControlPlane(dataSource, clock::millis);
        assertThrows(ControlPlane.Conflict.class, () -> restarted.finish(
                id, catalog, first.token(), true, Main.JSON.createObjectNode()));
        var retry = restarted.claim(catalog);
        assertNotEquals(first.token(), retry.token());
        var plan = Main.JSON.createObjectNode().put("plan", "accepted");
        restarted.finish(id, catalog, retry.token(), true, plan);

        var next = restarted.claim(review);
        assertEquals("reviewer facts", next.knowledge());
        assertEquals(List.of(plan), next.outputs());
        restarted.finish(id, review, next.token(), true, Main.JSON.createObjectNode());
        Run done = restarted.get(id);
        assertEquals("completed", done.status());
        assertEquals(List.of("run.started", "step.claimed", "lease.expired", "step.retry-decision",
                "step.claimed", "step.completed", "step.claimed", "step.completed", "run.completed"),
                done.trace().stream().map(Run.Event::kind).toList());
    }

    @Test
    void modulePolicyRejectsUnownedKnowledgeEvenWhenToolIsEnabled() {
        var policy = KnowledgeAccess.of("catalog", true);
        assertTrue(policy.permits("read_module_knowledge", "catalog"));
        assertFalse(policy.permits("read_module_knowledge", "review"));
        assertFalse(policy.permits("other", "catalog"));
        assertFalse(KnowledgeAccess.of("catalog", false).permits("read_module_knowledge", "catalog"));
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "RELAY_TEST_JDBC_URL", matches = ".+")
    void concurrentControlPlanesOnlyClaimOneLeaseAndAppendOrderedEvents() throws Exception {
        var dataSource = migrateDatabase();
        var left = new ControlPlane(dataSource, null);
        var right = new ControlPlane(dataSource, null);
        left.publish(WORKFLOW);
        var runner = worker("catalog");
        String id = left.start("demo/first", "test", Main.JSON.createObjectNode()).id();
        var gate = new CountDownLatch(1);
        try (var pool = Executors.newFixedThreadPool(2)) {
            var a = pool.submit(() -> { gate.await(); return left.claim(runner); });
            var b = pool.submit(() -> { gate.await(); return right.claim(runner); });
            gate.countDown();
            var first = a.get();
            var second = b.get();
            assertTrue((first == null) ^ (second == null));
            var job = first == null ? second : first;

            var details = Main.JSON.createObjectNode();
            var eventA = pool.submit(() -> left.event(id, runner, job.token(), "model.requested", details));
            var eventB = pool.submit(() -> right.event(id, runner, job.token(), "model.responded", details));
            eventA.get();
            eventB.get();
            assertEquals(List.of(1L, 2L, 3L, 4L), left.get(id).trace().stream().map(Run.Event::sequence).toList());
        }
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "RELAY_TEST_JDBC_URL", matches = ".+")
    void importsLegacySnapshotWithRunIdsAndTrace() throws Exception {
        var dataSource = migrateDatabase();
        var store = new ControlPlane(dataSource, () -> 1000L);
        Workflow workflow = Main.YAML.readValue(WORKFLOW, Workflow.class);
        Run old = new Run("legacy-run", workflow, "production", Main.JSON.createObjectNode(), 0, 0,
                "queued", null, List.of(), List.of()).event("run.started", Main.JSON.createObjectNode(), 900L);
        Path snapshot = temp.resolve("state.json");
        Main.JSON.writeValue(snapshot.toFile(), new ControlPlane.State(
                java.util.Map.of(workflow.key(), workflow), java.util.Map.of(old.id(), old)));
        store.importSnapshot(snapshot);
        assertEquals(old, store.get(old.id()));
        assertThrows(ControlPlane.Conflict.class, () -> store.importSnapshot(snapshot));
        assertEquals(old.id(), store.claim(worker("catalog")).runId());
    }

    private static DriverManagerDataSource migrateDatabase() {
        var dataSource = new DriverManagerDataSource(System.getenv("RELAY_TEST_JDBC_URL"),
                Main.env("RELAY_TEST_DB_USER", "relay"), Main.env("RELAY_TEST_DB_PASSWORD", "relay"));
        String schema = "relay_test_" + UUID.randomUUID().toString().replace("-", "");
        Flyway.configure().dataSource(dataSource).schemas(schema).load().migrate();
        dataSource.setSchema(schema);
        return dataSource;
    }

    private static final String WORKFLOW = """
                name: demo
                revision: first
                knowledge:
                  catalog: catalog facts
                  review: reviewer facts
                steps:
                  - id: plan
                    capability: draft
                    owner: catalog
                    model: fixture
                    prompt: Draft a plan
                    context: bare
                    maxAttempts: 2
                  - id: review
                    capability: draft
                    owner: review
                    model: fixture
                    prompt: Review the plan
                    context: full
                """;

    private static ControlPlane.Worker worker(String owner) {
        return new ControlPlane.Worker(owner, owner + "-key", List.of(new ControlPlane.Target("draft", owner)));
    }

    private static final class AdjustableClock extends Clock {
        private long millis;

        @Override public long millis() { return millis; }
        @Override public Instant instant() { return Instant.ofEpochMilli(millis); }
        @Override public ZoneId getZone() { return ZoneOffset.UTC; }
        @Override public Clock withZone(ZoneId zone) { return Clock.fixed(instant(), zone); }
    }
}
