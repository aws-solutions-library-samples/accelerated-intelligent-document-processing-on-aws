// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

package com.amazon.idp.workflows.dmn;

import java.io.StringReader;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.time.LocalDate;
import java.time.LocalTime;
import java.time.ZonedDateTime;
import java.time.temporal.TemporalAccessor;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.kie.api.KieServices;
import org.kie.api.io.Resource;
import org.kie.dmn.api.core.DMNContext;
import org.kie.dmn.api.core.DMNDecisionResult;
import org.kie.dmn.api.core.DMNMessage;
import org.kie.dmn.api.core.DMNModel;
import org.kie.dmn.api.core.DMNResult;
import org.kie.dmn.api.core.DMNRuntime;
import org.kie.dmn.api.core.ast.DecisionNode;
import org.kie.dmn.api.core.ast.DMNNode;
import org.kie.dmn.api.core.ast.InputDataNode;
import org.kie.dmn.api.core.event.AfterEvaluateBKMEvent;
import org.kie.dmn.api.core.event.AfterEvaluateDecisionEvent;
import org.kie.dmn.api.core.event.AfterEvaluateDecisionTableEvent;
import org.kie.dmn.api.core.event.DMNRuntimeEventListener;
import org.kie.dmn.core.internal.utils.DMNRuntimeBuilder;
import org.kie.dmn.feel.lang.types.impl.ComparablePeriod;

/**
 * Evaluates the decisions of one DMN model with Apache KIE, and records what each decision read
 * and produced.
 *
 * <p>Numbers cross the boundary as {@link BigDecimal} in both directions, so an amount is never
 * a binary float anywhere between the case store and the engine. A top-level input whose
 * {@code typeRef} is {@code date}, {@code time} or {@code date and time} is converted from its
 * ISO-8601 string; a date nested inside a structure stays a string and the model converts it
 * with FEEL's {@code date()}.
 */
public final class DmnEvaluator {

  private DmnEvaluator() {}

  /** A model given to the engine: a name (for messages) and its XML. */
  public record ModelSource(String name, String xml) {}

  /** A refusal: the models were not evaluated. */
  public static final class RefusedException extends Exception {
    private final transient List<ModelGuard.Finding> findings;
    private final String code;

    RefusedException(String code, String message, List<ModelGuard.Finding> findings) {
      super(message);
      this.code = code;
      this.findings = findings;
    }

    public String code() {
      return code;
    }

    public List<ModelGuard.Finding> findings() {
      return findings;
    }
  }

  /** Check every model and refuse the set when any finding exists. */
  public static void guard(List<ModelSource> models) throws RefusedException {
    if (models == null || models.isEmpty()) {
      throw new RefusedException("NO_MODELS", "no models were given", List.of());
    }
    Set<String> namespaces = new HashSet<>();
    for (ModelSource model : models) {
      namespaces.add(ModelGuard.namespaceOf(model.xml()));
    }
    List<ModelGuard.Finding> findings = new ArrayList<>();
    for (ModelSource model : models) {
      findings.addAll(ModelGuard.check(model.name(), model.xml(), namespaces));
    }
    if (!findings.isEmpty()) {
      throw new RefusedException("MODEL_REFUSED", "a model names code or is not DMN", findings);
    }
  }

  /** Compile the models into a runtime, refusing them first if they fail the guard. */
  public static DMNRuntime compile(List<ModelSource> models) throws RefusedException {
    guard(models);
    KieServices services = KieServices.Factory.get();
    List<Resource> resources = new ArrayList<>();
    for (ModelSource model : models) {
      Resource resource =
          services.getResources().newReaderResource(new StringReader(model.xml()), "UTF-8");
      resource.setSourcePath(model.name().endsWith(".dmn") ? model.name() : model.name() + ".dmn");
      resources.add(resource);
    }
    var built = DMNRuntimeBuilder.fromDefaults().buildConfiguration().fromResources(resources);
    if (built.isLeft()) {
      String reason = built.cata(Exception::getMessage, ignored -> "");
      throw new RefusedException(
          "COMPILE_FAILED", "the models do not compile: " + reason, List.of());
    }
    DMNRuntime runtime = built.getOrElse(null);
    List<String> compileErrors = new ArrayList<>();
    for (DMNModel model : runtime.getModels()) {
      for (DMNMessage message : model.getMessages(DMNMessage.Severity.ERROR)) {
        compileErrors.add(model.getName() + ": " + message.getText());
      }
    }
    if (!compileErrors.isEmpty()) {
      throw new RefusedException(
          "COMPILE_FAILED", "the models do not compile: " + String.join("; ", compileErrors), List.of());
    }
    return runtime;
  }

