// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

package com.amazon.idp.workflows.dmn;

import static org.junit.jupiter.api.Assertions.assertEquals;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.stream.Stream;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;

/**
 * The engine's answers that the Python side is tested against.
 *
 * <p>Each {@code golden/*.json} holds a request and the response this engine gives it. The
 * Python tests of decision-step semantics read these files as the engine's answers, so they
 * test against what the engine really returns; this test fails when the engine's answer
 * drifts from the committed one. Regenerate with {@code -Dgolden.write=true} after a
 * deliberate change, and review the diff.
 */
class GoldenResponsesTest {

  static final Path DIR = Path.of("src/test/resources/golden");

  static Stream<Path> cases() throws IOException {
    try (Stream<Path> files = Files.list(DIR)) {
      return files.filter(p -> p.toString().endsWith(".json")).sorted().toList().stream();
    }
  }

  @ParameterizedTest
  @MethodSource("cases")
  void responseMatchesTheCommittedOne(Path file) throws IOException {
    ObjectNode golden = (ObjectNode) Handler.MAPPER.readTree(Files.readString(file));
    JsonNode request = golden.get("request").deepCopy();
    if (request.has("modelFiles")) {
      // Models are referenced by fixture file, so the DMN text lives in one place.
      var models = Handler.MAPPER.createArrayNode();
      for (JsonNode name : request.get("modelFiles")) {
        models.addObject()
            .put("name", name.asText())
            .put("xml", Files.readString(Path.of("src/test/resources", name.asText())));
      }
      ((ObjectNode) request).set("models", models);
      ((ObjectNode) request).remove("modelFiles");
    }
    ByteArrayOutputStream out = new ByteArrayOutputStream();
    new Handler()
        .handleRequest(
            new ByteArrayInputStream(Handler.MAPPER.writeValueAsBytes(request)), out, null);
    String actual = out.toString(StandardCharsets.UTF_8);
    if (Boolean.getBoolean("golden.write")) {
      golden.set("response", Handler.MAPPER.readTree(actual));
      Files.writeString(
          file, Handler.MAPPER.writerWithDefaultPrettyPrinter().writeValueAsString(golden) + "\n");
      return;
    }
    assertEquals(golden.get("response").toString(), Handler.MAPPER.readTree(actual).toString(), file.toString());
  }
}
