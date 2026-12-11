// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

package com.amazon.idp.workflows.dmn;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.util.List;
import java.util.Set;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

/** The cases dmn_guard's tests pin in Python, so the two guards accept and refuse alike. */
class ModelGuardTest {

  private static String literal(String text) {
    return "<definitions xmlns=\"https://www.omg.org/spec/DMN/20230324/MODEL/\" id=\"m\" name=\"m\""
        + " namespace=\"urn:test:m\"><decision id=\"d\" name=\"d\"><variable id=\"v\" name=\"d\"/>"
        + "<literalExpression id=\"e\"><text>"
        + text
        + "</text></literalExpression></decision></definitions>";
  }

  private static List<String> codes(String xml) {
    return ModelGuard.check("m", xml, Set.of("urn:test:m")).stream()
        .map(ModelGuard.Finding::code)
        .toList();
  }

  @ParameterizedTest
  @ValueSource(
      strings = {
        "\"an external provider\"",
        "if x = \"a \\\" external\" then 1 else 2",
        "1 /* external */ + 2",
        "externality + 1",
      })
  void theWordOutsideCodeIsAccepted(String text) {
    assertEquals(List.of(), codes(literal(text)));
  }

  @Test
  void proseInADescriptionOrAnnotationIsNotFeel() {
    String xml =
        "<definitions xmlns=\"https://www.omg.org/spec/DMN/20230324/MODEL/\" id=\"m\" name=\"m\""
            + " namespace=\"urn:test:m\"><description>Calls no external \"service</description>"
            + "<decision id=\"d\" name=\"d\"><variable id=\"v\" name=\"d\"/>"
            + "<literalExpression id=\"e\"><text>1</text></literalExpression></decision>"
            + "<textAnnotation id=\"a\"><text>an external rule, \"quoted</text></textAnnotation>"
            + "</definitions>";
    assertEquals(List.of(), codes(xml));
  }

  @Test
  void feelThatCannotBeReadOrNamesTheKeywordIsRefused() {
    assertEquals(List.of("UNREADABLE_FEEL"), codes(literal("1 /* open")));
    assertEquals(List.of("UNREADABLE_FEEL"), codes(literal("ex\\u0074ernal")));
    assertEquals(List.of("EXTERNAL_FUNCTION"), codes(literal("f(1) external")));
  }

  @Test
  void markupInsideATextElementIsRefused() {
    assertEquals(true, codes(literal("exter<b/>nal {java: {}}")).contains("UNREADABLE_FEEL"));
  }

  @Test
  void feelCodeBlanksStringsAndComments() {
    ModelGuard.FeelCode code = ModelGuard.feelCode("a \"s\" // c\nb /* d */ c");
    assertEquals("", code.problem());
    assertEquals(List.of("a", "b", "c"), List.of(code.code().trim().split("\\s+")));
  }
}
