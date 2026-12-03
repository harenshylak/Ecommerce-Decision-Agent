"""Dashboard comparison: the same store scenarios through all three decision arms.

Runs the development scenarios (normal, demand surge, supplier delay; development seed) once per
arm. Every arm of a scenario sees the same data and the same keyed random draws, so profit
differences come from the decisions alone. Each episode is a full 28-day run on its own fresh
database through the real monitor, scheduler, approval and executor path, as in
`compare-episodes`. Episodes run a few at a time in background threads; the dashboard polls the
job for progress and final results.
"""

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkdtemp
from threading import Lock, Thread

from ecommerce_agent.budget import DEFAULT_TOKEN_RATES
from ecommerce_agent.comparison import summarize
from ecommerce_agent.config import ProjectConfig, load_config
from ecommerce_agent.controllers import controller_registry
from ecommerce_agent.episode import EPISODE_RUNTIME, EpisodeRunner
from ecommerce_agent.forecasting import load_history
from ecommerce_agent.local_database import start_database
from ecommerce_agent.simulation import Scenario, initialize_store

ARMS = ("fixed", "single_agent", "multi_agent")
DEVELOPMENT_SEED = 20261119
SCENARIOS = {
    "normal": {
        "label": "Normal demand",
        "detail": "Ordinary demand for 28 days.",
    },
    "demand_surge": {
        "label": "Demand surge",
        "detail": "Demand doubles from day 4 for 5 days.",
    },
    "supplier_delay": {
        "label": "Supplier delay",
        "detail": "Fast-supplier orders arrive 3 days late from day 4.",
    },
}
PARALLEL_EPISODES = 3
REFERENCE_SUMMARY = Path("var/evaluation/frozen-v1/summary.json")

EpisodeFn = Callable[[Scenario, str], dict]


def scenario_for(family: str) -> Scenario:
    return Scenario(scenario_id=f"dev-{family}-001", family=family, seed=DEVELOPMENT_SEED)


def episode_runner(data_dir: Path, output: Path, config: ProjectConfig | None = None) -> EpisodeFn:
    """One full persisted episode per call; returns the comparison row fields."""
    config = config or load_config()
    history = load_history(data_dir, tenant_id="m5")
    server = start_database()  # Started once here, so parallel episodes never race to start it.

    def run(scenario: Scenario, arm: str) -> dict:
        initial = initialize_store(data_dir, scenario, config)
        runner = EpisodeRunner(
            initial,
            history,
            config,
            controller_registry(history),
            arm,
            server_dsn=server,
            runtime_dir=EPISODE_RUNTIME,
        )
        try:
            runner.setup()
            report = runner.run()
            target = output / f"{scenario.family}-{arm}"
            target.mkdir(parents=True, exist_ok=True)
            runner.export(target / "evidence.json", report)
        finally:
            if runner.admin:
                runner.teardown()
        return summarize(report, DEFAULT_TOKEN_RATES)

    return run


def _mean(values):
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def aggregate(episodes: list[dict]) -> dict:
    """Per-arm totals and averages, plus each agent arm's profit difference from the fixed arm."""
    done = [e for e in episodes if e["status"] == "completed"]
    arms = {}
    for arm in ARMS:
        rows = [e["result"] for e in done if e["arm"] == arm]
        if not rows:
            continue
        costs = [r.get("estimated_model_cost_usd") for r in rows]
        arms[arm] = {
            "episodes": len(rows),
            "profit_usd": _mean(r.get("profit_28d_usd") for r in rows),
            "fill_rate": _mean(r.get("fill_rate_28d") for r in rows),
            "lost_units": _mean(r.get("lost_units_28d") for r in rows),
            "model_calls": sum(r.get("model_calls") or 0 for r in rows),
            "input_tokens": sum(r.get("input_tokens") or 0 for r in rows),
            "output_tokens": sum(r.get("output_tokens") or 0 for r in rows),
            "cost_usd": None if any(c is None for c in costs) else sum(costs),
            "seconds": _mean(r.get("elapsed_seconds") for r in rows),
            "proposals": sum(r.get("proposals") or 0 for r in rows),
            "no_ops": sum(r.get("no_ops") or 0 for r in rows),
            "escalations": sum(r.get("escalations") or 0 for r in rows),
        }
    profits = {
        (e["scenario"], e["arm"]): e["result"].get("profit_28d_usd")
        for e in done
        if e["result"].get("profit_28d_usd") is not None
    }
    for arm in ARMS[1:]:
        diffs = [
            profits[(family, arm)] - profits[(family, "fixed")]
            for family in SCENARIOS
            if (family, arm) in profits and (family, "fixed") in profits
        ]
        if arm in arms and diffs:
            arms[arm]["profit_vs_fixed_usd"] = statistics.fmean(diffs)
            arms[arm]["scenarios_beating_fixed"] = sum(d > 0 for d in diffs)
    ranked = sorted(
        (a for a in arms if arms[a]["profit_usd"] is not None),
        key=lambda a: arms[a]["profit_usd"],
        reverse=True,
    )
    return {"arms": arms, "best_profit_arm": ranked[0] if ranked else None}


