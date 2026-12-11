package relay;
import relay.domain.KnowledgeAccess;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class ControlPlaneTest {
    @TempDir Path temp;

    @Test
    void routesByOwnerAndRejectsLateCompletionAfterRestart() throws Exception {
        Path state = temp.resolve("state.json");
        var clock = new AdjustableClock();
        var store = new ControlPlane(state, clock);
        store.publish("""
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
                """);
        var catalog = worker("catalog");
        var review = worker("review");
        String id = store.start("demo/first", "test", Main.JSON.createObjectNode()).id();
        assertNull(store.claim(review));
        var first = store.claim(catalog);
        assertEquals("catalog facts", first.knowledge());
        assertNull(store.claim(catalog));

        clock.millis += ControlPlane.LEASE_MILLIS;
        var restarted = new ControlPlane(state, clock);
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
