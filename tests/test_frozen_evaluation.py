"""Phase 5 frozen evaluation: the committed held-out set, matched order, resume, version and
spend guards, and paired statistics. A fake episode runner keeps these tests offline."""

import json
from decimal import Decimal

import pytest

from ecommerce_agent.budget import DEFAULT_TOKEN_RATES
from ecommerce_agent.config import load_config
from ecommerce_agent.frozen_evaluation import (
    DEVELOPMENT_SEEDS,
    GRID,
    analyse,
    bootstrap_interval,
    frozen_scenarios,
    load_frozen_scenarios,
    reanalyse,
    run_evaluation,
    worst_case_cost,
)
from ecommerce_agent.simulation import Scenario

VERSION = {"commit": "abc", "source_tree": "s1", "config_tree": "c1", "dirty": False}
PROFIT = {"fixed": 400.0, "single_agent": 410.0, "multi_agent": 390.0}


class FakeRunner:
    def __init__(self, fail=(), crash_after=None):
        self.calls, self.fail, self.crash_after = [], set(fail), crash_after

    def __call__(self, data_dir, scenario, controller, *, output, config):
        if self.crash_after is not None and len(self.calls) >= self.crash_after:
            raise KeyboardInterrupt  # A killed process: nothing is recorded for this episode.
        self.calls.append((scenario.scenario_id, scenario.replicate, controller))
        output.mkdir(parents=True, exist_ok=True)
        (output / "episode-x").mkdir(exist_ok=True)
        if (scenario.scenario_id, controller) in self.fail:
            raise RuntimeError("gateway down")
        agent = controller != "fixed"
        calls = 3 if agent else 0
        return {
            "report": str(output / "episode-x" / "evidence.json"),
            "usage": {
                "input_tokens": 10_000 * agent,
                "output_tokens": 1_000 * agent,
                "model_calls": calls,
                "tool_calls": 4,
            },
            "investigations": [{"state": "PROPOSED"}],
            "proposals": [{"status": "EXECUTED"}],
            "elapsed_seconds": 1.0,
            "model_calls": calls,
            "model_usage": [
                {"usage_reported": True, "usage": {"input_tokens": 3_000, "output_tokens": 300}}
            ]
            * calls,
            "metrics": {
                "extended": {
                    "operating_profit_millicents": int(
                        (PROFIT[controller] + scenario.replicate) * 100_000
                    ),
                    "fill_rate": 0.9,
                    "lost_units": 5,
                }
            },
        }


def small(n=2):
    return [Scenario(scenario_id=f"t-{i}", family="normal", seed=100 + i) for i in range(n)]


def evaluate(tmp_path, runner, **kwargs):
    defaults = {
        "config": load_config(),
        "scenarios": small(),
        "replicates": 2,
        "runner": runner,
        "version": VERSION,
    }
    return run_evaluation(tmp_path / "data", tmp_path / "out", **(defaults | kwargs))


def test_committed_held_out_set_is_frozen_and_varied():
    scenarios = load_frozen_scenarios()  # Raises if the committed file drifted.
    assert [s.scenario_id for s in scenarios] == [s.scenario_id for s in frozen_scenarios()]
    families = [s.family for s in scenarios]
    assert {f: families.count(f) for f in set(families)} == {
        "normal": 10,
        "demand_surge": 10,
        "supplier_delay": 10,
    }
    seeds = [s.seed for s in scenarios]
    assert len(set(seeds)) == 30 and not set(seeds) & DEVELOPMENT_SEEDS
    default = Scenario()
    for s in scenarios:
        if s.family == "demand_surge":
            assert s.onset_day in GRID["onset_day"] and s.duration_days in GRID["duration_days"]
            assert s.demand_multiplier in GRID["demand_multiplier"]
        elif s.family == "supplier_delay":
            assert s.onset_day in GRID["onset_day"] and s.delay_days in GRID["delay_days"]
        else:
            assert (s.onset_day, s.demand_multiplier) == (default.onset_day, 2.0)
    surges = {(s.onset_day, s.duration_days, s.demand_multiplier) for s in scenarios[10:20]}
    assert len(surges) > 5  # Genuinely varied, not one setting repeated.


