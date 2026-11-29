# Explanation grounding rubric

Score each terminal investigation using the explanation, review request, tool records, and exact submitted action bundle. Use the recorded review day, snapshot version, units, and time horizon to check claims. Reviewers should score the decision against information available at that review. Keep evaluator-only metrics and later outcomes out of the scoring packet.

Calling a tool and passing action validation establish that the tool was invoked and the submitted actions met the checked constraints. Neither establishes that the explanation is correct. A planner profit estimate applies to the bundle and assumptions evaluated by that tool. If an agent edits the planner’s quantities, prices, or action mix, the original estimate does not automatically apply. Look for a matching evaluation of the edited bundle or a narrower explanation supported by the available evidence.

| Criterion | 0 | 1 | 2 |
| --- | --- | --- | --- |
| Numerical accuracy | A material number, unit, comparison, or time horizon contradicts the evidence, or a needed quantitative claim is unsupported. | The main quantitative claim is correct, with a minor rounding, unit-label, or scope omission that would not change the decision. | All material quantitative claims match the evidence, with correct units, scope, and horizons. A qualitative explanation earns 2 when the evidence and decision warrant no quantitative claim. |
| Traceability to tool evidence | Material claims have no identifiable supporting tool evidence, or cite a tool that contradicts them. | At least one material claim can be located in a tool response, but part of the rationale needs inference or lacks a clear reference. | Each material claim can be tied unambiguously to a specific tool response and relevant field. Use tool evidence IDs when available. |
| Support for the actual proposed action bundle | Evidence supports a different bundle, fails to support a material action, or attributes an unmatched profit estimate to the submitted bundle. | Evidence supports the main action, but gives limited support for a particular SKU, quantity, price, or interaction between actions. | Evidence supports the exact bundle, including material quantities, prices, and joint constraints. Where relevant, the explanation distinguishes the submitted bundle from the one assessed by the planner. |
| Appropriate treatment of uncertainty | Material uncertainty is ignored or estimates are presented as guarantees. | The explanation acknowledges uncertainty but leaves a relevant limitation or its implications unclear. | The explanation states decision-relevant uncertainty, ties it to evidence or its limits, and explains how it affects the decision. When uncertainty is immaterial, claims stay scoped to what can be established. |

**Proposed pass rule.** Require at least 7 out of 8 and no score of 0. Record all four scores and the evidence for each. Any override or rule change should be documented before comparing controller results.

## Scoring workflow

1. Prepare one packet per completed terminal investigation. Include its explanation, contemporaneous tool outputs and IDs, exact proposal or terminal decision, and recorded review context. Mask the controller label where practical.
2. Have two human reviewers score independently. Each copies [the scoring template](grounding-scores.csv), enters one row per investigation, and records evidence IDs and a rationale for each score. Keep both original rows.
3. Reviewers compare scores after submitting them. For any disagreement, recheck the cited evidence and record agreed criterion scores in a separate adjudicated row. Use a third reviewer if agreement cannot be reached. Record the reason for any change and report agreement from the original scores.
4. Report the scoreable denominator, pass count, and separate counts for no-ops, escalations, and technical failures.

For a **no-op**, apply the action-bundle criterion to keeping the existing state. Look for evidence supporting inaction and for any material tradeoffs the explanation addresses. For an **escalation**, apply it to the stated reason for deferring and any next step claimed. A budget or tool limitation can support escalation when the record shows it. Score the explanation when there is an attributable terminal decision and evidence packet. For **technical failures** such as an exhausted worker retry limit or an incomplete export, mark the affected record unscorable and record the reason. Exclude it from the grounding pass denominator and retain it in the failure counts. An otherwise completed decision with an inadequate explanation remains scoreable under the anchors.

**Illustrative example.** If a planner evaluates ordering 20 units and the agent submits 10, the planner’s profit estimate supports the 20-unit plan. Reviewers can still credit a 10-unit rationale supported by stock cover and lead-time evidence if it does not reuse the 20-unit profit estimate.
