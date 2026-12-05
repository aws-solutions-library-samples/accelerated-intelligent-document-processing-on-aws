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

  /** A FEEL function body declared {@code external}: the route to Java from inside FEEL. */
  private static final Pattern FEEL_EXTERNAL = Pattern.compile("\\bexternal\\s*\\{");

  private static final Set<String> FEEL_KINDS = Set.of("", "FEEL", "F");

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
    } else if ("text".equals(local)) {
      String text = element.getTextContent();
      if (text != null && FEEL_EXTERNAL.matcher(text).find()) {
        findings.add(
            new Finding(
                name,
                "EXTERNAL_FUNCTION",
                "a FEEL expression declares an external function, which can call Java"));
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
