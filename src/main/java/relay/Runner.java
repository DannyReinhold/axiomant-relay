package relay;
import relay.domain.ContextPolicy;
import relay.domain.KnowledgeAccess;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.Objects;

final class Runner {
    private static final String KNOWLEDGE_TOOL = "read_module_knowledge";
    private static final int MAX_MODEL_CALLS = 3;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    private final String base = Main.env("RELAY_URL", "http://127.0.0.1:8080").replaceFirst("/+$", "");
    private final String workerKey;

    Runner(String workerKey) {
        this.workerKey = workerKey;
    }

    void run() throws InterruptedException {
        while (!Thread.currentThread().isInterrupted()) {
            try {
                JsonNode claim = relay("/runner/claim", Main.JSON.createObjectNode());
                if (claim == null) {
                    Thread.sleep(800);
                    continue;
                }
                execute(Main.JSON.treeToValue(claim, ControlPlane.Job.class));
            } catch (IOException failure) {
                System.err.println("Runner: " + failure.getMessage());
                Thread.sleep(1500);
            }
        }
    }

    private void execute(ControlPlane.Job job) throws IOException, InterruptedException {
        JsonNode output;
        boolean success;
        try {
            output = modelStep(job);
            success = true;
        } catch (IOException | RuntimeException error) {
            output = Main.JSON.createObjectNode().put("error", error instanceof StepFailure
                    ? error.getMessage() : "Step transport or response failure: " + error.getClass().getSimpleName());
            success = false;
        }
        relay("/runner/finish", lease(job).put("successful", success).set("result", output));
    }

    private JsonNode modelStep(ControlPlane.Job job) throws IOException, InterruptedException {
        Workflow.Step step = job.step();
        boolean include = ContextPolicy.of(step.context()).includesKnowledge() && job.knowledge() != null;
        ObjectNode context = Main.JSON.createObjectNode().put("policy", step.context()).put("owner", step.owner());
        var sources = context.putArray("sources");
        for (String owner : job.availableOwners()) {
            sources.addObject().put("owner", owner).put("decision",
                    !owner.equals(step.owner()) ? "outside-ownership" : include ? "included" : "excluded-by-policy");
        }
        event(job, "context.selected", context);

        ObjectNode request = Main.JSON.createObjectNode().put("model", step.model());
        var messages = request.putArray("messages");
        messages.addObject().put("role", "system").put("content", step.prompt());
        ObjectNode input = Main.JSON.createObjectNode();
        input.set("input", job.input());
        input.set("previousOutputs", Main.JSON.valueToTree(job.outputs()));
        if (include) input.put("moduleKnowledge", job.knowledge());
        messages.addObject().put("role", "user").put("content", input.toString());
        if (step.knowledgeTool()) {
            ObjectNode function = request.putArray("tools").addObject().put("type", "function")
                    .putObject("function").put("name", KNOWLEDGE_TOOL)
                    .put("description", "Read the knowledge entry for the current module");
            var schema = function.putObject("parameters").put("type", "object");
            schema.putObject("properties").putObject("owner").put("type", "string").put("const", step.owner());
            schema.putArray("required").add("owner");
        }
        for (int call = 1; call <= MAX_MODEL_CALLS; call++) {
            event(job, "model.requested", request);
            long start = System.nanoTime();
            JsonNode response = step.model().equals("fixture") ? fixture(job, call) : provider(request);
            JsonNode choice = response.path("choices").path(0);
            JsonNode message = choice.path("message");
            var details = Main.JSON.createObjectNode().put("model", response.path("model").asText(step.model()))
                    .put("responseId", response.path("id").asText())
                    .put("durationMs", Duration.ofNanos(System.nanoTime() - start).toMillis());
            details.set("usage", response.path("usage"));
            details.set("finishReason", choice.path("finish_reason"));
            details.set("message", visibleMessage(message));
            event(job, "model.responded", details);
            if (!message.isObject()) throw new StepFailure("Provider returned no assistant message");

            JsonNode tools = message.path("tool_calls");
            if (!tools.isArray() || tools.isEmpty()) {
                if (!message.path("content").isTextual()) throw new StepFailure("Provider returned no text");
                return Main.JSON.createObjectNode().put("text", message.path("content").asText());
            }
            if (call == MAX_MODEL_CALLS) throw new StepFailure("Model call budget exhausted");
            messages.add(visibleMessage(message));
            for (JsonNode tool : tools) {
                messages.addObject().put("role", "tool").put("tool_call_id", Main.string(tool, "id"))
                        .put("content", invoke(job, tool));
            }
        }
        throw new IllegalStateException("Unreachable model call state");
    }

