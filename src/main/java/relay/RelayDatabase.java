package relay;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.jdbc.core.JdbcTemplate;

import javax.sql.DataSource;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.List;
import java.util.Map;

final class RelayDatabase {
    private static final TypeReference<List<JsonNode>> OUTPUTS = new TypeReference<>() {};
    private static final TypeReference<List<Run.Event>> TRACE = new TypeReference<>() {};
    private static final String RUNS = """
            FROM relay_run r JOIN relay_workflow w USING (workflow_key)
            """;

    private final JdbcTemplate jdbc;

    RelayDatabase(DataSource dataSource) {
        jdbc = new JdbcTemplate(dataSource);
    }

    long now() {
        return jdbc.queryForObject("SELECT floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint", Long.class);
    }

    Workflow register(Workflow workflow) {
        jdbc.update("""
                INSERT INTO relay_workflow (workflow_key, definition) VALUES (?, ?::jsonb)
                ON CONFLICT (workflow_key) DO NOTHING
                """, workflow.key(), json(workflow));
        Workflow existing = workflow(workflow.key());
        if (!existing.equals(workflow)) {
            throw new ControlPlane.Conflict("A revision is immutable: " + workflow.key());
        }
        return existing;
    }

    Workflow workflow(String key) {
        return jdbc.query("SELECT definition FROM relay_workflow WHERE workflow_key = ?",
                (row, index) -> parse(row.getString("definition"), Workflow.class), key)
                .stream().findFirst().orElseThrow(() -> new ControlPlane.Missing("Unknown workflow " + key));
    }

    List<String> workflows() {
        return jdbc.queryForList("SELECT workflow_key FROM relay_workflow ORDER BY registered_at, workflow_key", String.class);
    }

    List<Map<String, String>> runs() {
        return jdbc.query("SELECT id, workflow_key, status, mode FROM relay_run ORDER BY created_ms, id",
                (row, index) -> Map.of("id", row.getString("id"), "workflow", row.getString("workflow_key"),
                        "status", row.getString("status"), "mode", row.getString("mode")));
    }

    Run inspect(String id) {
        return jdbc.query("""
                SELECT r.*, w.definition, COALESCE((
                    SELECT jsonb_agg(jsonb_build_object(
                        'sequence', t.sequence, 'time', t.time_ms, 'step', t.step,
                        'attempt', t.attempt, 'kind', t.kind, 'details', t.details) ORDER BY t.sequence)
                    FROM relay_trace t WHERE t.run_id = r.id
                ), '[]'::jsonb) AS trace
                """ + RUNS + "WHERE r.id = ?",
                (row, index) -> run(row, parse(row.getString("trace"), TRACE)), id)
                .stream().findFirst().orElseThrow(() -> new ControlPlane.Missing("Unknown run " + id));
    }

    Run lock(String id) {
        return jdbc.query("SELECT r.*, w.definition " + RUNS + "WHERE r.id = ? FOR UPDATE OF r",
                (row, index) -> run(row, List.of()), id)
                .stream().findFirst().orElseThrow(() -> new ControlPlane.Missing("Unknown run " + id));
    }

    List<Run> expired(long now) {
        return jdbc.query("SELECT r.*, w.definition " + RUNS + """
                WHERE r.status = 'running' AND r.lease_expires_ms <= ?
                ORDER BY r.lease_expires_ms, r.id LIMIT 32 FOR UPDATE OF r SKIP LOCKED
                """, (row, index) -> run(row, List.of()), now);
    }

    Run queued(List<ControlPlane.Target> targets) {
        return jdbc.query("SELECT r.*, w.definition " + RUNS + """
                WHERE r.status = 'queued' AND EXISTS (
                    SELECT 1 FROM jsonb_to_recordset(?::jsonb) AS target(capability text, owner text)
                    WHERE r.capability = target.capability AND r.owner = target.owner
                )
                ORDER BY r.created_ms, r.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED
                """, (row, index) -> run(row, List.of()), json(targets)).stream().findFirst().orElse(null);
    }

