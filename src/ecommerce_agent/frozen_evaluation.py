"""Phase 5: the frozen matched evaluation (30 held-out scenarios x replicates x three arms).

The scenario set is generated once from a fixed master seed, committed as
`config/evaluation-scenarios.json`, and checked against the generator before every run. Each
episode writes its own `row.json`, so an interrupted batch resumes where it stopped. The batch
records the code commit it started on and refuses to resume on different code, so results are
never mixed across versions. A spend guard stops before an agent episode could take the
estimated model cost past the limit.
"""

from __future__ import annotations

import csv
import json
import os
import random
import statistics
import subprocess
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

from ecommerce_agent.budget import DEFAULT_TOKEN_RATES, TokenRates
from ecommerce_agent.comparison import CONTROLLERS, FAMILIES, FIELDS, summarize
from ecommerce_agent.config import ProjectConfig
from ecommerce_agent.episode import EpisodeFailure, run_persisted_episode
from ecommerce_agent.episode_evidence import controller_limits, redact_evidence, write_json
from ecommerce_agent.simulation import Scenario

EVALUATION_SEED = 20261203  # Master seed for the held-out set; development used 20261119.
DEVELOPMENT_SEEDS = frozenset({20261119})
PER_FAMILY = 10
REPLICATES = 3
SCENARIO_FILE = Path(__file__).resolve().parents[2] / "config" / "evaluation-scenarios.json"
# Pre-registered parameter grid. A supplier delay starts at onset and lasts for the episode,
# so it has no duration; a demand surge has an onset, a duration, and a multiplier.
GRID = {
    "onset_day": tuple(range(3, 9)),
    "duration_days": tuple(range(3, 8)),
    "demand_multiplier": (1.5, 2.0, 2.5, 3.0),
    "delay_days": tuple(range(2, 6)),
}
# Worst case for one agent episode: four reviews at the team's caps (18k input, 5k output).
WORST_EPISODE_INPUT, WORST_EPISODE_OUTPUT = 4 * 18_000, 4 * 5_000
METRICS = ("profit_28d_usd", "fill_rate_28d", "lost_units_28d")
LOWER_IS_BETTER = {"lost_units_28d"}
PAIRS = (("single_agent", "fixed"), ("multi_agent", "fixed"), ("multi_agent", "single_agent"))


def frozen_scenarios(master_seed=EVALUATION_SEED, per_family=PER_FAMILY) -> list[Scenario]:
    rng = random.Random(master_seed)
    used = set(DEVELOPMENT_SEEDS)
    scenarios = []
    for family in FAMILIES:
        for index in range(1, per_family + 1):
            seed = rng.randrange(10**8)
            while seed in used:
                seed = rng.randrange(10**8)
            used.add(seed)
            params = {}
            if family == "demand_surge":
                params = {
                    "onset_day": rng.choice(GRID["onset_day"]),
                    "duration_days": rng.choice(GRID["duration_days"]),
                    "demand_multiplier": rng.choice(GRID["demand_multiplier"]),
                }
            elif family == "supplier_delay":
                params = {
                    "onset_day": rng.choice(GRID["onset_day"]),
                    "delay_days": rng.choice(GRID["delay_days"]),
                }
            scenarios.append(
                Scenario(
                    scenario_id=f"eval-{family}-{index:03d}",
                    family=family,
                    seed=seed,
                    replicate=0,
                    **params,
                )
            )
    return scenarios


def scenario_document(scenarios) -> dict:
    return {
        "schema_version": "1.0.0",
        "master_seed": EVALUATION_SEED,
        "per_family": PER_FAMILY,
        "grid": {key: list(values) for key, values in GRID.items()},
        "scenarios": [asdict(s) for s in scenarios],
    }


def load_frozen_scenarios(path: Path = SCENARIO_FILE) -> list[Scenario]:
    """The committed set, which must equal the generator's output."""
    document = json.loads(path.read_text())
    expected = scenario_document(frozen_scenarios())
    if document != expected:
        raise ValueError("config/evaluation-scenarios.json does not match the frozen generator")
    return [Scenario(**s) for s in document["scenarios"]]


