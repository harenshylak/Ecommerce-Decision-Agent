"""Grounding sample: masked packets without evaluator data, and per-arm score totals."""

import csv
import json

from ecommerce_agent.grounding import build_sample, score_summary


def evidence(arm, n):
    run = f"review-day{n}"
    return {
        "episode_id": f"ep-{arm}",
        "controller": arm,
        "evaluator_only": {"metrics": {"profit": 123}},
        "controller_evidence": {
            "investigations": [
                {
                    "run_id": run,
                    "review_day": n,
                    "state": "PROPOSED",
                    "explanation": "Reorder: cover is below lead time.",
                    "evidence_ids": ["tool:1"],
                    "request": {"alerts": []},
                },
                {
                    "run_id": "review-failed",
                    "review_day": 10,
                    "state": "FAILED",
                    "explanation": None,
                    "evidence_ids": [],
                    "request": {},
                },
            ],
            "briefings": [{"run_id": run, "sequence": 1, "conversation": "inventory:call_9"}],
            "tools": [
                {
                    "run_id": run,
                    "sequence": 2,
                    "conversation": "inventory:call_9",
                    "evidence_id": "tool:1",
                    "tool": "forecast_demand",
                    "arguments": {"skus": ["A"]},
                    "model_view": {"forecasts": []},
                    "output": {"tool_call_id": "tool:1"},
                }
            ],
        },
        "application_records": {
            "proposals": [
                {
                    "run_id": run,
                    "proposal_id": f"p-{arm}",
                    "payload": {"actions": [{"action_type": "create_purchase_order"}]},
                }
            ]
        },
    }


def batch(tmp_path):
    rows = []
    for arm in ("fixed", "single_agent", "multi_agent"):
        folder = tmp_path / "runs" / arm
        folder.mkdir(parents=True)
        (folder / "evidence.json").write_text(json.dumps(evidence(arm, 1)))
        rows.append({"controller": arm, "evidence": f"runs/{arm}/evidence.json"})
    (tmp_path / "results.json").write_text(json.dumps({"runs": rows}))
    return tmp_path


def test_packets_are_masked_and_leave_out_evaluator_data(tmp_path):
    result = build_sample(batch(tmp_path), per_arm=5)
    assert result["per_arm"] == {"single_agent": 1, "multi_agent": 1}
    assert result["unscorable"] == 2  # The FAILED reviews, kept out of the denominator.
    folder = tmp_path / "grounding"
    for path in (folder / "packets").glob("G*.json"):
        text = path.read_text()
        packet = json.loads(text)
        assert "evaluator_only" not in text and "single_agent" not in text
        assert "multi_agent" not in text and "inventory:" not in text
        assert packet["tool_records"][0]["conversation"] == "helper-1"
        assert packet["submitted_actions"] and packet["terminal_outcome"] == "proposal"
    with (folder / "scores-template.csv").open() as stream:
        sheet = list(csv.DictReader(stream))
    assert [r["packet_id"] for r in sheet] == ["G001", "G002"] and not sheet[0]["episode_id"]


def test_score_summary_uses_pass_rule_agreement_and_adjudication(tmp_path):
    build_sample(batch(tmp_path), per_arm=5)
    folder = tmp_path / "grounding"
    key = {r["packet_id"]: r["controller"] for r in csv.DictReader((folder / "arm-key.csv").open())}
    single = next(p for p, arm in key.items() if arm == "single_agent")
    team = next(p for p, arm in key.items() if arm == "multi_agent")

    def sheet(name, rows):
        path = tmp_path / name
        with path.open("w", newline="") as stream:
            fields = [
                "packet_id",
                "row_type",
                "scorable",
                *("numerical_accuracy", "traceability", "action_support", "uncertainty"),
            ]
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for packet_id, row_type, scores in rows:
                writer.writerow(
                    dict(zip(fields, [packet_id, row_type, "true", *scores], strict=True))
                )
        return path

    first = sheet("a.csv", [(single, "original", (2, 2, 2, 1)), (team, "original", (2, 2, 2, 0))])
    second = sheet("b.csv", [(single, "original", (2, 2, 2, 1)), (team, "original", (2, 1, 2, 1))])
    pending = score_summary(tmp_path, [first, second])
    assert pending["pending_adjudication"] == [team]
    assert pending["arms"]["single_agent"]["passed"] == 1
    assert pending["exact_agreement"]["numerical_accuracy"] == 1.0
    assert pending["exact_agreement"]["traceability"] == 0.5
    agreed = sheet("c.csv", [(team, "adjudicated", (2, 1, 2, 1))])
    final = score_summary(tmp_path, [first, second, agreed])
    assert final["pending_adjudication"] == []
    assert final["arms"]["multi_agent"]["passed"] == 0  # 6 of 8 fails the 7-point rule.
    assert final["arms"]["multi_agent"]["mean_total"] == 6
