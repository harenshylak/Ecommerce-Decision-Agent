"""Matched development comparison through the persisted episode runner."""

import csv
from dataclasses import asdict
from pathlib import Path
from tempfile import mkdtemp

from ecommerce_agent.budget import InvestigationLimits, TokenRates, estimate_usage
from ecommerce_agent.config import ProjectConfig
from ecommerce_agent.episode import EpisodeFailure, run_persisted_episode
from ecommerce_agent.episode_evidence import controller_limits, redact_evidence, write_json
from ecommerce_agent.simulation import MILLI, Scenario

FAMILIES = ("normal", "demand_surge", "supplier_delay")
CONTROLLERS = ("fixed", "single_agent", "multi_agent")
FIELDS = (
    "scenario_id",
    "seed",
    "replicate",
    "controller",
    "status",
    "profit_28d_usd",
    "fill_rate_28d",
    "lost_units_28d",
    "input_tokens",
    "output_tokens",
    "model_calls",
    "tool_calls",
    "elapsed_seconds",
    "proposals",
    "no_ops",
    "escalations",
    "failures",
    "estimated_model_cost_usd",
)


def model_cost(report, rates):
    if rates is None:
        return None, "input and output rates were not explicitly configured"
    calls = report["model_calls"]
    recorded = report["model_usage"]
    if len(recorded) != calls or any(not row["usage_reported"] for row in recorded):
        return None, "provider token counts are missing for one or more attempted calls"
    limits = InvestigationLimits(
        input_tokens=sum(row["usage"]["input_tokens"] for row in recorded),
        output_tokens=sum(row["usage"]["output_tokens"] for row in recorded),
    )
    return float(estimate_usage(1, rates, limits).cost_usd), None


def summarize(report, rates):
    usage = report["usage"]
    states = [review["state"] for review in report["investigations"]]
    failures = (
        states.count("FAILED")
        + states.count("TIMED_OUT")
        + sum(proposal["status"] != "EXECUTED" for proposal in report["proposals"])
    )
    cost, cost_reason = model_cost(report, rates)
    result = {
        "status": "failed" if failures else "completed",
        **{
            key: usage.get(key, 0)
            for key in ("input_tokens", "output_tokens", "model_calls", "tool_calls")
        },
        "elapsed_seconds": report["elapsed_seconds"],
        "proposals": len(report["proposals"]),
        "no_ops": states.count("NO_OP"),
        "escalations": states.count("ESCALATED"),
        "failures": failures,
        "estimated_model_cost_usd": cost,
        "cost_missing_reason": cost_reason,
    }
    if failures:
        return result | {"error": "one or more investigations or executions failed"}
    extended = report["metrics"]["extended"]
    return result | {
        "profit_28d_usd": extended["operating_profit_millicents"] / (MILLI * 100),
        "fill_rate_28d": extended["fill_rate"],
        "lost_units_28d": extended["lost_units"],
    }


def compare_episodes(
    data_dir: Path,
    output: Path,
    *,
    config: ProjectConfig,
    seeds=(20261119,),
    replicates=1,
    controllers=CONTROLLERS,
    rates: TokenRates | None = None,
    dry_run=False,
):
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("provide one or more distinct seeds")
    if type(replicates) is not int or replicates < 1:
        raise ValueError("replicates must be a positive count")
    if (
        not controllers
        or len(set(controllers)) != len(controllers)
        or not set(controllers) <= set(CONTROLLERS)
    ):
        raise ValueError("provide one or more distinct supported controllers")
    if (config.simulation.episode_days, config.simulation.continuation_days) != (14, 14):
        raise ValueError("the comparison requires a 14-day core and 14-day continuation")
    if output.resolve().is_relative_to(data_dir.resolve()):
        raise ValueError("comparison output must be outside the prepared data directory")

    scenarios = [
        Scenario(scenario_id=f"dev-{family}-001", family=family, seed=seed, replicate=replicate)
        for family in FAMILIES
        for seed in seeds
        for replicate in range(replicates)
    ]
    matched = [(scenario, controller) for scenario in scenarios for controller in controllers]
    output.mkdir(parents=True, exist_ok=True)
    batch = Path(mkdtemp(prefix="comparison-", dir=output))
    planned = [
        {
            "scenario": asdict(scenario),
            "controller": controller,
            "run_directory": (
                f"runs/{scenario.family}-s{scenario.seed}-r{scenario.replicate}-{controller}"
            ),
        }
        for scenario, controller in matched
    ]
    metadata = redact_evidence(
        {
            "schema_version": "1.0.0",
            "usage": "development_only",
            "configuration": config.model_dump(mode="json"),
            "effective_controller_limits": {
                arm: controller_limits(config, arm) for arm in controllers
            },
            "model_rates_usd_per_million_tokens": asdict(rates) if rates is not None else None,
        }
    )
    plan_path = batch / "plan.json"
    write_json(plan_path, metadata | {"dry_run": dry_run, "runs": planned})
    result = {"output": str(batch), "planned_episodes": len(planned), "plan": str(plan_path)}
    if dry_run:
        return result | {"status": "dry_run", "model_calls": 0}

    rows = []
    for (scenario, controller), job in zip(matched, planned, strict=True):
        target = batch / job["run_directory"]
        row = dict.fromkeys(FIELDS) | {
            "scenario_id": scenario.scenario_id,
            "seed": scenario.seed,
            "replicate": scenario.replicate,
            "controller": controller,
        }
        try:
            report = run_persisted_episode(
                data_dir, scenario, controller, output=target, config=config
            )
            row["evidence"] = str(Path(report["report"]).relative_to(batch))
            row.update(summarize(report, rates))
        except EpisodeFailure as exc:
            row.update(status="failed", failures=1, error=str(exc), database=exc.database)
        except Exception as exc:
            row.update(status="failed", failures=1, error=type(exc).__name__)
        if row["estimated_model_cost_usd"] is None:
            row.setdefault("cost_missing_reason", "episode did not produce a usage report")
        rows.append(row)

    json_path, csv_path = batch / "results.json", batch / "results.csv"
    write_json(json_path, metadata | {"runs": rows})
    with csv_path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    failed = sum(row["status"] == "failed" for row in rows)
    return result | {
        "status": "failed" if failed else "completed",
        "failed_episodes": failed,
        "results_json": str(json_path),
        "results_csv": str(csv_path),
    }
