// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

package com.amazon.idp.workflows.dmn;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

class HandlerTest {

  static String resource(String name) throws IOException {
    try (InputStream in = HandlerTest.class.getResourceAsStream("/" + name)) {
      return new String(in.readAllBytes(), StandardCharsets.UTF_8);
    }
  }

  /** Round-trips a request through the real handler, as JSON text both ways. */
  static JsonNode invoke(Map<String, Object> request) throws IOException {
    byte[] body = Handler.MAPPER.writeValueAsBytes(request);
    ByteArrayOutputStream out = new ByteArrayOutputStream();
    new Handler().handleRequest(new ByteArrayInputStream(body), out, null);
    return Handler.MAPPER.readTree(out.toByteArray());
  }

  static JsonNode decision(JsonNode response, String name) {
    for (JsonNode decision : response.path("decisions")) {
      if (decision.path("name").asText().equals(name)) {
        return decision;
      }
    }
    throw new AssertionError("no decision " + name + " in " + response);
  }

  /** The literal JSON text of a decision's result. */
  static String resultText(JsonNode response, String name) {
    return decision(response, name).path("result").toString();
  }

  /**
   * Asserts a number exactly, as a decimal: FEEL numbers carry no scale, so 486.00 and 486 are
   * the same number. (Jackson's tree normalises decimals, so the node's own text may be in
   * exponent form even when the wire text is plain; the wire is checked separately.)
   */
  static void assertDecimal(String expected, JsonNode value) {
    assertTrue(value.isNumber(), String.valueOf(value));
    assertEquals(0, new java.math.BigDecimal(expected).compareTo(value.decimalValue()), value.toString());
  }

  @ParameterizedTest(name = "billed {0}, deductible left {1}, rate {2}, limit left {3} -> {4}")
  @CsvSource({
    // Claim B on Complete: (640 - 100) x 90% = 486.00
    "640.00, 100.00, 90, 15000.00, 486.00",
    // Claim C on Complete, deductible already met: 4200 x 90% = 3780.00
    "4200.00, 0, 90, 14514.00, 3780.00",
    // Limit binds: 70% of (300 - 0) = 210, capped at 150
    "300.00, 0, 70, 150.00, 150.00",
    // Rounding half up at the cent: (100.05 - 0) x 70% = 70.035 -> 70.04
    "100.05, 0, 70, 5000, 70.04",
    // A binary float would give 0.30000000000000004 here: 0.1 + 0.2 billed, no deductible
    "0.3, 0, 100, 5000, 0.30",
  })
  void payableAmountIsExactToTheCent(
      String billed, String deductible, String rate, String limit, String expected)
      throws IOException {
    String body =
        "{\"action\":\"evaluate\",\"models\":[{\"name\":\"payable\",\"xml\":"
            + Handler.MAPPER.writeValueAsString(resource("payable.dmn"))
            + "}],\"decisions\":[\"Payable amount\"],\"context\":{"
            + "\"Billed amount\":" + billed + ",\"Deductible remaining\":" + deductible
            + ",\"Reimbursement rate\":" + rate + ",\"Limit remaining\":" + limit + "}}";
    ByteArrayOutputStream out = new ByteArrayOutputStream();
    new Handler()
        .handleRequest(new ByteArrayInputStream(body.getBytes(StandardCharsets.UTF_8)), out, null);
    String raw = out.toString(StandardCharsets.UTF_8);
    JsonNode response = Handler.MAPPER.readTree(raw);
    assertTrue(response.path("ok").asBoolean(), raw);
    assertFalse(raw.contains("E+"), raw);
    assertDecimal(expected, decision(response, "Payable amount").path("result"));
    assertEquals("SUCCEEDED", decision(response, "Payable amount").path("status").asText());
  }