def code_version(root: Path = SCENARIO_FILE.parents[1]):
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        return {
            "commit": git("rev-parse", "HEAD"),
            # Tree hashes identify the code and settings; docs-only commits do not change them.
            "source_tree": git("rev-parse", "HEAD:src"),
            "config_tree": git("rev-parse", "HEAD:config"),
            "dirty": bool(git("status", "--porcelain", "--", "src", "config")),
        }
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "source_tree": None, "config_tree": None, "dirty": None}


def replace_json(path: Path, value):
    """Atomically write or replace a JSON summary file."""
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        json.dump(value, stream, indent=2, sort_keys=True, default=str, allow_nan=False)
        stream.write("\n")
    os.replace(stream.name, path)


def _comparable(plan):
    return json.loads(json.dumps(plan, default=str)) | {
        "code": {k: v for k, v in plan["code"].items() if k != "commit"}
    }


def worst_case_cost(rates: TokenRates) -> Decimal:
    return (
        Decimal(WORST_EPISODE_INPUT) * rates.input_per_million_usd
        + Decimal(WORST_EPISODE_OUTPUT) * rates.output_per_million_usd
    ) / Decimal(1_000_000)


def row_cost(row, rates: TokenRates) -> Decimal:
    """Recorded cost, or a conservative estimate from the usage ledger when it is missing."""
    if row.get("estimated_model_cost_usd") is not None:
        return Decimal(str(row["estimated_model_cost_usd"]))
    if row["controller"] == "fixed":
        return Decimal(0)
    if row.get("input_tokens") is None:
        return worst_case_cost(rates)
    return (
        Decimal(row["input_tokens"] or 0) * rates.input_per_million_usd
        + Decimal(row["output_tokens"] or 0) * rates.output_per_million_usd
    ) / Decimal(1_000_000)


def run_id(scenario: Scenario, replicate: int, controller: str) -> str:
    return f"{scenario.scenario_id}-r{replicate}-{controller}"


def plan_runs(scenarios, replicates, controllers):
    """Matched order: all arms of one scenario replicate run back to back, so a partial batch
    still holds complete matched groups."""
    return [
        (scenario, replicate, controller)
        for scenario in scenarios
        for replicate in range(replicates)
        for controller in controllers
    ]


