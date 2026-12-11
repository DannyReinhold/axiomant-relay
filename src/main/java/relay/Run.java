package relay;
import relay.domain.StepLease;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.ArrayList;
import java.util.List;

record Run(String id, Workflow workflow, String mode, JsonNode input, int step, int attempt,
           String status, Claim claim, List<JsonNode> outputs, List<Event> trace) {
    record Claim(String runner, String token, long expiresAt) {
        StepLease lease() {
            return StepLease.of(token, expiresAt);
        }
    }

    record Event(long sequence, long time, String step, int attempt, String kind, JsonNode details) {}

    Run change(int step, int attempt, String status, Claim claim, List<JsonNode> outputs) {
        return new Run(id, workflow, mode, input, step, attempt, status, claim, outputs, trace);
    }

    Run event(String kind, JsonNode details, long time) {
        var events = new ArrayList<>(trace);
        String stepId = step == workflow.steps().size() ? null : workflow.steps().get(step).id();
        events.add(new Event(events.size() + 1L, time, stepId, attempt, kind, details));
        return new Run(id, workflow, mode, input, step, attempt, status, claim, outputs, List.copyOf(events));
    }
}
