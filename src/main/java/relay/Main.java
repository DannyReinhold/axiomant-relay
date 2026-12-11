package relay;

import com.fasterxml.jackson.core.StreamReadFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.json.JsonMapper;
import com.fasterxml.jackson.dataformat.yaml.YAMLFactory;
import java.nio.file.Path;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.context.annotation.Configuration;

import javax.sql.DataSource;

public final class Main {
    static final ObjectMapper JSON = JsonMapper.builder().enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION).build();
    static final ObjectMapper YAML = new ObjectMapper(YAMLFactory.builder()
            .enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION).build());

    public static void main(String[] args) throws Exception {
        if (args.length != 1) throw new IllegalArgumentException("Expected control-plane, runner or import-state");
        switch (args[0]) {
            case "control-plane", "import-state" -> runControlPlane(args[0]);
            case "runner" -> new Runner(required("RELAY_WORKER_KEY")).run();
            default -> throw new IllegalArgumentException("Expected control-plane, runner or import-state");
        }
    }

    private static void runControlPlane(String role) throws Exception {
        boolean importing = role.equals("import-state");
        String snapshot = importing ? required("RELAY_IMPORT_STATE") : null;
        String adminKey = importing ? null : required("RELAY_ADMIN_KEY");
        JsonNode workers = importing ? null : JSON.readTree(required("RELAY_WORKERS"));
        var context = SpringApplication.run(DatabaseConfiguration.class);
        try {
            var controlPlane = new ControlPlane(context.getBean(DataSource.class), null);
            if (importing) {
                controlPlane.importSnapshot(Path.of(snapshot));
                System.out.println("Relay snapshot imported");
                context.close();
            } else {
                var server = new Api(controlPlane, adminKey, workers).start();
                context.addApplicationListener(event -> {
                    if (event instanceof org.springframework.context.event.ContextClosedEvent) server.stop(1);
                });
            }
        } catch (Exception failure) {
            context.close();
            throw failure;
        }
    }

    @Configuration(proxyBeanMethods = false)
    @EnableAutoConfiguration
    static class DatabaseConfiguration {}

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
