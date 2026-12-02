"""Explanation-grounding sample for human scoring (see docs/grounding-rubric.md).

`build_sample` draws a random sample of terminal agent investigations from a finished
evaluation batch and writes one packet per investigation. Packets hold only what the agent
could see at that review (alerts, briefings, tool outputs) plus its explanation and exact
decision. Evaluator-only data and later outcomes are left out, and the arm is masked: packet IDs
are shuffled across arms, conversation names are replaced, and the arm key is written to a
separate file that reviewers should not open. `score_summary` totals completed score sheets.
"""

from __future__ import annotations

import csv
import json
import random
import statistics
from pathlib import Path

from ecommerce_agent.frozen_evaluation import EVALUATION_SEED, replace_json

AGENT_ARMS = ("single_agent", "multi_agent")
TERMINAL = {"PROPOSED": "proposal", "NO_OP": "no_op", "ESCALATED": "escalation"}
CRITERIA = ("numerical_accuracy", "traceability", "action_support", "uncertainty")
TEMPLATE = Path(__file__).resolve().parents[2] / "docs" / "grounding-scores.csv"


def _investigations(output: Path, arm: str):
    for row in json.loads((output / "results.json").read_text())["runs"]:
        if row["controller"] != arm or not row.get("evidence"):
            continue
        evidence = json.loads((output / row["evidence"]).read_text())
        for review in evidence["controller_evidence"]["investigations"]:
            yield row, evidence, review


def _mask_conversations(records):
    names = {}
    for record in records:
        conv = record.get("conversation") or "main"
        if conv not in names:
            helpers = sum(name != "main" for name in names.values())
            names[conv] = "main" if conv == "main" else f"helper-{helpers + 1}"
        record["conversation"] = names[conv]
    return records


def packet(evidence, review):
    run = review["run_id"]
    controller = evidence["controller_evidence"]
    tools = [
        {k: t[k] for k in ("sequence", "conversation", "evidence_id", "tool", "arguments")}
        | {"result_shown_to_agent": t["model_view"], "tool_output": t["output"]}
        for t in controller["tools"]
        if t["run_id"] == run
    ]
    briefings = [
        {k: v for k, v in b.items() if k not in ("run_id",)}
        for b in controller["briefings"]
        if b["run_id"] == run
    ]
    proposal = next(
        (p for p in evidence["application_records"]["proposals"] if p["run_id"] == run), None
    )
    return {
        "review_day": review["review_day"],
        "terminal_outcome": TERMINAL[review["state"]],
        "explanation": review["explanation"],
        "cited_evidence_ids": review["evidence_ids"],
        "submitted_actions": proposal["payload"]["actions"] if proposal else [],
        "review_request": review["request"],
        "briefings": _mask_conversations(briefings),
        "tool_records": _mask_conversations(tools),
    }


