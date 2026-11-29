"""Phase 3C exit gate: the fixed workflow completes a persisted 28-day episode through the real
application path, matches the offline harness, and survives worker failure without changing
results. No LLM calls and no privileged controller writes."""

from datetime import date
from pathlib import Path

import pytest
from test_monitoring import ORIGIN, base_history, snapshot

from ecommerce_agent.config import load_config
from ecommerce_agent.controllers import fixed_controller
from ecommerce_agent.controls import DeterministicControl
from ecommerce_agent.episode import EpisodeRunner, run_persisted_episode
from ecommerce_agent.simulation import Initialization, Scenario, Simulator, World

M5 = Path("var/data/m5")


def synthetic(family="normal"):
    snap = snapshot(stock=lambda sku: 4 if sku.endswith(("1", "4")) else 12)
    snap = snap.model_copy(update={"tenant_id": "synthetic-store"})
    world = World(
        Scenario(scenario_id=f"test-{family}", family=family),
        ORIGIN,
        {p.sku: (1.0, 2.0, 1.0, 3.0, 1.0, 2.0, 1.0) for p in snap.products},
        {p.sku: -1.2 for p in snap.products},
    )
    history = base_history([p.sku for p in snap.products], rate=2)
    return Initialization(snap, world), history


def run(postgres_server, tmp_path, controllers=None, family="normal"):
    initial, history = synthetic(family)
    runner = EpisodeRunner(
        initial,
        history,
        load_config(),
        controllers or {"fixed": fixed_controller(history)},
        "fixed",
        server_dsn=postgres_server,
        runtime_dir=tmp_path,
    )
    runner.setup()
    try:
        return runner.run()
    finally:
        runner.teardown()


def offline(family="normal"):
    initial, history = synthetic(family)
    config = load_config()
    engine = Simulator(initial, config)
    control = DeterministicControl(
        "fixed",
        history.__class__(initial.snapshot.tenant_id, history.records, history.source_id),
        config,
    )
    while not engine.complete:
        visible = engine.observe()
        actions = control.decide(visible) if visible.day in config.simulation.review_days else ()
        engine.step(actions, expected_snapshot_version=visible.snapshot_version)
        rows = engine.sales_observations[-len(visible.products) :]
        control.record_completed_sales(rows, date.fromisoformat(rows[0]["date"]))
    return engine.metrics(), control.decisions


@pytest.mark.parametrize("family", ["normal", "demand_surge"])
def test_persisted_episode_matches_offline_fixed_workflow(postgres_server, tmp_path, family):
    report = run(postgres_server, tmp_path, family=family)
    metrics, decisions = offline(family)
    assert report["metrics"] == metrics
    assert [i["review_day"] for i in report["investigations"]] == [1, 4, 7, 10]
    expected = ["PROPOSED" if d["actions"] else "NO_OP" for d in decisions]
    assert [i["state"] for i in report["investigations"]] == expected
    assert report["model_calls"] == 0
    assert report["usage"] == {"tool_calls": 16, "compare_calls": 4}
    advances = [e for e in report["events"] if e["step"] == "advance"]
    assert len(advances) == 28 and advances[-1]["complete"] is True


def test_every_store_change_traces_to_an_approved_proposal_and_receipt(postgres_server, tmp_path):
    report = run(postgres_server, tmp_path)
    proposed = [i for i in report["investigations"] if i["state"] == "PROPOSED"]
    assert proposed, "fixture should produce at least one proposal"
    assert [p["status"] for p in report["proposals"]] == ["EXECUTED"] * len(proposed)
    assert report["receipts"] == len(proposed)
    approvals = [e for e in report["events"] if e["step"] == "approval"]
    assert [a["status"] for a in approvals] == ["APPROVED"] * len(proposed)


def test_worker_crash_mid_review_is_retried_without_changing_results(postgres_server, tmp_path):
    clean = run(postgres_server, tmp_path / "clean")
    initial, history = synthetic()
    fixed, crashed = fixed_controller(history), []

    def flaky(context):
        if context.snapshot.day == 4 and not crashed:
            crashed.append(True)
            context.charge(tool_calls=1)  # Work done before the crash still counts.
            raise RuntimeError("worker died")
        return fixed(context)

    faulty = run(postgres_server, tmp_path / "faulty", {"fixed": flaky})
    assert faulty["metrics"] == clean["metrics"]
    day4 = next(i for i in faulty["investigations"] if i["review_day"] == 4)
    assert day4["attempts"] == 2 and day4["usage"]["tool_calls"] == 5
    assert any(e["step"] == "investigation_retry" for e in faulty["events"])


@pytest.mark.skipif(not (M5 / "manifest.json").exists(), reason="prepared M5 data not present")
@pytest.mark.parametrize("family", ["normal", "demand_surge", "supplier_delay"])
def test_m5_development_episodes_match_offline_harness(tmp_path, family):
    report = run_persisted_episode(
        M5,
        Scenario(scenario_id=f"dev-{family}-001", family=family),
        output=tmp_path,
        check_offline=True,
    )
    assert report["offline_metrics_match"] is True


