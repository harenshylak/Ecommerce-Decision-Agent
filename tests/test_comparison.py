import csv
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from ecommerce_agent import comparison
from ecommerce_agent.budget import TokenRates
from ecommerce_agent.config import load_config
from ecommerce_agent.episode import EpisodeFailure
from ecommerce_agent.episode_evidence import write_json


def test_default_dry_run_plans_nine_episodes_without_running_them(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("dry-run called the episode runner")

    monkeypatch.setattr(comparison, "run_persisted_episode", unexpected)
    config = load_config()
    output = tmp_path / "comparisons"
    first, second = [
        comparison.compare_episodes(tmp_path / "missing-data", output, config=config, dry_run=True)
        for _ in range(2)
    ]
    assert first["output"] != second["output"]
    plan = json.loads(Path(first["plan"]).read_text())
    assert len(plan["runs"]) == 9
    assert len({row["run_directory"] for row in plan["runs"]}) == 9
    assert {row["scenario"]["family"] for row in plan["runs"]} == set(comparison.FAMILIES)
    assert {row["controller"] for row in plan["runs"]} == set(comparison.CONTROLLERS)
    assert set(Path(first["output"]).iterdir()) == {Path(first["plan"])}
    limits = plan["effective_controller_limits"]
    assert limits["multi_agent"]["max_output_tokens"] == 5000
    assert limits["single_agent"]["max_output_tokens"] == 3000
    assert limits["fixed"]["max_model_calls"] == 0
    assert limits["single_agent"]["worker_wall_seconds_per_attempt"] == 90


def report_fixture():
    return {
        "usage": {"input_tokens": 1400, "output_tokens": 250, "model_calls": 1, "tool_calls": 4},
        "model_calls": 1,
        "model_usage": [
            {
                "usage_reported": True,
                "usage": {"input_tokens": 1000, "output_tokens": 250, "reasoning_tokens": 200},
            }
        ],
        "elapsed_seconds": 2,
        "investigations": [{"state": "PROPOSED"}, {"state": "NO_OP"}, {"state": "ESCALATED"}],
        "proposals": [{"status": "EXECUTED"}],
        "metrics": {
            "core": {"operating_profit_millicents": 40000, "fill_rate": 0.9, "lost_units": 1},
            "extended": {
                "operating_profit_millicents": -123456,
                "fill_rate": 0.75,
                "lost_units": 8,
            },
        },
    }


def test_comparison_matches_all_inputs_and_retains_failures(tmp_path, monkeypatch):
    calls = []

    def scripted(data, scenario, controller, *, output, config):
        calls.append((data, scenario, controller, output, config))
        if scenario.family == "normal" and controller == "single_agent":
            raise EpisodeFailure("evidence export", "OSError", "ec_ep_fixture")
        output.mkdir(parents=True)
        evidence = output / "evidence.json"
        write_json(evidence, {})
        report = report_fixture()
        if scenario.family == "supplier_delay" and controller == "single_agent":
            report["investigations"].append({"state": "TIMED_OUT"})
        return report | {"report": str(evidence)}

    monkeypatch.setattr(comparison, "run_persisted_episode", scripted)
    data, config = tmp_path / "data", load_config()
    rates = TokenRates(Decimal("2"), Decimal("4"))
    result = comparison.compare_episodes(
        data,
        tmp_path,
        config=config,
        seeds=(12, 20),
        replicates=2,
        controllers=("fixed", "single_agent"),
        rates=rates,
    )
    assert result["status"] == "failed"
    assert result["failed_episodes"] == 8
    groups = defaultdict(list)
    for directory, scenario, controller, _output, settings in calls:
        assert directory == data and settings is config
        groups[scenario.family, scenario.seed, scenario.replicate].append((scenario, controller))
    assert len(groups) == 12
    assert len({call[3] for call in calls}) == len(calls) == 24
    for (first, fixed), (second, single) in groups.values():
        assert first is second
        assert (fixed, single) == ("fixed", "single_agent")

    results = json.loads(Path(result["results_json"]).read_text())
    assert results["model_rates_usd_per_million_tokens"] == {
        "input_per_million_usd": "2",
        "output_per_million_usd": "4",
    }
    rows = results["runs"]
    good = next(row for row in rows if row["status"] == "completed")
    assert good["profit_28d_usd"] == -1.23456
    assert good["fill_rate_28d"] == 0.75
    assert good["lost_units_28d"] == 8
    assert good["estimated_model_cost_usd"] == 0.003
    assert good["input_tokens"] == 1400
    assert good["proposals"] == good["no_ops"] == good["escalations"] == 1
    failed = next(row for row in rows if row.get("database"))
    assert failed["status"] == "failed" and failed["database"] == "ec_ep_fixture"
    assert failed["estimated_model_cost_usd"] is failed["input_tokens"] is None
    timed_out = next(row for row in rows if row["status"] == "failed" and row.get("evidence"))
    assert timed_out["failures"] == 1 and timed_out["fill_rate_28d"] is None
    with Path(result["results_csv"]).open(newline="") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == list(comparison.FIELDS)
        csv_rows = list(reader)
    assert len(csv_rows) == len(rows)
    assert all(not row["profit_28d_usd"] for row in csv_rows if row["status"] == "failed")


def test_cost_is_missing_without_rates_or_complete_provider_usage():
    report = report_fixture()
    amount, reason = comparison.model_cost(report, None)
    assert amount is None and "rates" in reason
    rates = TokenRates(Decimal("2"), Decimal("4"))
    for usage in ([], [report["model_usage"][0] | {"usage_reported": False}]):
        amount, reason = comparison.model_cost(report | {"model_usage": usage}, rates)
        assert amount is None and "provider token counts" in reason