def test_matched_order_and_resume_after_a_crash(tmp_path):
    crashed = FakeRunner(crash_after=5)
    with pytest.raises(KeyboardInterrupt):
        evaluate(tmp_path, crashed)
    # Arms of one scenario replicate run back to back.
    assert crashed.calls[:3] == [
        ("t-0", 0, "fixed"),
        ("t-0", 0, "single_agent"),
        ("t-0", 0, "multi_agent"),
    ]
    resumed = FakeRunner()
    result = evaluate(tmp_path, resumed)
    assert result["status"] == "completed" and result["episodes_done"] == 12
    assert len(resumed.calls) == 7  # Only the episodes without a saved row.
    assert resumed.calls[0] == ("t-0", 1, "multi_agent")
    rows = json.loads((tmp_path / "out" / "results.json").read_text())["runs"]
    assert len(rows) == 12 and rows[0]["evidence"].startswith("runs/t-0-r0-fixed/")


def test_resume_refuses_different_code_or_plan(tmp_path):
    evaluate(tmp_path, FakeRunner(), limit=1)
    # A docs-only commit changes the commit but not the code trees: allowed.
    evaluate(tmp_path, FakeRunner(), limit=1, version=VERSION | {"commit": "def"})
    with pytest.raises(ValueError, match="different plan or code"):
        evaluate(tmp_path, FakeRunner(), version=VERSION | {"source_tree": "s2"})
    with pytest.raises(ValueError, match="different plan or code"):
        evaluate(tmp_path, FakeRunner(), replicates=3)
    with pytest.raises(ValueError, match="commit src/ and config/"):
        evaluate(tmp_path / "other", FakeRunner(), version=VERSION | {"dirty": True})


def test_spend_guard_stops_before_an_agent_episode_could_exceed_the_limit(tmp_path):
    worst = worst_case_cost(DEFAULT_TOKEN_RATES)
    runner = FakeRunner()
    result = evaluate(tmp_path, runner, max_cost_usd=worst * Decimal("1.05"))
    # fixed, then single (estimated cost recorded), then the team would risk the limit.
    assert result["status"] == "spend_limit"
    assert [c[2] for c in runner.calls] == ["fixed", "single_agent"]
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["stopped"] == "spend_limit" and not summary["complete"]


def test_failures_are_recorded_and_excluded_from_pairs(tmp_path):
    runner = FakeRunner(fail={("t-1", "multi_agent")})
    result = evaluate(tmp_path, runner)
    assert result["failed_episodes"] == 2  # Both replicates of t-1 for the team.
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    team = summary["paired"]["multi_agent - fixed"]["profit_28d_usd"]
    assert team["scenarios"] == 1 and team["mean_difference"] == pytest.approx(-10.0)
    single = summary["paired"]["single_agent - fixed"]["profit_28d_usd"]
    assert single["scenarios"] == 2 and single["left_better_in"] == 2
    lost = summary["paired"]["single_agent - fixed"]["lost_units_28d"]
    assert lost["mean_difference"] == 0 and lost["left_better_in"] == 0  # Ties are not wins.
    assert summary["arms"]["multi_agent"]["failed"] == 2
    # Retrying only reruns the failed episodes.
    retry = FakeRunner()
    assert evaluate(tmp_path, retry, retry_failed=True)["failed_episodes"] == 0
    assert retry.calls == [("t-1", 0, "multi_agent"), ("t-1", 1, "multi_agent")]
    assert reanalyse(tmp_path / "out")["complete"]


def test_analysis_averages_replicates_within_scenarios():
    rows = [
        {
            "scenario_id": f"s{s}",
            "family": "normal",
            "controller": arm,
            "status": "completed",
            "profit_28d_usd": base + s + r,
            "fill_rate_28d": 0.9,
            "lost_units_28d": 1,
        }
        for s in range(3)
        for r in range(2)
        for arm, base in (("fixed", 100.0), ("single_agent", 105.0))
    ]
    summary = analyse(rows)
    assert summary["arms"]["fixed"]["profit_28d_usd"]["mean"] == pytest.approx(101.5)
    assert summary["arms"]["fixed"]["profit_28d_usd"]["scenarios"] == 3
    paired = summary["paired"]["single_agent - fixed"]["profit_28d_usd"]
    assert paired["mean_difference"] == pytest.approx(5.0) and paired["ci95"] == [5.0, 5.0]
    low, high = bootstrap_interval([1.0, 2.0, 3.0, 4.0])
    assert 1.0 <= low < 2.5 < high <= 4.0