def run_evaluation(
    data_dir: Path,
    output: Path,
    *,
    config: ProjectConfig,
    scenarios=None,
    replicates=REPLICATES,
    controllers=CONTROLLERS,
    rates: TokenRates = DEFAULT_TOKEN_RATES,
    max_cost_usd: Decimal = Decimal("5"),
    retry_failed=False,
    limit=None,
    dry_run=False,
    runner=run_persisted_episode,
    version=None,
    allow_dirty=False,
):
    scenarios = scenarios if scenarios is not None else load_frozen_scenarios()
    if (config.simulation.episode_days, config.simulation.continuation_days) != (14, 14):
        raise ValueError("the evaluation requires a 14-day core and 14-day continuation")
    if output.resolve().is_relative_to(data_dir.resolve()):
        raise ValueError("evaluation output must be outside the prepared data directory")
    version = version or code_version()
    if version["dirty"] and not (allow_dirty or dry_run):
        raise ValueError("commit src/ and config/ first; the frozen evaluation records its code")
    jobs = plan_runs(scenarios, replicates, controllers)
    plan = redact_evidence(
        {
            "schema_version": "1.0.0",
            "usage": "frozen_evaluation",
            "code": version,
            "configuration": config.model_dump(mode="json"),
            "effective_controller_limits": {
                arm: controller_limits(config, arm) for arm in controllers
            },
            "model_rates_usd_per_million_tokens": asdict(rates),
            "max_cost_usd": str(max_cost_usd),
            "replicates": replicates,
            "controllers": list(controllers),
            "scenarios": [asdict(s) for s in scenarios],
            "runs": [run_id(*job) for job in jobs],
        }
    )
    output.mkdir(parents=True, exist_ok=True)
    plan_path = output / "plan.json"
    if plan_path.exists():
        previous = json.loads(plan_path.read_text())
        if _comparable(previous) != _comparable(plan):
            raise ValueError(
                "this output directory holds a batch with a different plan or code version; "
                "use a new --output directory"
            )
    else:
        write_json(plan_path, plan)
    if dry_run:
        return {"status": "dry_run", "output": str(output), "planned_episodes": len(jobs)}

    spent = Decimal(0)
    rows, stopped = {}, None
    ran = 0
    for scenario, replicate, controller in jobs:
        name = run_id(scenario, replicate, controller)
        target = output / "runs" / name
        saved = target / "row.json"
        if saved.exists():
            row = json.loads(saved.read_text())
            if row["status"] == "completed" or not retry_failed:
                rows[name] = row
                spent += row_cost(row, rates)
                continue
        if limit is not None and ran >= limit:
            stopped = "limit"
            break
        if controller != "fixed" and spent + worst_case_cost(rates) > max_cost_usd:
            stopped = "spend_limit"
            break
        if target.exists():  # A crash left a partial episode; keep it aside for inspection.
            for stale in target.glob("episode-*"):
                stale.rename(target / f"abandoned-{stale.name}")
            saved.unlink(missing_ok=True)
        row = dict.fromkeys(FIELDS) | {
            "scenario_id": scenario.scenario_id,
            "family": scenario.family,
            "seed": scenario.seed,
            "replicate": replicate,
            "controller": controller,
        }
        episode = Scenario(**(asdict(scenario) | {"replicate": replicate}))
        try:
            report = runner(data_dir, episode, controller, output=target, config=config)
            row["evidence"] = str(Path(report["report"]).relative_to(output))
            row.update(summarize(report, rates))
        except EpisodeFailure as exc:
            row.update(status="failed", failures=1, error=str(exc), database=exc.database)
        except Exception as exc:  # Recorded as a technical failure, never silently dropped.
            row.update(status="failed", failures=1, error=type(exc).__name__)
        target.mkdir(parents=True, exist_ok=True)
        write_json(saved, row)
        rows[name] = row
        spent += row_cost(row, rates)
        ran += 1

    ordered = [rows[run_id(*job)] for job in jobs if run_id(*job) in rows]
    finished = len(ordered) == len(jobs)
    write_results(output, ordered, plan)
    summary = analyse(ordered)
    summary |= {
        "complete": finished,
        "episodes_done": len(ordered),
        "episodes_planned": len(jobs),
        "estimated_model_cost_usd": float(spent),
        "stopped": stopped,
    }
    replace_json(output / "summary.json", summary)
    return {
        "status": "completed" if finished else (stopped or "incomplete"),
        "output": str(output),
        "episodes_done": len(ordered),
        "episodes_planned": len(jobs),
        "failed_episodes": sum(r["status"] == "failed" for r in ordered),
        "estimated_model_cost_usd": float(spent),
        "summary": str(output / "summary.json"),
    }


