// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

package com.amazon.idp.workflows.dmn;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;

/** Compiles and evaluates one small model, so a snapshot holds a warmed engine. */
final class Priming {

  static final String MODEL =
      """
      <?xml version="1.0" encoding="UTF-8"?>
      <definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/"
                   id="priming" name="priming" namespace="urn:idp:workflows:priming">
        <inputData id="x" name="x"><variable id="x_v" name="x" typeRef="number"/></inputData>
        <decision id="d" name="d">
          <variable id="d_v" name="d" typeRef="number"/>
          <informationRequirement id="d_x"><requiredInput href="#x"/></informationRequirement>
          <literalExpression id="d_e"><text>round half up(x * 0.9, 2)</text></literalExpression>
        </decision>
        <decision id="t" name="t">
          <variable id="t_v" name="t" typeRef="string"/>
          <informationRequirement id="t_x"><requiredInput href="#x"/></informationRequirement>
          <decisionTable id="t_dt" hitPolicy="FIRST">
            <input id="t_in" label="x"><inputExpression id="t_ie" typeRef="number"><text>x</text></inputExpression></input>
            <output id="t_out" name="t" typeRef="string"/>
            <rule id="t_r1"><inputEntry id="t_r1_i"><text>&gt; 1</text></inputEntry><outputEntry id="t_r1_o"><text>"big"</text></outputEntry></rule>
            <rule id="t_r2"><inputEntry id="t_r2_i"><text>-</text></inputEntry><outputEntry id="t_r2_o"><text>"small"</text></outputEntry></rule>
          </decisionTable>
        </decision>
      </definitions>
      """
          .strip();

  private Priming() {}

  static void prime() {
    try {
      var runtime =
          DmnEvaluator.compile(List.of(new DmnEvaluator.ModelSource("priming", MODEL)));
      for (int i = 0; i < 20; i++) {
        DmnEvaluator.evaluate(runtime, "", "", List.of(), Map.of("x", new BigDecimal(i)));
      }
    } catch (DmnEvaluator.RefusedException e) {
      throw new IllegalStateException(e);
    }
  }
}
