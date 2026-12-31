// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

package com.amazon.idp.workflows.dmn;

import com.amazonaws.services.lambda.runtime.Context;
import com.amazonaws.services.lambda.runtime.RequestStreamHandler;
import com.fasterxml.jackson.core.JsonGenerator;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.kie.dmn.api.core.DMNRuntime;

/**
 * Lambda entry point.
 *
 * <p>Request:
 *
 * <pre>
 * {"action": "evaluate" | "validate",
 *  "models": [{"name": "claim-assessment", "xml": "&lt;definitions …&gt;"}],
 *  "namespace": "…", "modelName": "…",      // optional: which model; default the first
 *  "decisions": ["Payable amount"],          // optional: default every decision
 *  "context": {"Billed amount": 640.00, …}}  // evaluate only
 * </pre>
 *
 * <p>Response: {@code {"ok": true, "decisions": […], "trace": […], "messages": […]}} or {@code
 * {"ok": false, "error": {"code", "message", "findings"}}}. A refusal or a compile error is an
 * answer, not an exception, so the caller can record it.
 *
 * <p>Compiled runtimes are cached per set of models (by content hash) for the life of the
 * execution environment. The handler reads no files and calls no service.
 */
public final class Handler implements RequestStreamHandler {

  static final ObjectMapper MAPPER =
      new ObjectMapper()
          .enable(DeserializationFeature.USE_BIG_DECIMAL_FOR_FLOATS)
          .enable(DeserializationFeature.USE_BIG_INTEGER_FOR_INTS)
          .enable(JsonGenerator.Feature.WRITE_BIGDECIMAL_AS_PLAIN)
          .disable(SerializationFeature.FAIL_ON_EMPTY_BEANS);

  private static final int MAX_MODELS = 20;
  private static final int MAX_CACHED_RUNTIMES = 32;

  private static final Map<String, DMNRuntime> RUNTIMES =
      new LinkedHashMap<>(16, 0.75f, true) {
        @Override
        protected boolean removeEldestEntry(Map.Entry<String, DMNRuntime> eldest) {
          return size() > MAX_CACHED_RUNTIMES;
        }
      };

  static {
    // Loads and JIT-warms KIE's compiler and FEEL runtime. Where SnapStart is on (the
    // commercial partition; see UseDmnSnapStart in nested/workflows/template.yaml)
    // this runs during the snapshot, so the first real invocation does not pay for
    // it. In GovCloud there is no snapshot, so it runs on every cold start.
    try {
      Priming.prime();
    } catch (RuntimeException e) {
      // Priming is an optimisation; a failure here must not stop the function.
    }
  }

  @Override
  public void handleRequest(InputStream input, OutputStream output, Context context)
      throws IOException {
    Map<String, Object> response;
    try {
      response = handle(MAPPER.readTree(input));
    } catch (IOException e) {
      response = error("BAD_REQUEST", "the request is not JSON: " + e.getMessage(), List.of());
    }
    MAPPER.writeValue(output, response);
  }

  static Map<String, Object> handle(JsonNode request) {
    String action = request.path("action").asText("evaluate");
    List<DmnEvaluator.ModelSource> models = new ArrayList<>();
    JsonNode modelsNode = request.path("models");
    if (!modelsNode.isArray() || modelsNode.isEmpty()) {
      return error("BAD_REQUEST", "models must be a non-empty list", List.of());
    }
    if (modelsNode.size() > MAX_MODELS) {
      return error("BAD_REQUEST", "at most " + MAX_MODELS + " models", List.of());
    }
    for (JsonNode model : modelsNode) {
      models.add(
          new DmnEvaluator.ModelSource(
              model.path("name").asText("model"), model.path("xml").asText("")));
    }
    DMNRuntime runtime;
    try {
      runtime = runtimeFor(models);
    } catch (DmnEvaluator.RefusedException e) {
      return error(e.code(), e.getMessage(), findings(e.findings()));
    }
    if ("validate".equals(action)) {
      Map<String, Object> response = new LinkedHashMap<>();
      response.put("ok", true);
      List<Map<String, Object>> described = new ArrayList<>();
      runtime
          .getModels()
          .forEach(
              model -> {
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("namespace", model.getNamespace());
                item.put("name", model.getName());
                List<String> decisions = new ArrayList<>();
                model.getDecisions().forEach(decision -> decisions.add(decision.getName()));
                item.put("decisions", decisions);
                List<String> inputs = new ArrayList<>();
                model.getInputs().forEach(inputNode -> inputs.add(inputNode.getName()));
                item.put("inputs", inputs);
                described.add(item);
              });
      response.put("models", described);
      return response;
    }
    if (!"evaluate".equals(action)) {
      return error("BAD_REQUEST", "unknown action " + action, List.of());
    }
    List<String> decisions = new ArrayList<>();
    request.path("decisions").forEach(node -> decisions.add(node.asText()));
    @SuppressWarnings("unchecked")
    Map<String, Object> context =
        request.has("context")
            ? MAPPER.convertValue(request.get("context"), Map.class)
            : Map.of();
    try {
      return DmnEvaluator.evaluate(
          runtime,
          request.path("namespace").asText(""),
          request.path("modelName").asText(""),
          decisions,
          context);
    } catch (IllegalArgumentException e) {
      return error("BAD_REQUEST", e.getMessage(), List.of());
    }
  }

  private static synchronized DMNRuntime runtimeFor(List<DmnEvaluator.ModelSource> models)
      throws DmnEvaluator.RefusedException {
    String key = keyOf(models);
    DMNRuntime cached = RUNTIMES.get(key);
    if (cached != null) {
      return cached;
    }
    DMNRuntime runtime = DmnEvaluator.compile(models);
    RUNTIMES.put(key, runtime);
    return runtime;
  }

  static String keyOf(List<DmnEvaluator.ModelSource> models) {
    try {
      MessageDigest digest = MessageDigest.getInstance("SHA-256");
      for (DmnEvaluator.ModelSource model : models) {
        digest.update(model.name().getBytes(StandardCharsets.UTF_8));
        digest.update((byte) 0);
        digest.update(model.xml().getBytes(StandardCharsets.UTF_8));
        digest.update((byte) 0);
      }
      return HexFormat.of().formatHex(digest.digest());
    } catch (Exception e) {
      throw new IllegalStateException(e);
    }
  }

  private static List<Map<String, Object>> findings(List<ModelGuard.Finding> findings) {
    List<Map<String, Object>> out = new ArrayList<>();
    for (ModelGuard.Finding finding : findings) {
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("model", finding.model());
      item.put("code", finding.code());
      item.put("detail", finding.detail());
      out.add(item);
    }
    return out;
  }

  static Map<String, Object> error(String code, String message, List<Map<String, Object>> findings) {
    Map<String, Object> error = new LinkedHashMap<>();
    error.put("code", code);
    error.put("message", message);
    if (!findings.isEmpty()) {
      error.put("findings", findings);
    }
    Map<String, Object> response = new LinkedHashMap<>();
    response.put("ok", false);
    response.put("error", error);
    return response;
  }
}