  /**
   * Evaluate a model's decisions.
   *
   * @param runtime a runtime from {@link #compile}
   * @param namespace the model's namespace; empty for the only model, or the first
   * @param modelName the model's name; empty to take it from the namespace
   * @param decisions the decision names to evaluate, with their dependencies; empty for all
   * @param context the input values, keyed by input data name
   */
  public static Map<String, Object> evaluate(
      DMNRuntime runtime,
      String namespace,
      String modelName,
      List<String> decisions,
      Map<String, Object> context) {
    DMNModel model = pickModel(runtime, namespace, modelName);
    Trace trace = new Trace(model);
    runtime.addListener(trace);
    try {
      DMNContext dmnContext = runtime.newContext();
      for (Map.Entry<String, Object> entry : toFeel(model, context).entrySet()) {
        dmnContext.set(entry.getKey(), entry.getValue());
      }
      DMNResult result =
          decisions == null || decisions.isEmpty()
              ? runtime.evaluateAll(model, dmnContext)
              : runtime.evaluateByName(model, dmnContext, decisions.toArray(new String[0]));

      List<Map<String, Object>> decisionResults = new ArrayList<>();
      for (DMNDecisionResult decision : result.getDecisionResults()) {
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", decision.getDecisionId());
        item.put("name", decision.getDecisionName());
        item.put("status", decision.getEvaluationStatus().name());
        item.put("result", toJson(decision.getResult()));
        List<Map<String, Object>> messages = messages(decision.getMessages());
        if (!messages.isEmpty()) {
          item.put("messages", messages);
        }
        decisionResults.add(item);
      }
      Map<String, Object> response = new LinkedHashMap<>();
      response.put("ok", true);
      // Ordered, so the response is byte-for-byte the same on every run: Map.of iterates in
      // an order that varies between JVM instances.
      Map<String, Object> described = new LinkedHashMap<>();
      described.put("name", model.getName());
      described.put("namespace", model.getNamespace());
      response.put("model", described);
      response.put("decisions", decisionResults);
      response.put("trace", trace.events);
      response.put("messages", messages(result.getMessages()));
      return response;
    } finally {
      runtime.removeListener(trace);
    }
  }

  private static DMNModel pickModel(DMNRuntime runtime, String namespace, String modelName) {
    List<DMNModel> models = runtime.getModels();
    if (namespace != null && !namespace.isEmpty()) {
      for (DMNModel candidate : models) {
        if (candidate.getNamespace().equals(namespace)
            && (modelName == null || modelName.isEmpty() || candidate.getName().equals(modelName))) {
          return candidate;
        }
      }
      throw new IllegalArgumentException("no model with namespace " + namespace);
    }
    if (modelName != null && !modelName.isEmpty()) {
      for (DMNModel candidate : models) {
        if (candidate.getName().equals(modelName)) {
          return candidate;
        }
      }
      throw new IllegalArgumentException("no model named " + modelName);
    }
    return models.get(0);
  }

  private static List<Map<String, Object>> messages(List<DMNMessage> messages) {
    List<Map<String, Object>> out = new ArrayList<>();
    for (DMNMessage message : messages) {
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("severity", message.getSeverity().name());
      item.put("text", message.getText());
      if (message.getSourceId() != null) {
        item.put("sourceId", message.getSourceId());
      }
      out.add(item);
    }
    return out;
  }

  /** The input values as FEEL expects them: decimals, and dates where the input is typed so. */
  static Map<String, Object> toFeel(DMNModel model, Map<String, Object> context) {
    Map<String, Object> out = new LinkedHashMap<>();
    if (context == null) {
      return out;
    }
    Map<String, String> typeByInput = new LinkedHashMap<>();
    for (InputDataNode input : model.getInputs()) {
      String type = input.getType() == null ? "" : input.getType().getName();
      typeByInput.put(input.getName(), type == null ? "" : type);
    }
    for (Map.Entry<String, Object> entry : context.entrySet()) {
      Object value = toFeelValue(entry.getValue());
      String type = typeByInput.getOrDefault(entry.getKey(), "");
      if (value instanceof String text) {
        try {
          switch (type) {
            case "date" -> value = LocalDate.parse(text);
            case "time" -> value = LocalTime.parse(text);
            case "date and time", "dateTime" -> value = ZonedDateTime.parse(text);
            default -> {}
          }
        } catch (RuntimeException e) {
          // Left as text: the model's own type check reports the mismatch.
        }
      }
      out.put(entry.getKey(), value);
    }
    return out;
  }

