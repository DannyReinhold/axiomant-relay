package relay;
import relay.domain.StepTarget;
import org.springframework.dao.DataAccessException;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Executors;

final class Api {
    private static final int MAX_BODY = 2_000_000;
    private static final List<String> COMPARABLE = List.of("context.selected", "model.requested",
            "model.responded", "tool.proposed", "tool.allowed", "tool.denied", "tool.executed",
            "step.completed", "step.failed", "step.retry-decision");
    private final ControlPlane store;
    private final String adminKey;
    private final List<ControlPlane.Worker> workers;
    private final Mcp mcp;

    Api(ControlPlane store, String adminKey, JsonNode workers) throws IOException {
        this.store = store;
        this.adminKey = adminKey;
        this.workers = Main.JSON.readerForListOf(ControlPlane.Worker.class).readValue(workers);
        var names = new HashSet<String>();
        var keys = new HashSet<>(List.of(adminKey));
        for (var worker : this.workers) {
            Workflow.requireIdentifier(worker.name());
            if (!names.add(worker.name()) || worker.key() == null || worker.key().isBlank() || !keys.add(worker.key())
                    || worker.targets() == null || worker.targets().isEmpty()) {
                throw new IllegalArgumentException("Each runner needs a unique name, key and at least one target");
            }
            for (var target : worker.targets()) StepTarget.of(target.capability(), target.owner());
        }
        mcp = new Mcp(this);
    }

    HttpServer start() throws IOException {
        var address = new InetSocketAddress(Main.env("RELAY_BIND", "127.0.0.1"),
                Integer.parseInt(Main.env("RELAY_PORT", "8080")));
        var server = HttpServer.create(address, 32);
        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        server.createContext("/", this::handle);
        server.start();
        System.out.println("Axiomant Relay control plane listening on " + server.getAddress());
        return server;
    }

    private void handle(HttpExchange exchange) throws IOException {
        try (exchange) {
            try {
                route(exchange);
            } catch (ControlPlane.Missing error) {
                reply(exchange, 404, Map.of("error", error.getMessage()));
            } catch (ControlPlane.Conflict error) {
                reply(exchange, 409, Map.of("error", error.getMessage()));
            } catch (IllegalArgumentException | JsonProcessingException error) {
                reply(exchange, 400, Map.of("error", error instanceof JsonProcessingException
                        ? "Invalid request document" : error.getMessage()));
            } catch (IOException | DataAccessException error) {
                System.err.println("Control plane I/O failure: " + error.getClass().getSimpleName());
                reply(exchange, 500, Map.of("error", "Control plane I/O failure"));
            }
        }
    }

    private void route(HttpExchange exchange) throws IOException {
        String method = exchange.getRequestMethod();
        String path = exchange.getRequestURI().getPath();
        if (method.equals("GET") && path.equals("/")) {
            try (InputStream ui = Api.class.getResourceAsStream("/index.html")) {
                send(exchange, 200, "text/html; charset=utf-8", ui.readAllBytes());
            }
            return;
        }
        String header = exchange.getRequestHeaders().getFirst("Authorization");
        if (path.startsWith("/runner/")) {
            for (var worker : workers) {
                if (authenticated(header, worker.key())) {
                    runner(exchange, method, path, worker);
                    return;
                }
            }
        } else if (authenticated(header, adminKey)) {
            if (path.equals("/mcp")) {
                if (!method.equals("POST")) { reply(exchange, 405, Map.of("error", "Use POST")); return; }
                String origin = exchange.getRequestHeaders().getFirst("Origin");
                if (origin != null) { reply(exchange, 403, Map.of("error", "Browser origins are disabled")); return; }
                JsonNode response = mcp.handle(Main.JSON.readTree(body(exchange)));
                if (response == null) send(exchange, 202, "application/json", new byte[0]);
                else reply(exchange, 200, response);
                return;
            }
            Object result = switch (method + " " + path) {
                case "GET /api/workflows" -> store.workflows();
                case "GET /api/runs" -> store.runs();
                case "POST /api/workflows" -> publish(new String(body(exchange), StandardCharsets.UTF_8));
                case "POST /api/runs" -> start(Main.JSON.readTree(body(exchange)));
                case "POST /api/experiments" -> experiment(Main.JSON.readTree(body(exchange)));
                case "POST /api/compare" -> compare(Main.JSON.readTree(body(exchange)));
                default -> {
                    if (method.equals("GET") && path.startsWith("/api/runs/")) yield inspect(path.substring(10));
                    throw new ControlPlane.Missing("Unknown endpoint");
                }
            };
            reply(exchange, 200, result);
            return;
        }
        reply(exchange, 401, Map.of("error", "Unauthorized"));
    }