@pytest.fixture
def persisted_fixture(postgres_server, tmp_path, monkeypatch):
    from ecommerce_agent import episode

    initial, history = synthetic()
    monkeypatch.setattr(episode, "load_history", lambda *args, **kwargs: history)
    monkeypatch.setattr(episode, "initialize_store", lambda *args: initial)
    monkeypatch.setattr(episode, "start_database", lambda: postgres_server)
    monkeypatch.setattr(episode, "EPISODE_RUNTIME", tmp_path / "runtime")
    return episode, initial.world.scenario


def test_evidence_survives_database_teardown(persisted_fixture, tmp_path, monkeypatch):
    import json

    import psycopg

    episode, scenario = persisted_fixture
    secrets = ["gateway-fixture-key", "postgresql://demo:secret@localhost/local", "test-bearer"]
    monkeypatch.setenv("PORTKEY_API_KEY", secrets[0])
    monkeypatch.setenv("PORTKEY_BASE_URL", "https://gateway-fixture.invalid")
    secrets.append("https://gateway-fixture.invalid")
    seed_merchant = episode.seed_merchant

    def capture_token(admin_dsn, tenant):
        from psycopg.conninfo import conninfo_to_dict

        token = seed_merchant(admin_dsn, tenant)
        secrets.extend((token, admin_dsn, conninfo_to_dict(admin_dsn)["password"]))
        return token

    monkeypatch.setattr(episode, "seed_merchant", capture_token)
    from ecommerce_agent import controllers

    def registry(history):
        actual = fixed_controller(history)

        def traced(context):
            context.trace(
                {
                    "kind": "agent_tool",
                    "name": "synthetic_error",
                    "arguments": {"api_key": "fixture-key-by-field", "sku": "SKU"},
                    "content": json.dumps(
                        {
                            "echo": [secret for secret in secrets if secret != "test-bearer"],
                            "auth": "Bearer test-bearer",
                            "connection": "host=localhost dbname=private user=fixture",
                            "config": "password=fixture-password",
                        }
                    ),
                }
            )
            return actual(context)

        return {"fixed": traced}

    monkeypatch.setattr(controllers, "controller_registry", registry)
    report = run_persisted_episode(Path("unused"), scenario, output=tmp_path / "evidence")
    raw = Path(report["report"]).read_text()
    evidence = json.loads(raw)
    with psycopg.connect(episode.start_database()) as conn:
        assert (
            conn.execute(
                "SELECT 1 FROM pg_database WHERE datname=%s", (report["database"],)
            ).fetchone()
            is None
        )
    assert not list(episode.EPISODE_RUNTIME.glob("*.json"))
    assert evidence["schema_version"] == "1.0.0"
    assert evidence["evaluator_only"]["scenario"]["seed"] == scenario.seed
    assert evidence["evaluator_only"]["metrics"] == report["metrics"]
    assert evidence["evaluator_only"]["metric_horizons_days"] == {"core": 14, "extended": 28}
    visible = evidence["controller_evidence"]
    assert {"metrics", "scenario", "checkpoint"}.isdisjoint(visible)
    calls = {row["evidence_id"]: row for row in visible["tools"]}
    for review in visible["investigations"]:
        assert review["explanation"]
        assert review["evidence_ids"]
        for evidence_id in review["evidence_ids"]:
            call = calls[evidence_id]
            assert call["run_id"] == review["run_id"]
            assert call["arguments"] == call["output"]["inputs"]
            assert "result" in call["output"]

    records = evidence["application_records"]
    assert records["proposals"]
    for proposal, approval, receipt in zip(
        records["proposals"], records["approvals"], records["execution_receipts"], strict=True
    ):
        assert proposal["proposal_id"] == approval["proposal_id"] == receipt["proposal_id"]
        assert proposal["payload_hash"] == approval["payload_hash"] == receipt["payload_hash"]
        assert proposal["payload"]["actions"]
        assert receipt["execution_id"]
    for secret in secrets + [
        "session_id",
        "fixture-key-by-field",
        "fixture-password",
        "dbname=private",
    ]:
        assert secret not in raw
    assert "[REDACTED]" in raw


def test_export_failure_preserves_database(persisted_fixture, tmp_path, monkeypatch):
    import psycopg

    episode, scenario = persisted_fixture
    runners = []
    setup = EpisodeRunner.setup

    def capture_runner(runner):
        runners.append(runner)
        setup(runner)

    def fail_export(*args):
        raise OSError("fixture export failure")

    monkeypatch.setattr(EpisodeRunner, "setup", capture_runner)
    monkeypatch.setattr(episode, "write_json", fail_export)
    try:
        with pytest.raises(episode.EpisodeFailure, match=r"evidence export failed.*retained"):
            run_persisted_episode(Path("unused"), scenario, output=tmp_path / "evidence")
        runner = runners[0]
        with psycopg.connect(runner.admin) as conn:
            assert conn.execute("SELECT count(*) FROM app.investigations").fetchone() == (4,)
        assert not list((tmp_path / "evidence").rglob("evidence.json"))
    finally:
        for runner in runners:
            runner.teardown()
