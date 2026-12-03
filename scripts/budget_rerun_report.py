"""Compare the budget rerun against frozen-v1 for the same episodes, and against the fixed arm."""

import csv
import json
import statistics
from pathlib import Path

FROZEN = Path("var/evaluation/frozen-v1/results.csv")
RERUN = Path("var/evaluation/budget-rerun-v1/runs")


def key(row):
    return (row["scenario_id"], int(row["replicate"]), row["controller"])


frozen = {key(r): r for r in csv.DictReader(FROZEN.open())}
rerun = {}
for path in RERUN.glob("*/row.json"):
    row = json.loads(path.read_text())
    if row.get("status") == "completed":
        rerun[key(row)] = row

out = {}
for arm in ("single_agent", "multi_agent"):
    keys = [k for k in rerun if k[2] == arm]
    if not keys:
        continue
    before = [float(frozen[k]["profit_28d_usd"]) for k in keys]
    after = [float(rerun[k]["profit_28d_usd"]) for k in keys]
    fixed = [float(frozen[(k[0], k[1], "fixed")]["profit_28d_usd"]) for k in keys]
    esc_before = sum(int(frozen[k]["escalations"]) for k in keys)
    esc_after = sum(int(rerun[k]["escalations"]) for k in keys)
    cost_before = sum(float(frozen[k]["estimated_model_cost_usd"] or 0) for k in keys)
    cost_after = sum(float(rerun[k]["estimated_model_cost_usd"] or 0) for k in keys)

    # Whole-arm mean with these episodes replaced (other episodes keep their frozen result).
    all_keys = [k for k in frozen if k[2] == arm]
    merged = [float((rerun.get(k) or frozen[k])["profit_28d_usd"]) for k in all_keys]
    frozen_all = [float(frozen[k]["profit_28d_usd"]) for k in all_keys]
    fixed_all = [float(r["profit_28d_usd"]) for k2, r in frozen.items() if k2[2] == "fixed"]
    out[arm] = {
        "episodes_rerun": len(keys),
        "profit_mean_before": statistics.fmean(before),
        "profit_mean_after": statistics.fmean(after),
        "fixed_mean_same_episodes": statistics.fmean(fixed),
        "beat_fixed_before": sum(b > f for b, f in zip(before, fixed)),
        "beat_fixed_after": sum(a > f for a, f in zip(after, fixed)),
        "improved_vs_own_frozen": sum(a > b for a, b in zip(after, before)),
        "escalations_before": esc_before,
        "escalations_after": esc_after,
        "cost_before_usd": cost_before,
        "cost_after_usd": cost_after,
        "arm_mean_frozen": statistics.fmean(frozen_all),
        "arm_mean_with_reruns": statistics.fmean(merged),
        "fixed_arm_mean": statistics.fmean(fixed_all),
    }
print(json.dumps(out, indent=2))
Path("var/evaluation/budget-rerun-v1/report.json").write_text(json.dumps(out, indent=2))
