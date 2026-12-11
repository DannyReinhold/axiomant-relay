package relay;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.IOException;
import java.util.List;

final class Mcp {
    private record Tool(String name, String description, List<String> fields) {}

    private static final List<Tool> TOOLS = List.of(
            new Tool("list_workflows", "List immutable workflow revisions", List.of()),
            new Tool("publish_workflow", "Register a workflow revision from YAML", List.of("yaml")),
            new Tool("list_runs", "List test and production runs", List.of()),
            new Tool("start_test", "Queue a test run of an immutable revision", List.of("workflow", "input")),
            new Tool("start_experiment", "Run two revisions with identical input", List.of("baseline", "candidate", "input")),
            new Tool("inspect_run", "Read the trace, outputs and status of a run", List.of("id")),
            new Tool("compare_runs", "Compare two run traces", List.of("baseline", "candidate")));

    private final Api api;

    Mcp(Api api) { this.api = api; }

    JsonNode handle(JsonNode request) {
        if (request == null || !request.isObject() || !request.path("jsonrpc").asText().equals("2.0")) {
            return error(Main.JSON.nullNode(), -32600, "Invalid Request");
        }
        JsonNode id = request.get("id");
        if (id == null) return null;
        ObjectNode reply = Main.JSON.createObjectNode().put("jsonrpc", "2.0");
        reply.set("id", id);
        JsonNode params = request.path("params");
        switch (request.path("method").asText()) {
            case "initialize" -> {
                ObjectNode result = reply.putObject("result");
                String requested = params.path("protocolVersion").asText();
                result.put("protocolVersion", List.of("2025-03-26", "2025-06-18", "2025-11-25")
                        .contains(requested) ? requested : "2025-11-25");
                result.putObject("capabilities").putObject("tools");
                result.putObject("serverInfo").put("name", "axiomant-relay").put("version", "0.1.0");
            }
            case "ping" -> reply.putObject("result");
            case "tools/list" -> {
                var list = reply.putObject("result").putArray("tools");
                for (Tool tool : TOOLS) {
                    var item = list.addObject().put("name", tool.name()).put("description", tool.description());
                    var schema = item.putObject("inputSchema").put("type", "object");
                    var properties = schema.putObject("properties");
                    var required = schema.putArray("required");
                    for (String field : tool.fields()) {
                        var property = properties.putObject(field);
                        if (!field.equals("input")) property.put("type", "string");
                        required.add(field);
                    }
                }
            }
            case "tools/call" -> {
                String name = params.path("name").asText();
                if (TOOLS.stream().noneMatch(tool -> tool.name().equals(name))) {
                    return error(id, -32602, "Unknown tool");
                }
                var result = reply.putObject("result");
                var content = result.putArray("content").addObject().put("type", "text");
                try {
                    content.put("text", Main.JSON.writeValueAsString(call(name, params.path("arguments"))));
                } catch (IOException | RuntimeException error) {
                    result.put("isError", true);
                    content.put("text", error instanceof IOException ? "Unable to process request document" : error.getMessage());
                }
            }
            default -> { return error(id, -32601, "Method not found"); }
        }
        return reply;
    }

    private Object call(String name, JsonNode args) throws IOException {
        return switch (name) {
            case "list_workflows" -> api.workflows();
            case "publish_workflow" -> api.publish(Main.string(args, "yaml"));
            case "list_runs" -> api.runs();
            case "start_test" -> api.start(Main.JSON.createObjectNode().put("mode", "test")
                    .put("workflow", Main.string(args, "workflow")).set("input", Main.field(args, "input")));
            case "start_experiment" -> api.experiment(args);
            case "inspect_run" -> api.inspect(Main.string(args, "id"));
            case "compare_runs" -> api.compare(args);
            default -> throw new IllegalArgumentException("Unknown tool");
        };
    }

    private static JsonNode error(JsonNode id, int code, String message) {
        ObjectNode reply = Main.JSON.createObjectNode().put("jsonrpc", "2.0");
        reply.set("id", id);
        reply.putObject("error").put("code", code).put("message", message);
        return reply;
    }
}