    private void runner(HttpExchange exchange, String method, String path, ControlPlane.Worker worker) throws IOException {
        if (!method.equals("POST")) throw new ControlPlane.Missing("Unknown runner endpoint");
        if (path.equals("/runner/claim")) {
            var job = store.claim(worker);
            if (job == null) send(exchange, 204, "application/json", new byte[0]);
            else reply(exchange, 200, job);
            return;
        }
        JsonNode input = Main.JSON.readTree(body(exchange));
        String id = Main.string(input, "runId");
        String token = Main.string(input, "token");
        switch (path) {
            case "/runner/event" -> store.event(id, worker, token, Main.string(input, "kind"), Main.field(input, "details"));
            case "/runner/finish" -> {
                JsonNode success = Main.field(input, "successful");
                if (!success.isBoolean()) throw new IllegalArgumentException("Expected boolean: successful");
                store.finish(id, worker, token, success.asBoolean(), Main.field(input, "result"));
            }
            default -> throw new ControlPlane.Missing("Unknown runner endpoint");
        }
        reply(exchange, 200, Map.of("accepted", true));
    }

    Object publish(String yaml) throws IOException {
        return Map.of("revision", store.publish(yaml).key());
    }

    Object start(JsonNode args) throws IOException {
        return Map.of("id", store.start(Main.string(args, "workflow"), Main.string(args, "mode"),
                Main.field(args, "input")).id());
    }

    Object experiment(JsonNode args) throws IOException {
        return store.experiment(Main.string(args, "baseline"), Main.string(args, "candidate"), Main.field(args, "input"));
    }

    ObjectNode inspect(String id) {
        return inspect(store.get(id));
    }

    private ObjectNode inspect(Run run) {
        ObjectNode result = Main.JSON.valueToTree(run);
        result.put("revision", run.workflow().key());
        result.remove(List.of("claim", "workflow"));
        return result;
    }

    Object runs() { return store.runs(); }

    Object workflows() { return store.workflows(); }

    Object compare(JsonNode args) {
        Run left = store.get(Main.string(args, "baseline"));
        Run right = store.get(Main.string(args, "candidate"));
        var baseline = comparable(left);
        var candidate = comparable(right);
        var result = Main.JSON.createObjectNode();
        result.set("baseline", inspect(left));
        result.set("candidate", inspect(right));
        result.put("sameInput", left.input().equals(right.input()));
        for (int i = 0; i < Math.max(baseline.size(), candidate.size()); i++) {
            JsonNode a = i < baseline.size() ? baseline.get(i) : Main.JSON.nullNode();
            JsonNode b = i < candidate.size() ? candidate.get(i) : Main.JSON.nullNode();
            if (!a.equals(b)) {
                ObjectNode difference = result.putObject("firstDifference");
                difference.set("baseline", a);
                difference.set("candidate", b);
                break;
            }
        }
        return result;
    }

    private static List<JsonNode> comparable(Run run) {
        var events = new ArrayList<JsonNode>();
        for (var event : run.trace()) {
            if (!COMPARABLE.contains(event.kind())) continue;
            ObjectNode comparable = Main.JSON.valueToTree(event);
            comparable.remove(List.of("sequence", "time"));
            if (event.kind().equals("model.responded") && comparable.get("details") instanceof ObjectNode details) {
                details.remove(List.of("durationMs", "usage", "responseId"));
            }
            events.add(comparable);
        }
        return events;
    }

    private static boolean authenticated(String header, String key) {
        return header != null && MessageDigest.isEqual(header.getBytes(StandardCharsets.UTF_8),
                ("Bearer " + key).getBytes(StandardCharsets.UTF_8));
    }

    private static byte[] body(HttpExchange exchange) throws IOException {
        byte[] bytes = exchange.getRequestBody().readNBytes(MAX_BODY + 1);
        if (bytes.length > MAX_BODY) throw new IllegalArgumentException("Request body exceeds 2 MB");
        return bytes;
    }

    private static void reply(HttpExchange exchange, int status, Object result) throws IOException {
        send(exchange, status, "application/json", Main.JSON.writeValueAsBytes(result));
    }

    private static void send(HttpExchange exchange, int status, String type, byte[] body) throws IOException {
        exchange.getResponseHeaders().set("Content-Type", type);
        exchange.getResponseHeaders().set("Cache-Control", "no-store");
        exchange.sendResponseHeaders(status, body.length == 0 ? -1 : body.length);
        if (body.length > 0) exchange.getResponseBody().write(body);
    }
}
