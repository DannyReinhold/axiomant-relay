package relay;
import relay.domain.ContextPolicy;

import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;

record Workflow(String name, String revision, List<Step> steps, Map<String, String> knowledge) {
    Workflow {
        requireIdentifier(name);
        requireIdentifier(revision);
        steps = List.copyOf(steps);
        knowledge = Map.copyOf(knowledge);
        if (steps.isEmpty()) throw new IllegalArgumentException("A workflow requires at least one step");
        var ids = new HashSet<String>();
        for (Step step : steps) {
            if (!ids.add(step.id())) throw new IllegalArgumentException("Duplicate step " + step.id());
        }
    }

    String key() {
        return name + "/" + revision;
    }

    static void requireIdentifier(String value) {
        if (value == null || !value.matches("[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}")) {
            throw new IllegalArgumentException("Invalid identifier: " + value);
        }
    }

    record Step(String id, String capability, String owner, String model, String prompt,
                String context, boolean knowledgeTool, Integer maxAttempts) {
        Step {
            requireIdentifier(id);
            requireIdentifier(capability);
            requireIdentifier(owner);
            Objects.requireNonNull(prompt, "prompt");
            Objects.requireNonNull(model, "model");
            ContextPolicy.of(context);
            maxAttempts = maxAttempts == null ? 1 : maxAttempts;
            if (maxAttempts < 1 || maxAttempts > 5) throw new IllegalArgumentException("maxAttempts must be 1–5");
        }
    }
}