def reference_summary(path: Path = REFERENCE_SUMMARY) -> dict | None:
    """The frozen 270-episode evaluation, if it has been run on this machine."""
    try:
        summary = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    arms = {}
    for arm in ARMS:
        row = summary.get("arms", {}).get(arm)
        if not row:
            return None
        arms[arm] = {
            "profit_usd": row["profit_28d_usd"]["mean"],
            "profit_ci95": row["profit_28d_usd"]["ci95"],
            "fill_rate": row["fill_rate_28d"]["mean"],
            "lost_units": row["lost_units_28d"]["mean"],
            "cost_usd": row["model_cost_usd_total"],
            "episodes": row["episodes"],
        }
    return {"episodes": summary.get("episodes_done"), "arms": arms}


class ComparisonJob:
    """One background comparison at a time; `state()` is safe to call while it runs."""

    def __init__(
        self, episode: EpisodeFn, families, arms, *, parallel=PARALLEL_EPISODES, output=None
    ):
        self._lock = Lock()
        self.output = output
        self._episode = episode
        self._parallel = parallel
        self.started = datetime.now(UTC).isoformat()
        self.finished = None
        self.status = "running"
        # Agent episodes first: they take longest, so the batch finishes sooner.
        order = sorted(arms, key=lambda arm: arm == "fixed")
        self.episodes = [
            {
                "scenario": family,
                "arm": arm,
                "status": "queued",
                "seconds": None,
                "result": None,
                "error": None,
            }
            for arm in order
            for family in families
        ]

    def start(self):
        Thread(target=self._run, name="arm-comparison", daemon=True).start()
        return self

    def _one(self, item):
        with self._lock:
            item["status"] = "running"
        begun = time.monotonic()
        try:
            result = self._episode(scenario_for(item["scenario"]), item["arm"])
            status = "completed" if result.get("status") == "completed" else "failed"
            error = result.get("error")
        except Exception as exc:  # Any episode failure stays visible and does not stop the rest.
            result, status, error = None, "failed", f"{type(exc).__name__}: {exc}"[:300]
        with self._lock:
            item.update(
                status=status,
                result=result,
                error=error,
                seconds=round(time.monotonic() - begun, 1),
            )

    def _run(self):
        with ThreadPoolExecutor(max_workers=self._parallel) as pool:
            list(pool.map(self._one, self.episodes))
        with self._lock:
            self.finished = datetime.now(UTC).isoformat()
            failed = any(e["status"] == "failed" for e in self.episodes)
            self.status = "completed_with_failures" if failed else "completed"
        if self.output:
            (self.output / "results.json").write_text(json.dumps(self.state(), indent=2))

    def state(self) -> dict:
        with self._lock:
            episodes = [dict(e) for e in self.episodes]
            status, finished = self.status, self.finished
        return {
            "status": status,
            "started": self.started,
            "finished": finished,
            "episodes": episodes,
            "done": sum(e["status"] in {"completed", "failed"} for e in episodes),
            "total": len(episodes),
            "summary": aggregate(episodes),
            "output": str(self.output) if self.output else None,
        }


def new_output_dir(root: Path = Path("var/comparisons")) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    return Path(mkdtemp(prefix="dashboard-", dir=root))
