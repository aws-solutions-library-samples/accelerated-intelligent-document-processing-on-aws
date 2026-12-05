// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

package com.amazon.idp.workflows.dmn;

import java.io.StringReader;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;
import javax.xml.XMLConstants;
import javax.xml.parsers.DocumentBuilder;
import javax.xml.parsers.DocumentBuilderFactory;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import org.w3c.dom.NodeList;
import org.xml.sax.InputSource;

/**
 * Refuses a DMN model that could reach code, before KIE ever loads it.
 *
 * <p>A DMN model is data, but the standard lets it name code: a function definition of kind
 * Java or PMML, a FEEL {@code external} function, or an import of something other than another
 * DMN model of the same revision. Any of those, a DTD, or a model too large to be one is a
 * finding. The same rules are applied in Python before a model is stored
 * ({@code idp_common.workflows.dmn_guard}); this copy is the engine's own, so a model that
 * reaches the engine some other way is still refused.
 */
public final class ModelGuard {

  /** The DMN namespaces this engine reads (1.3, 1.4, 1.5). */
  static final Set<String> DMN_NAMESPACES =
      Set.of(
          "https://www.omg.org/spec/DMN/20191111/MODEL/",
          "https://www.omg.org/spec/DMN/20211108/MODEL/",
          "https://www.omg.org/spec/DMN/20230324/MODEL/");

  /** Largest model accepted, in characters. Matches the Python reader's 512 KB bound. */
  static final int MAX_MODEL_CHARS = 512 * 1024;

  /**
   * The FEEL keyword that makes a function external (Java or PMML), whatever form its body
   * takes: an inline context or a name that refers to one. Matched only outside string literals
   * and comments ({@link #feelCode}), in any letter case.
   */
  private static final Pattern FEEL_EXTERNAL =
      Pattern.compile("\\bexternal\\b", Pattern.CASE_INSENSITIVE);

  /** {@code expressionLanguage} values that mean FEEL: empty (the default) or an OMG FEEL URI. */
  private static final Pattern FEEL_LANGUAGE =
      Pattern.compile("^(|https?://www\\.omg\\.org/spec/(DMN/\\d{8}/FEEL/?|FEEL/\\d{8}/?))$");

  /** Elements whose text is never evaluated, so prose there is not FEEL. */
  private static final Set<String> NOT_EVALUATED =
      Set.of("description", "textAnnotation", "annotationEntry");

  private static final Set<String> FEEL_KINDS = Set.of("", "FEEL", "F");

  /** A FEEL text with its string literals and comments blanked, or the reason it is unreadable. */
  record FeelCode(String code, String problem) {}

  /**
   * {@code text} with its string literals and comments blanked. The problem is set when the
   * text cannot be read that way: an unterminated string or comment, or a backslash outside a
   * string (FEEL has no escape outside one). Keywords are looked for only in what is left, so a
   * comment or a string can neither hide one nor fake one. Mirrors {@code dmn_guard.feel_code}.
   */
  static FeelCode feelCode(String text) {
    StringBuilder out = new StringBuilder();
    int i = 0;
    int n = text.length();
    while (i < n) {
      char c = text.charAt(i);
      if (c == '"') {
        int j = i + 1;
        while (j < n && text.charAt(j) != '"') {
          j += text.charAt(j) == '\\' ? 2 : 1;
        }
        if (j >= n) {
          return new FeelCode("", "a string literal is not terminated");
        }
        out.append(' ');
        i = j + 1;
      } else if (text.startsWith("//", i)) {
        int j = text.indexOf('\n', i);
        out.append(' ');
        i = j < 0 ? n : j;
      } else if (text.startsWith("/*", i)) {
        int j = text.indexOf("*/", i + 2);
        if (j < 0) {
          return new FeelCode("", "a comment is not terminated");
        }
        out.append(' ');
        i = j + 2;
      } else if (c == '\\') {
        return new FeelCode("", "a backslash outside a string literal");
      } else {
        out.append(c);
        i++;
      }
    }
    return new FeelCode(out.toString(), "");
  }

  private static void checkFeel(String name, String text, List<Finding> findings) {
    FeelCode code = feelCode(text);
    if (!code.problem().isEmpty()) {
      findings.add(
          new Finding(name, "UNREADABLE_FEEL", "a FEEL text cannot be checked: " + code.problem()));
    } else if (FEEL_EXTERNAL.matcher(code.code()).find()) {
      findings.add(
          new Finding(
              name,
              "EXTERNAL_FUNCTION",
              "a FEEL expression declares an external function, which can call Java"));
    }
  }

  private ModelGuard() {}

  /** One reason a model is refused. */
  public record Finding(String model, String code, String detail) {}

  /** The namespace of a model, or an empty string when it cannot be parsed. */
  static String namespaceOf(String xml) {
    try {
      return parse(xml).getDocumentElement().getAttribute("namespace");
    } catch (Exception e) {
      return "";
    }
  }