  @Test
  void traceRecordsEachDecisionWithTheInputsItRead() throws IOException {
    JsonNode response =
        invoke(
            Map.of(
                "models", List.of(Map.of("name", "payable", "xml", resource("payable.dmn"))),
                "decisions", List.of("Payable amount"),
                "context",
                    Map.of(
                        "Billed amount", new java.math.BigDecimal("640.00"),
                        "Deductible remaining", new java.math.BigDecimal("100.00"),
                        "Reimbursement rate", 90,
                        "Limit remaining", new java.math.BigDecimal("15000.00"))));
    List<String> names = new ArrayList<>();
    JsonNode afterDeductible = null;
    for (JsonNode event : response.path("trace")) {
      if (event.path("kind").asText().equals("decision")) {
        names.add(event.path("name").asText());
        if (event.path("name").asText().equals("After deductible")) {
          afterDeductible = event;
        }
      }
    }
    assertEquals(
        List.of("Deductible applied", "After deductible", "Reimbursed", "Payable amount"), names);
    assertDecimal("640.00", afterDeductible.path("inputs").path("Billed amount"));
    assertDecimal("100.00", afterDeductible.path("inputs").path("Deductible applied"));
    assertDecimal("540.00", afterDeductible.path("result"));
  }

  @Test
  void tableTraceNamesTheMatchedRule() throws IOException {
    JsonNode response =
        invoke(
            Map.of(
                "models", List.of(Map.of("name", "payable", "xml", resource("payable.dmn"))),
                "decisions", List.of("Coverage"),
                "context", Map.of("Category", "dental_illness")));
    JsonNode table = null;
    for (JsonNode event : response.path("trace")) {
      if (event.path("kind").asText().equals("decision_table")) {
        table = event;
      }
    }
    assertEquals("[\"coverage-dental-illness\"]", table.path("matchedRules").toString());
    JsonNode result = decision(response, "Coverage").path("result");
    assertTrue(result.path("covered").asBoolean());
    assertDecimal("1000", result.path("sublimit"));
  }

  @Test
  void aMissingInputYieldsNullNotZero() throws IOException {
    JsonNode response =
        invoke(
            Map.of(
                "models", List.of(Map.of("name", "payable", "xml", resource("payable.dmn"))),
                "decisions", List.of("Payable amount"),
                "context",
                    Map.of(
                        "Deductible remaining", 0,
                        "Reimbursement rate", 90,
                        "Limit remaining", 1000)));
    assertTrue(decision(response, "Payable amount").path("result").isNull());
  }

  @Test
  void aDateInputIsConvertedFromIsoText() throws IOException {
    JsonNode response =
        invoke(
            Map.of(
                "models", List.of(Map.of("name", "payable", "xml", resource("payable.dmn"))),
                "decisions", List.of("Days since service"),
                "context", Map.of("Date of service", "2026-11-01")));
    assertDecimal("30", decision(response, "Days since service").path("result"));
  }

  @ParameterizedTest
  @CsvSource({
    "malicious/java-function.dmn, NON_FEEL_FUNCTION",
    "malicious/pmml-function.dmn, NON_FEEL_FUNCTION",
    "malicious/external-feel.dmn, EXTERNAL_FUNCTION",
    "malicious/external-comment.dmn, EXTERNAL_FUNCTION",
    "malicious/external-line-comment.dmn, EXTERNAL_FUNCTION",
    "malicious/external-by-reference.dmn, EXTERNAL_FUNCTION",
    "malicious/external-uppercase.dmn, EXTERNAL_FUNCTION",
    "malicious/external-in-table.dmn, EXTERNAL_FUNCTION",
    "malicious/external-xml-comment.dmn, EXTERNAL_FUNCTION",
    "malicious/non-feel-language.dmn, NON_FEEL_LANGUAGE",
    "malicious/unterminated-string.dmn, UNREADABLE_FEEL",
    "malicious/foreign-import.dmn, FOREIGN_IMPORT",
    "malicious/dtd.dmn, DTD_REFUSED",
  })
  void codeBearingModelsAreRefusedBeforeLoading(String fixture, String code) throws IOException {
    JsonNode response =
        invoke(
            Map.of(
                "models", List.of(Map.of("name", fixture, "xml", resource(fixture))),
                "context", Map.of()));
    assertFalse(response.path("ok").asBoolean(), response.toString());
    assertEquals("MODEL_REFUSED", response.path("error").path("code").asText());
    List<String> codes = new ArrayList<>();
    response.path("error").path("findings").forEach(f -> codes.add(f.path("code").asText()));
    assertTrue(codes.contains(code), codes.toString());
  }