def build_sample(output: Path, *, per_arm=30, seed=EVALUATION_SEED):
    """Write grounding/packets/G###.json, a score sheet, and a separate arm key."""
    rng = random.Random(seed)
    chosen, unscorable = [], []
    for arm in AGENT_ARMS:
        pool = []
        for row, evidence, review in _investigations(output, arm):
            if review["state"] in TERMINAL:
                pool.append((arm, row, evidence, review))
            else:
                unscorable.append(
                    {
                        "controller": arm,
                        "episode_id": evidence["episode_id"],
                        "run_id": review["run_id"],
                        "state": review["state"],
                    }
                )
        pool.sort(key=lambda item: (item[2]["episode_id"], item[3]["run_id"]))
        chosen += rng.sample(pool, min(per_arm, len(pool)))
    rng.shuffle(chosen)  # Packet numbers do not reveal the arm.

    folder = output / "grounding"
    (folder / "packets").mkdir(parents=True, exist_ok=True)
    header = ["packet_id", *TEMPLATE.read_text().splitlines()[0].split(",")]
    sheet, key = [], []
    for number, (arm, _row, evidence, review) in enumerate(chosen, start=1):
        packet_id = f"G{number:03d}"
        proposal = next(
            (
                p
                for p in evidence["application_records"]["proposals"]
                if p["run_id"] == review["run_id"]
            ),
            None,
        )
        replace_json(
            folder / "packets" / f"{packet_id}.json",
            {"packet_id": packet_id} | packet(evidence, review),
        )
        sheet.append(
            dict.fromkeys(header, "")
            | {
                "packet_id": packet_id,  # episode_id stays blank: it is in the arm key.
                "run_id": review["run_id"],
                "proposal_id": proposal["proposal_id"] if proposal else "",
                "review_day": review["review_day"],
                "terminal_outcome": TERMINAL[review["state"]],
                "row_type": "original",
                "scorable": "true",
            }
        )
        key.append(
            {
                "packet_id": packet_id,
                "controller": arm,
                "episode_id": evidence["episode_id"],
                "run_id": review["run_id"],
            }
        )
    _write_csv(folder / "scores-template.csv", header, sheet)
    _write_csv(folder / "arm-key.csv", ["packet_id", "controller", "episode_id", "run_id"], key)
    replace_json(folder / "unscorable.json", unscorable)
    return {
        "packets": len(chosen),
        "per_arm": {arm: sum(c[0] == arm for c in chosen) for arm in AGENT_ARMS},
        "unscorable": len(unscorable),
        "folder": str(folder),
    }


def _write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _read_scores(path):
    with Path(path).open(newline="", encoding="utf-8") as stream:
        return [r for r in csv.DictReader(stream) if r.get("scorable", "").lower() == "true"]


def _passes(scores):
    return sum(scores) >= 7 and min(scores) > 0  # The rubric's proposed pass rule.


def score_summary(output: Path, sheets):
    """Per-arm grounding results from one or more reviewers' completed score sheets.

    Adjudicated rows replace the original rows for the same packet; agreement is reported from
    the original rows of the first two reviewers."""
    arms = {
        r["packet_id"]: r["controller"]
        for r in csv.DictReader((output / "grounding" / "arm-key.csv").open(encoding="utf-8"))
    }
    originals, adjudicated = {}, {}
    for sheet in sheets:
        for row in _read_scores(sheet):
            if any(row.get(c, "") == "" for c in CRITERIA):
                continue
            scores = [int(row[c]) for c in CRITERIA]
            if any(s not in (0, 1, 2) for s in scores):
                raise ValueError(f"scores must be 0, 1 or 2 ({row['packet_id']})")
            target = adjudicated if row.get("row_type") == "adjudicated" else originals
            target.setdefault(row["packet_id"], []).append(scores)
    final = {}
    for packet_id, rows in originals.items():
        if packet_id in adjudicated:
            final[packet_id] = adjudicated[packet_id][-1]
        elif len(rows) == 1 or all(r == rows[0] for r in rows):
            final[packet_id] = rows[0]
        # Disagreements without an adjudicated row stay out until resolved.
    pending = sorted(set(originals) - set(final))
    two = [rows[:2] for rows in originals.values() if len(rows) >= 2]
    agreement = (
        {c: statistics.fmean(a[i] == b[i] for a, b in two) for i, c in enumerate(CRITERIA)}
        if two
        else None
    )
    result = {"pending_adjudication": pending, "exact_agreement": agreement, "arms": {}}
    for arm in AGENT_ARMS:
        rows = [s for p, s in final.items() if arms.get(p) == arm]
        result["arms"][arm] = {
            "scored": len(rows),
            "passed": sum(_passes(s) for s in rows),
            "pass_rate": statistics.fmean(_passes(s) for s in rows) if rows else None,
            "mean_scores": {
                c: statistics.fmean(s[i] for s in rows) if rows else None
                for i, c in enumerate(CRITERIA)
            },
            "mean_total": statistics.fmean(sum(s) for s in rows) if rows else None,
        }
    return result