  @SuppressWarnings("unchecked")
  static Object toFeelValue(Object value) {
    if (value instanceof BigDecimal) {
      return value;
    }
    if (value instanceof BigInteger integer) {
      return new BigDecimal(integer);
    }
    if (value instanceof Integer || value instanceof Long || value instanceof Short) {
      return BigDecimal.valueOf(((Number) value).longValue());
    }
    if (value instanceof Double || value instanceof Float) {
      // Jackson is configured to read floats as BigDecimal; this is a fallback only.
      return new BigDecimal(value.toString());
    }
    if (value instanceof Map<?, ?> map) {
      Map<String, Object> out = new LinkedHashMap<>();
      for (Map.Entry<?, ?> entry : map.entrySet()) {
        out.put(String.valueOf(entry.getKey()), toFeelValue(entry.getValue()));
      }
      return out;
    }
    if (value instanceof List<?> list) {
      List<Object> out = new ArrayList<>();
      for (Object item : list) {
        out.add(toFeelValue(item));
      }
      return out;
    }
    return value;
  }

  /** A FEEL value as JSON: decimals stay decimals; temporal values become ISO-8601 text. */
  static Object toJson(Object value) {
    if (value == null || value instanceof Boolean || value instanceof String) {
      return value;
    }
    if (value instanceof BigDecimal decimal) {
      // FEEL numbers carry no scale (KIE strips trailing zeros), so 486.00 arrives as 486
      // and 3780 as 3.78E+3. Re-reading the plain text gives a non-negative scale, so the
      // JSON is never in exponent form; presenting money at two places is the caller's job.
      return new BigDecimal(decimal.toPlainString());
    }
    if (value instanceof Number number) {
      return new BigDecimal(new BigDecimal(number.toString()).toPlainString());
    }
    if (value instanceof Map<?, ?> map) {
      Map<String, Object> out = new LinkedHashMap<>();
      for (Map.Entry<?, ?> entry : map.entrySet()) {
        out.put(String.valueOf(entry.getKey()), toJson(entry.getValue()));
      }
      return out;
    }
    if (value instanceof Collection<?> collection) {
      List<Object> out = new ArrayList<>();
      for (Object item : collection) {
        out.add(toJson(item));
      }
      return out;
    }
    if (value instanceof TemporalAccessor || value instanceof java.time.Duration
        || value instanceof ComparablePeriod || value instanceof java.time.Period) {
      return value.toString();
    }
    // Ranges, functions and anything else FEEL can produce: described, not executed.
    Map<String, Object> described = new LinkedHashMap<>();
    described.put("$feel", value.getClass().getSimpleName());
    described.put("text", String.valueOf(value));
    return described;
  }

  /** Records each decision, table and business knowledge model evaluated. */
  static final class Trace implements DMNRuntimeEventListener {
    final List<Map<String, Object>> events = new ArrayList<>();
    private final DMNModel model;

    Trace(DMNModel model) {
      this.model = model;
    }

    @Override
    public void afterEvaluateDecision(AfterEvaluateDecisionEvent event) {
      DecisionNode decision = event.getDecision();
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("kind", "decision");
      item.put("id", decision.getId());
      item.put("name", decision.getName());
      Map<String, Object> inputs = new LinkedHashMap<>();
      for (String name : requirementNames(decision)) {
        inputs.put(name, toJson(event.getResult().getContext().get(name)));
      }
      item.put("inputs", inputs);
      DMNDecisionResult result = event.getResult().getDecisionResultById(decision.getId());
      item.put("status", result == null ? "UNKNOWN" : result.getEvaluationStatus().name());
      item.put("result", result == null ? null : toJson(result.getResult()));
      events.add(item);
    }

    /** The names of the inputs and decisions a decision requires, from its requirements. */
    private List<String> requirementNames(DecisionNode decision) {
      List<String> names = new ArrayList<>();
      for (var requirement : decision.getDecision().getInformationRequirement()) {
        String href = null;
        boolean isInput = false;
        if (requirement.getRequiredInput() != null) {
          href = requirement.getRequiredInput().getHref();
          isInput = true;
        } else if (requirement.getRequiredDecision() != null) {
          href = requirement.getRequiredDecision().getHref();
        }
        if (href == null) {
          continue;
        }
        String id = href.substring(href.indexOf('#') + 1);
        DMNNode node = isInput ? model.getInputById(id) : model.getDecisionById(id);
        if (node != null) {
          names.add(node.getName());
        }
      }
      return names;
    }

    @Override
    public void afterEvaluateDecisionTable(AfterEvaluateDecisionTableEvent event) {
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("kind", "decision_table");
      item.put("node", event.getNodeName());
      item.put("table", event.getDecisionTableName());
      item.put("matchedRules", new ArrayList<>(event.getMatchesIds()));
      item.put("selectedRules", new ArrayList<>(event.getSelectedIds()));
      item.put("matchedRows", new ArrayList<>(event.getMatches()));
      item.put("selectedRows", new ArrayList<>(event.getSelected()));
      events.add(item);
    }

    @Override
    public void afterEvaluateBKM(AfterEvaluateBKMEvent event) {
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("kind", "bkm");
      item.put("id", event.getBusinessKnowledgeModel().getId());
      item.put("name", event.getBusinessKnowledgeModel().getName());
      events.add(item);
    }
  }
}