    void insert(Run run, long created) {
        var step = currentStep(run);
        jdbc.update("""
                INSERT INTO relay_run (id, workflow_key, mode, input, step_index, attempt, status, capability,
                    owner, runner, lease_token, lease_expires_ms, outputs, created_ms)
                VALUES (?, ?, ?, ?::jsonb, ?, ?, ?, ?, ?, ?, ?, ?, ?::jsonb, ?)
                """, run.id(), run.workflow().key(), run.mode(), json(run.input()), run.step(), run.attempt(),
                run.status(), step == null ? null : step.capability(), step == null ? null : step.owner(),
                run.claim() == null ? null : run.claim().runner(), run.claim() == null ? null : run.claim().token(),
                run.claim() == null ? null : run.claim().expiresAt(), json(run.outputs()), created);
        append(run);
    }

    void update(Run run) {
        var step = currentStep(run);
        var claim = run.claim();
        jdbc.update("""
                UPDATE relay_run SET step_index = ?, attempt = ?, status = ?, capability = ?, owner = ?,
                    runner = ?, lease_token = ?, lease_expires_ms = ?, outputs = ?::jsonb WHERE id = ?
                """, run.step(), run.attempt(), run.status(), step == null ? null : step.capability(),
                step == null ? null : step.owner(), claim == null ? null : claim.runner(),
                claim == null ? null : claim.token(), claim == null ? null : claim.expiresAt(),
                json(run.outputs()), run.id());
        append(run);
    }

    // The caller holds the run row lock, or has just inserted the row in this transaction.
    void append(Run run) {
        if (run.trace().isEmpty()) return;
        long sequence = jdbc.queryForObject(
                "SELECT COALESCE(max(sequence), 0) FROM relay_trace WHERE run_id = ?", Long.class, run.id());
        for (var event : run.trace()) {
            jdbc.update("""
                    INSERT INTO relay_trace (run_id, sequence, time_ms, step, attempt, kind, details)
                    VALUES (?, ?, ?, ?, ?, ?, ?::jsonb)
                    """, run.id(), ++sequence, event.time(), event.step(), event.attempt(), event.kind(), json(event.details()));
        }
    }

    void requireEmptyForImport() {
        jdbc.execute("LOCK TABLE relay_workflow, relay_run IN SHARE ROW EXCLUSIVE MODE");
        if (Boolean.TRUE.equals(jdbc.queryForObject(
                "SELECT EXISTS (SELECT 1 FROM relay_workflow)", Boolean.class))) {
            throw new ControlPlane.Conflict("Import requires an empty Relay database");
        }
    }

    private static Workflow.Step currentStep(Run run) {
        return run.step() == run.workflow().steps().size() ? null : run.workflow().steps().get(run.step());
    }

    private static Run run(ResultSet row, List<Run.Event> trace) throws SQLException {
        String runner = row.getString("runner");
        Run.Claim claim = runner == null ? null : new Run.Claim(runner, row.getString("lease_token"),
                row.getLong("lease_expires_ms"));
        return new Run(row.getString("id"), parse(row.getString("definition"), Workflow.class),
                row.getString("mode"), parse(row.getString("input"), JsonNode.class), row.getInt("step_index"),
                row.getInt("attempt"), row.getString("status"), claim, parse(row.getString("outputs"), OUTPUTS), trace);
    }

    private static String json(Object value) {
        try {
            return Main.JSON.writeValueAsString(value);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("Cannot serialize Relay data", e);
        }
    }

    private static <T> T parse(String value, Class<T> type) {
        try {
            return Main.JSON.readValue(value, type);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("Invalid Relay data in PostgreSQL", e);
        }
    }

    private static <T> T parse(String value, TypeReference<T> type) {
        try {
            return Main.JSON.readValue(value, type);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("Invalid Relay data in PostgreSQL", e);
        }
    }
}