  /** A one-decision model whose decision "x" answers {@code value}. */
  static String constantModel(String name, String namespace, int value) {
    return "<definitions xmlns=\"https://www.omg.org/spec/DMN/20230324/MODEL/\" id=\""
        + name
        + "\" name=\""
        + name
        + "\" namespace=\""
        + namespace
        + "\"><decision id=\"x\" name=\"x\"><variable id=\"xv\" name=\"x\" typeRef=\"number\"/>"
        + "<literalExpression id=\"xe\"><text>"
        + value
        + "</text></literalExpression></decision></definitions>";
  }

  /**
   * The Python decision step sends a model's definitions namespace and name, so the engine must
   * pick the model they identify together, whatever order the models arrive in.
   */
  @ParameterizedTest
  @CsvSource({
    // Same namespace, different names: the name decides.
    "urn:test:shared, urn:test:shared, second, urn:test:shared, 2",
    "urn:test:shared, urn:test:shared, first, urn:test:shared, 1",
    // Same name in different namespaces: the namespace decides.
    "urn:test:one, urn:test:two, same, urn:test:two, 2",
    "urn:test:one, urn:test:two, same, urn:test:one, 1",
  })
  void aModelIsPickedByItsNamespaceAndDefinitionsName(
      String firstNamespace,
      String secondNamespace,
      String modelName,
      String namespace,
      int expected)
      throws IOException {
    boolean sameName = modelName.equals("same");
    String first = constantModel(sameName ? "same" : "first", firstNamespace, 1);
    String second = constantModel(sameName ? "same" : "second", secondNamespace, 2);
    JsonNode response =
        invoke(
            Map.of(
                "action", "evaluate",
                "models",
                    List.of(
                        Map.of("name", "key-a", "xml", first),
                        Map.of("name", "key-b", "xml", second)),
                "namespace", namespace,
                "modelName", modelName,
                "context", Map.of()));
    assertTrue(response.path("ok").asBoolean(), response.toString());
    assertEquals(modelName, response.path("model").path("name").asText());
    assertEquals(namespace, response.path("model").path("namespace").asText());
    assertDecimal(String.valueOf(expected), decision(response, "x").path("result"));
  }

  @Test
  void anImportOfAnotherModelInTheSameRevisionIsAccepted() {
    String base =
        """
        <definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="a" name="a" namespace="urn:test:a">
          <decision id="x" name="x"><variable id="xv" name="x" typeRef="number"/><literalExpression id="xe"><text>1</text></literalExpression></decision>
        </definitions>""";
    String importer =
        """
        <definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="b" name="b" namespace="urn:test:b">
          <import namespace="urn:test:a" name="a" importType="https://www.omg.org/spec/DMN/20230324/MODEL/"/>
        </definitions>""";
    List<ModelGuard.Finding> findings =
        ModelGuard.check("b", importer, java.util.Set.of("urn:test:a", "urn:test:b"));
    assertTrue(findings.isEmpty(), findings.toString());
    assertTrue(
        ModelGuard.check("a", base, java.util.Set.of("urn:test:a")).isEmpty());
  }

  @Test
  void validateDescribesDecisionsAndInputs() throws IOException {
    JsonNode response =
        invoke(
            Map.of(
                "action", "validate",
                "models", List.of(Map.of("name", "payable", "xml", resource("payable.dmn")))));
    assertTrue(response.path("ok").asBoolean());
    String text = response.path("models").get(0).toString();
    assertTrue(text.contains("Payable amount") && text.contains("Billed amount"), text);
  }

  @Test
  void aModelThatDoesNotCompileIsAnAnswerNotAnException() throws IOException {
    String broken =
        """
        <definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="c" name="c" namespace="urn:test:c">
          <decision id="d" name="d"><variable id="dv" name="d"/><informationRequirement id="r"><requiredInput href="#nope"/></informationRequirement><literalExpression id="e"><text>nope +</text></literalExpression></decision>
        </definitions>""";
    JsonNode response =
        invoke(Map.of("models", List.of(Map.of("name", "c", "xml", broken)), "context", Map.of()));
    assertFalse(response.path("ok").asBoolean());
    assertEquals("COMPILE_FAILED", response.path("error").path("code").asText());
  }
}