    private static ObjectNode visibleMessage(JsonNode message) {
        ObjectNode visible = Main.JSON.createObjectNode().put("role", "assistant");
        visible.set("content", message.path("content").isMissingNode() ? Main.JSON.nullNode() : message.get("content"));
        if (message.has("tool_calls")) visible.set("tool_calls", message.get("tool_calls"));
        return visible;
    }

    private String invoke(ControlPlane.Job job, JsonNode tool) throws IOException, InterruptedException {
        JsonNode function = tool.path("function");
        String name = function.path("name").asText();
        event(job, "tool.proposed", tool);
        String owner = "";
        try {
            JsonNode arguments = Main.JSON.readTree(function.path("arguments").asText());
            if (arguments != null) owner = arguments.path("owner").asText();
        } catch (com.fasterxml.jackson.core.JsonProcessingException ignored) {
            // Invalid arguments fall through to the same denial as a mismatched owner.
        }
        var decision = Main.JSON.createObjectNode().put("toolCallId", tool.path("id").asText())
                .put("tool", name).put("requestedOwner", owner).put("assignedOwner", job.step().owner())
                .put("policy", "module-knowledge");
        boolean allowed = KnowledgeAccess.of(job.step().owner(), job.step().knowledgeTool()).permits(name, owner);
        event(job, allowed ? "tool.allowed" : "tool.denied", decision);
        if (!allowed) return "Denied by module ownership or tool policy";
        String result = Objects.requireNonNullElse(job.knowledge(), "No knowledge entry for this module");
        event(job, "tool.executed", decision.deepCopy().put("result", result));
        return result;
    }

    private static JsonNode fixture(ControlPlane.Job job, int call) {
        var response = Main.JSON.createObjectNode().put("model", "fixture");
        var message = response.putArray("choices").addObject().putObject("message");
        if (job.step().knowledgeTool() && call == 1) {
            message.putArray("tool_calls").addObject().put("id", "fixture-knowledge").put("type", "function")
                    .putObject("function").put("name", KNOWLEDGE_TOOL)
                    .put("arguments", Main.JSON.createObjectNode().put("owner", job.step().owner()).toString());
        } else {
            message.put("content", "Fixture result for " + job.step().id() + " (" + job.step().owner() + ")");
        }
        return response;
    }

    private JsonNode provider(JsonNode request) throws IOException, InterruptedException {
        String url = Main.required("RELAY_MODEL_ENDPOINT");
        return post(url, Main.env("RELAY_MODEL_KEY", ""), request, Duration.ofSeconds(20));
    }

    private void event(ControlPlane.Job job, String kind, JsonNode details) throws IOException, InterruptedException {
        relay("/runner/event", lease(job).put("kind", kind).set("details", details));
    }

    private static ObjectNode lease(ControlPlane.Job job) {
        return Main.JSON.createObjectNode().put("runId", job.runId()).put("token", job.token());
    }

    private JsonNode relay(String path, JsonNode body) throws IOException, InterruptedException {
        return post(base + path, workerKey, body, Duration.ofSeconds(5));
    }

    private JsonNode post(String url, String key, JsonNode body, Duration timeout) throws IOException, InterruptedException {
        var request = HttpRequest.newBuilder(URI.create(url)).timeout(timeout).header("Content-Type", "application/json");
        if (!key.isBlank()) request.header("Authorization", "Bearer " + key);
        var response = http.send(request.POST(HttpRequest.BodyPublishers.ofString(body.toString())).build(),
                info -> HttpResponse.BodySubscribers.limiting(HttpResponse.BodySubscribers.ofByteArray(), 2_000_000));
        if (response.statusCode() == 204) return null;
        if (response.statusCode() != 200) throw new StepFailure("HTTP request returned " + response.statusCode());
        return Main.JSON.readTree(response.body());
    }

    private static final class StepFailure extends IOException {
        StepFailure(String message) { super(message); }
    }
}
