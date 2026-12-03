"""Budget sensitivity rerun: agent episodes that escalated under the frozen budget, rerun with more.

The frozen evaluation (var/evaluation/frozen-v1) is left untouched. Every selected episode is the
same held-out scenario and replicate, so its fixed-arm result in frozen-v1 is still the matched
baseline (the fixed arm makes no model calls and its code has not changed since the frozen run).

Usage: .venv/bin/python scripts/budget_rerun.py [--limit N] [--parallel 3]
"""

from __future__ import annotations

import argparse
import csv
import json
import time
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from threading import Lock

from ecommerce_agent import agent, episode_evidence, multi_agent, scheduling
from ecommerce_agent.budget import TokenRates
from ecommerce_agent.comparison import summarize
from ecommerce_agent.config import load_config
from ecommerce_agent.controllers import controller_registry
from ecommerce_agent.episode import EPISODE_RUNTIME, EpisodeRunner
from ecommerce_agent.forecasting import load_history
from ecommerce_agent.frozen_evaluation import load_frozen_scenarios
from ecommerce_agent.local_database import start_database
from ecommerce_agent.simulation import Scenario, initialize_store

FROZEN = Path("var/evaluation/frozen-v1")
OUTPUT = Path("var/evaluation/budget-rerun-v1")
DATA = Path("var/data/m5")

# Raised limits (frozen value in the comment).
MODEL_LIMITS = {
    "max_model_calls": 10,  # 6
    "max_input_tokens": 40000,  # 18,000
    "max_output_tokens": 8000,  # 3,000 (single agent)
    "max_tool_calls": 20,  # 12
    "max_compare_calls": 5,  # 3
    "max_wall_seconds": 180,  # 90
}
TEAM_OUTPUT = 12000  # 5,000
MAIN_OUTPUT_PER_CALL = 3000  # 1,200
SPECIALIST_OUTPUT_PER_CALL = 3000  # 1,600
SUPERVISOR_OUTPUT_RESERVE = 2000  # 1,000
WALL_SECONDS, LEASE_SECONDS = 180, 270  # 90, 150


def raise_budget():
    agent.MAX_OUTPUT_PER_CALL = MAIN_OUTPUT_PER_CALL
    agent.Conversation.__init__.__kwdefaults__["output_ceiling"] = MAIN_OUTPUT_PER_CALL
    multi_agent.TEAM_MAX_OUTPUT_TOKENS = TEAM_OUTPUT
    multi_agent.SPECIALIST_OUTPUT_PER_CALL = SPECIALIST_OUTPUT_PER_CALL
    multi_agent.SUPERVISOR_OUTPUT_RESERVE = SUPERVISOR_OUTPUT_RESERVE
    scheduling.WORKER_WALL_SECONDS = WALL_SECONDS
    scheduling.WORKER_LEASE_SECONDS = LEASE_SECONDS
    episode_evidence.WORKER_WALL_SECONDS = WALL_SECONDS
    episode_evidence.WORKER_LEASE_SECONDS = LEASE_SECONDS
    config = load_config()
    return config.model_copy(update={"model": config.model.model_copy(update=MODEL_LIMITS)})


def budget_escalated_runs():
    """Agent runs in frozen-v1 with at least one escalation caused by the review budget."""
    runs = []
    for evidence in sorted(FROZEN.glob("runs/*/episode-*/evidence.json")):
        name = evidence.parts[-3]
        if name.endswith("-fixed"):
            continue
        reviews = json.loads(evidence.read_text())["controller_evidence"]["investigations"]
        reasons = [
            (r.get("outcome") or {}).get("explanation", "")
            for r in reviews
            if (r.get("outcome") or {}).get("kind") == "escalation"
        ]
        if any("budget" in reason.lower() for reason in reasons):
            runs.append(name)
    return runs


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int)
    parser.add_argument("--parallel", type=int, default=3)
    args = parser.parse_args()

    config = raise_budget()
    plan = json.loads((FROZEN / "plan.json").read_text())
    rates = TokenRates(
        Decimal(plan["model_rates_usd_per_million_tokens"]["input_per_million_usd"]),
        Decimal(plan["model_rates_usd_per_million_tokens"]["output_per_million_usd"]),
    )
    scenarios = {s.scenario_id: s for s in load_frozen_scenarios()}
    names = budget_escalated_runs()[: args.limit]
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "plan.json").write_text(
        json.dumps(
            {
                "source": str(FROZEN),
                "runs": names,
                "model_limits": MODEL_LIMITS,
                "team_max_output_tokens": TEAM_OUTPUT,
                "main_output_per_call": MAIN_OUTPUT_PER_CALL,
                "specialist_output_per_call": SPECIALIST_OUTPUT_PER_CALL,
                "supervisor_output_reserve": SUPERVISOR_OUTPUT_RESERVE,
                "worker_wall_seconds": WALL_SECONDS,
                "worker_lease_seconds": LEASE_SECONDS,
            },
            indent=2,
        )
    )
    print(f"{len(names)} runs to redo", flush=True)

    history = load_history(DATA, tenant_id="m5")
    server = start_database()
    lock, done = Lock(), []

    def one(name):
        target = OUTPUT / "runs" / name
        saved = target / "row.json"
        if saved.exists():
            row = json.loads(saved.read_text())
            if row["status"] == "completed":
                with lock:
                    done.append(row)
                return
        scenario_id, rest = name.rsplit("-r", 1)
        replicate, controller = rest.split("-", 1)
        scenario = Scenario(**(asdict(scenarios[scenario_id]) | {"replicate": int(replicate)}))
        row = {"run": name, "scenario_id": scenario_id, "family": scenario.family,
               "replicate": int(replicate), "controller": controller}
        begun = time.monotonic()
        runner = EpisodeRunner(
            initialize_store(DATA, scenario, config),
            history, config, controller_registry(history), controller,
            server_dsn=server, runtime_dir=EPISODE_RUNTIME,
        )
        try:
            runner.setup()
            report = runner.run()
            target.mkdir(parents=True, exist_ok=True)
            runner.export(target / "evidence.json", report)
            row |= summarize(report, rates)
        except Exception as exc:
            row |= {"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
        finally:
            if runner.admin:
                runner.teardown()
        target.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(row, indent=2, default=str))
        with lock:
            done.append(row)
            print(
                f"[{len(done)}/{len(names)}] {name} {row.get('status')} "
                f"profit={row.get('profit_28d_usd')} esc={row.get('escalations')} "
                f"cost=${row.get('estimated_model_cost_usd')} {time.monotonic() - begun:.0f}s",
                flush=True,
            )

    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        list(pool.map(one, names))

    rows = sorted(done, key=lambda r: r["run"])
    fields = sorted({k for r in rows for k in r})
    with (OUTPUT / "results.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print("done", flush=True)


if __name__ == "__main__":
    main()
