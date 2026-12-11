package relay;

import com.fasterxml.jackson.core.StreamReadFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.json.JsonMapper;
import com.fasterxml.jackson.dataformat.yaml.YAMLFactory;
import java.nio.file.Path;
import java.time.Clock;

public final class Main {
    static final ObjectMapper JSON = JsonMapper.builder().enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION).build();
    static final ObjectMapper YAML = new ObjectMapper(YAMLFactory.builder()
            .enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION).build());

    public static void main(String[] args) throws Exception {
        if (args.length != 1) throw new IllegalArgumentException("Expected control-plane or runner");
        switch (args[0]) {
            case "control-plane" -> {
                var store = new ControlPlane(Path.of(env("RELAY_STATE", "relay-data/state.json")), Clock.systemUTC());
                new Api(store, required("RELAY_ADMIN_KEY"), JSON.readTree(required("RELAY_WORKERS"))).start();
            }
            case "runner" -> new Runner(required("RELAY_WORKER_KEY")).run();
            default -> throw new IllegalArgumentException("Expected control-plane or runner");
        }
    }

    static String env(String key, String fallback) {
        return System.getenv().getOrDefault(key, fallback);
    }

    static String required(String key) {
        String value = env(key, "");
        if (value.isBlank()) throw new IllegalArgumentException("Missing environment variable " + key);
        return value;
    }

    static String string(JsonNode node, String field) {
        JsonNode value = field(node, field);
        if (!value.isTextual() || value.asText().isBlank()) throw new IllegalArgumentException("Expected text: " + field);
        return value.asText();
    }

    static JsonNode field(JsonNode node, String field) {
        JsonNode value = node == null ? null : node.get(field);
        if (value == null || value.isNull()) throw new IllegalArgumentException("Missing field " + field);
        return value;
    }
}
