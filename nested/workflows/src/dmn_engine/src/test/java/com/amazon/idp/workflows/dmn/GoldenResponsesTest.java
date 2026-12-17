// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

package com.amazon.idp.workflows.dmn;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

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
 * drifts from the committed one. Each {@code routing/*.json} holds a list of such cases for
 * one review routing table, whose model is the {@code routing/*.dmn} the Python client wrote
 * for it; the Python routing tests check that the builtin engine routes each case alike.
 * Regenerate with {@code -Dgolden.write=true} after a deliberate change, and review the diff.
 */
class GoldenResponsesTest {

  static final Path RESOURCES = Path.of("src/test/resources");
  static final Path DIR = RESOURCES.resolve("golden");
  static final Path ROUTING = RESOURCES.resolve("routing");

  static Stream<Path> cases() throws IOException {
    return jsonFiles(DIR);
  }

  static Stream<Path> routingTables() throws IOException {
    return jsonFiles(ROUTING);
  }

  private static Stream<Path> jsonFiles(Path dir) throws IOException {
    try (Stream<Path> files = Files.list(dir)) {
      return files.filter(p -> p.toString().endsWith(".json")).sorted().toList().stream();
    }
  }

  @ParameterizedTest
  @MethodSource("cases")
  void responseMatchesTheCommittedOne(Path file) throws IOException {
    ObjectNode golden = (ObjectNode) Handler.MAPPER.readTree(Files.readString(file));
    String actual = answer(golden.get("request"));
    if (Boolean.getBoolean("golden.write")) {
      golden.set("response", Handler.MAPPER.readTree(actual));
      write(file, golden);
      return;
    }
    assertEquals(golden.get("response").toString(), Handler.MAPPER.readTree(actual).toString(), file.toString());
  }

  @ParameterizedTest
  @MethodSource("routingTables")
  void routingResponsesMatchTheCommittedOnes(Path file) throws IOException {
    ObjectNode golden = (ObjectNode) Handler.MAPPER.readTree(Files.readString(file));
    JsonNode cases = golden.path("cases");
    assertTrue(cases.isArray() && !cases.isEmpty(), file + " holds no cases");
    boolean write = Boolean.getBoolean("golden.write");
    for (JsonNode item : cases) {
      String name = file + " " + item.path("name").asText();
      String actual = answer(item.get("request"));
      if (write) {
        ((ObjectNode) item).set("response", Handler.MAPPER.readTree(actual));
        continue;
      }
      assertFalse(item.path("response").isNull(), name + " has no recorded response");
      assertEquals(item.get("response").toString(), Handler.MAPPER.readTree(actual).toString(), name);
    }
    if (write) {
      write(file, golden);
    }
  }

  /** The engine's answer to a recorded request, whose models are named by fixture file. */
  private static String answer(JsonNode recorded) throws IOException {
    JsonNode request = recorded.deepCopy();
    if (request.has("modelFiles")) {
      // Models are referenced by fixture file, so the DMN text lives in one place.
      var models = Handler.MAPPER.createArrayNode();
      for (JsonNode name : request.get("modelFiles")) {
        models.addObject()
            .put("name", name.asText())
            .put("xml", Files.readString(RESOURCES.resolve(name.asText())));
      }
      ((ObjectNode) request).set("models", models);
      ((ObjectNode) request).remove("modelFiles");
    }
    ByteArrayOutputStream out = new ByteArrayOutputStream();
    new Handler()
        .handleRequest(
            new ByteArrayInputStream(Handler.MAPPER.writeValueAsBytes(request)), out, null);
    return out.toString(StandardCharsets.UTF_8);
  }

  private static void write(Path file, JsonNode golden) throws IOException {
    Files.writeString(
        file, Handler.MAPPER.writerWithDefaultPrettyPrinter().writeValueAsString(golden) + "\n");
  }
}