def write_results(output: Path, rows, plan):
    replace_json(output / "results.json", {"code": plan["code"], "runs": rows})
    path = output / "results.csv"
    with NamedTemporaryFile(
        dir=output, mode="w", encoding="utf-8", newline="", delete=False
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=("family", *FIELDS), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(stream.name, path)


# ---- analysis -----------------------------------------------------------------------------------
def bootstrap_interval(values, *, seed=EVALUATION_SEED, resamples=10_000, level=0.95):
    """Percentile bootstrap of the mean. Values are per-scenario, so resampling respects the
    matched design (replicates are averaged within a scenario first)."""
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    n = len(values)
    means = sorted(statistics.fmean(rng.choices(values, k=n)) for _ in range(resamples))
    tail = (1 - level) / 2
    return [means[int(tail * resamples)], means[int((1 - tail) * resamples) - 1]]


def _per_scenario(rows, controller, metric):
    by_scenario = {}
    for row in rows:
        if row["controller"] == controller and row["status"] == "completed":
            by_scenario.setdefault(row["scenario_id"], []).append(row[metric])
    return {k: statistics.fmean(v) for k, v in by_scenario.items()}


def _arm_summary(rows, controller):
    mine = [r for r in rows if r["controller"] == controller]
    done = [r for r in mine if r["status"] == "completed"]
    result = {
        "episodes": len(mine),
        "completed": len(done),
        "failed": len(mine) - len(done),
    }
    for metric in METRICS:
        values = list(_per_scenario(rows, controller, metric).values())
        result[metric] = {
            "mean": statistics.fmean(values) if values else None,
            "ci95": bootstrap_interval(values),
            "scenarios": len(values),
        }
    for key in (
        "proposals",
        "no_ops",
        "escalations",
        "model_calls",
        "input_tokens",
        "output_tokens",
    ):
        total = sum(r.get(key) or 0 for r in mine)
        result[f"{key}_per_episode"] = total / len(mine) if mine else None
    costs = [
        r["estimated_model_cost_usd"] for r in mine if r.get("estimated_model_cost_usd") is not None
    ]
    result["model_cost_usd_total"] = sum(costs)
    seconds = [r["elapsed_seconds"] for r in done if r.get("elapsed_seconds") is not None]
    result["elapsed_seconds_mean"] = statistics.fmean(seconds) if seconds else None
    return result


def _paired(rows, left, right, families=None):
    result = {}
    for metric in METRICS:
        a = _per_scenario(
            [r for r in rows if not families or r["family"] in families], left, metric
        )
        b = _per_scenario(
            [r for r in rows if not families or r["family"] in families], right, metric
        )
        # A scenario counts only when both arms completed every replicate they ran.
        incomplete = {
            r["scenario_id"]
            for r in rows
            if r["controller"] in (left, right) and r["status"] != "completed"
        }
        common = sorted((a.keys() & b.keys()) - incomplete)
        diffs = [a[s] - b[s] for s in common]
        result[metric] = {
            "mean_difference": statistics.fmean(diffs) if diffs else None,
            "ci95": bootstrap_interval(diffs),
            "scenarios": len(diffs),
            # Lost units: fewer is better, so the left arm wins where the difference is negative.
            "left_better_in": sum(
                (d < 0) if metric in LOWER_IS_BETTER else (d > 0) for d in diffs
            ),
        }
    return result


def analyse(rows):
    arms = sorted({r["controller"] for r in rows}, key=CONTROLLERS.index)
    pairs = [(a, b) for a, b in PAIRS if a in arms and b in arms]
    return {
        "note": (
            "Means are over scenarios (replicates averaged within each scenario). Intervals are "
            "95% percentile bootstrap over scenarios. Paired differences are left minus right on "
            "matched scenarios where both arms completed every replicate."
        ),
        "arms": {arm: _arm_summary(rows, arm) for arm in arms},
        "paired": {f"{a} - {b}": _paired(rows, a, b) for a, b in pairs},
        "paired_by_family": {
            family: {f"{a} - {b}": _paired(rows, a, b, {family}) for a, b in pairs}
            for family in FAMILIES
        },
    }


def reanalyse(output: Path):
    """Rebuild results and summary from the saved rows (e.g. after a stopped batch)."""
    plan = json.loads((output / "plan.json").read_text())
    rows = []
    for name in plan["runs"]:
        saved = output / "runs" / name / "row.json"
        if saved.exists():
            rows.append(json.loads(saved.read_text()))
    write_results(output, rows, plan)
    summary = analyse(rows) | {
        "complete": len(rows) == len(plan["runs"]),
        "episodes_done": len(rows),
        "episodes_planned": len(plan["runs"]),
    }
    replace_json(output / "summary.json", summary)
    return summary