  /**
   * Every finding for one model.
   *
   * @param name the model's name, used only in findings
   * @param xml the model's XML
   * @param revisionNamespaces the namespaces of every model in the same revision; an import is
   *     accepted only when it names one of them
   */
  public static List<Finding> check(String name, String xml, Set<String> revisionNamespaces) {
    List<Finding> findings = new ArrayList<>();
    if (xml == null || xml.isEmpty()) {
      findings.add(new Finding(name, "EMPTY_MODEL", "the model has no content"));
      return findings;
    }
    if (xml.length() > MAX_MODEL_CHARS) {
      findings.add(
          new Finding(name, "MODEL_TOO_LARGE", "the model is over " + MAX_MODEL_CHARS + " characters"));
      return findings;
    }
    Document document;
    try {
      document = parse(xml);
    } catch (Exception e) {
      // A DOCTYPE lands here: the parser refuses it outright.
      String code = xml.contains("<!DOCTYPE") ? "DTD_REFUSED" : "NOT_XML";
      findings.add(new Finding(name, code, e.getMessage()));
      return findings;
    }
    Element root = document.getDocumentElement();
    if (!"definitions".equals(root.getLocalName()) || !DMN_NAMESPACES.contains(root.getNamespaceURI())) {
      findings.add(
          new Finding(
              name,
              "NOT_DMN",
              "root element is {" + root.getNamespaceURI() + "}" + root.getLocalName()));
      return findings;
    }
    walk(name, root, revisionNamespaces, findings);
    return findings;
  }

  private static void walk(
      String name, Element element, Set<String> revisionNamespaces, List<Finding> findings) {
    String local = element.getLocalName();
    if (NOT_EVALUATED.contains(local)) {
      return;
    }
    if (element.hasAttribute("expressionLanguage")) {
      String language = element.getAttribute("expressionLanguage");
      if (!FEEL_LANGUAGE.matcher(language).matches()) {
        findings.add(
            new Finding(
                name,
                "NON_FEEL_LANGUAGE",
                local
                    + " has expressionLanguage=\""
                    + language.substring(0, Math.min(200, language.length()))
                    + "\"; only FEEL is evaluated"));
      }
    }
    // Every evaluated text is FEEL: literal expressions, decision table entries, contexts,
    // allowed values. The element's own text nodes are read joined, as KIE reads a text
    // element's content, so an XML comment or processing instruction cannot split a keyword.
    StringBuilder own = new StringBuilder();
    boolean hasElementChild = false;
    NodeList parts = element.getChildNodes();
    for (int i = 0; i < parts.getLength(); i++) {
      Node part = parts.item(i);
      if (part.getNodeType() == Node.TEXT_NODE || part.getNodeType() == Node.CDATA_SECTION_NODE) {
        own.append(part.getNodeValue());
      } else if (part.getNodeType() == Node.ELEMENT_NODE) {
        hasElementChild = true;
      }
    }
    if (!own.toString().isBlank()) {
      checkFeel(name, own.toString(), findings);
    }
    if ("text".equals(local) && hasElementChild) {
      // KIE reads a text element's whole content; markup inside it would split one FEEL
      // expression into parts no single scan sees whole.
      findings.add(new Finding(name, "UNREADABLE_FEEL", "a FEEL text element holds markup"));
    }
    if ("functionDefinition".equals(local) || "encapsulatedLogic".equals(local)) {
      String kind = element.getAttribute("kind");
      if (!FEEL_KINDS.contains(kind)) {
        findings.add(
            new Finding(
                name,
                "NON_FEEL_FUNCTION",
                local + " '" + idOf(element) + "' has kind=\"" + kind + "\"; only FEEL is evaluated"));
      }
    } else if ("import".equals(local)) {
      String importType = element.getAttribute("importType");
      String namespace = element.getAttribute("namespace");
      if (!DMN_NAMESPACES.contains(importType)) {
        findings.add(
            new Finding(
                name,
                "FOREIGN_IMPORT",
                "import of type \"" + importType + "\" (only DMN models of the same revision)"));
      } else if (!revisionNamespaces.contains(namespace)) {
        findings.add(
            new Finding(
                name,
                "FOREIGN_IMPORT",
                "import of namespace \"" + namespace + "\", which no model in this revision declares"));
      }
    }
    NodeList children = element.getChildNodes();
    for (int i = 0; i < children.getLength(); i++) {
      Node child = children.item(i);
      if (child instanceof Element childElement) {
        walk(name, childElement, revisionNamespaces, findings);
      }
    }
  }

  private static String idOf(Element element) {
    Node parent = element.getParentNode();
    while (parent instanceof Element parentElement) {
      String id = parentElement.getAttribute("id");
      if (!id.isEmpty()) {
        return id;
      }
      parent = parentElement.getParentNode();
    }
    return element.getAttribute("id");
  }

  static Document parse(String xml) throws Exception {
    DocumentBuilderFactory factory = DocumentBuilderFactory.newInstance();
    factory.setNamespaceAware(true);
    factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
    factory.setFeature("http://xml.org/sax/features/external-general-entities", false);
    factory.setFeature("http://xml.org/sax/features/external-parameter-entities", false);
    factory.setFeature(XMLConstants.FEATURE_SECURE_PROCESSING, true);
    factory.setAttribute(XMLConstants.ACCESS_EXTERNAL_DTD, "");
    factory.setAttribute(XMLConstants.ACCESS_EXTERNAL_SCHEMA, "");
    factory.setXIncludeAware(false);
    factory.setExpandEntityReferences(false);
    DocumentBuilder builder = factory.newDocumentBuilder();
    builder.setErrorHandler(null);
    return builder.parse(new InputSource(new StringReader(xml)));
  }
}
