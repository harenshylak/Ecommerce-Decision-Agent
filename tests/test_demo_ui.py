from fastapi.testclient import TestClient
from test_episode import synthetic

from ecommerce_agent.config import load_config
from ecommerce_agent.controllers import fixed_controller
from ecommerce_agent.demo_ui import create_demo_app
from ecommerce_agent.episode import EpisodeRunner


def test_merchant_demo_requires_explicit_approval_and_shows_receipt(postgres_server, tmp_path):
    def runner(arm="fixed"):
        initial, history = synthetic()
        return EpisodeRunner(
            initial,
            history,
            load_config(),
            {"fixed": fixed_controller(history)},
            arm,
            server_dsn=postgres_server,
            runtime_dir=tmp_path,
        )

    headers = {"X-Demo-Action": "merchant-sandbox"}
    with TestClient(create_demo_app(runner), base_url="http://localhost") as client:
        assert "Store overview" in client.get("/").text
        assert client.get("/assets/dashboard.js").is_success
        assert client.post("/demo/review").status_code == 403

        def state(method, path, **kwargs):
            response = client.request(method, f"/demo/{path}", headers=headers, **kwargs)
            assert response.is_success, response.text
            return response.json()

        initial = state("GET", "state")
        assert initial["snapshot"]["day"] == 1
        assert initial["arm"] == "fixed" and initial["arms"]["fixed"]
        assert initial["review"]["state"] == "QUEUED"

        proposed = state("POST", "review")
        proposal = proposed["proposal"]
        assert proposal["status"] == "PENDING" and proposal["execution"] is None
        assert proposed["review"]["outcome"]["usage"]["tool_calls"] == 4
        assert "model_calls" not in proposed["review"]["outcome"]["usage"]
        assert proposed["review"]["tools"][-1]["result"]["feasible"]
        assert proposed["review"]["steps"] == []  # The fixed workflow has no agent turns.
        assert state("POST", "execute")["proposal"]["execution"] is None
        assert (
            client.post(
                "/demo/advance",
                headers=headers,
                json={"snapshot_version": proposed["snapshot"]["snapshot_version"]},
            ).status_code
            == 409
        )

        ref = proposal["proposal_id"]
        bad_decision = client.post(
            f"/demo/proposals/{ref}/approve", headers=headers, json={"payload_hash": "0" * 64}
        )
        assert bad_decision.status_code == 409
        approved = state(
            "POST", f"proposals/{ref}/approve", json={"payload_hash": proposal["payload_hash"]}
        )
        assert approved["proposal"]["status"] == "APPROVED"
        assert approved["snapshot"] == proposed["snapshot"]
        executed = state("POST", "execute")
        receipt = executed["proposal"]["execution"]
        assert receipt["proposal_id"] == ref
        assert receipt["payload_hash"] == proposal["payload_hash"]
        assert executed["snapshot"]["snapshot_version"] > proposed["snapshot"]["snapshot_version"]
        assert state("POST", "execute")["proposal"]["execution"] == receipt

        advanced = state(
            "POST", "advance", json={"snapshot_version": executed["snapshot"]["snapshot_version"]}
        )
        assert advanced["snapshot"]["day"] == 2
        assert advanced["proposal"]["execution"] == receipt

        reset = state("POST", "reset")
        assert reset["snapshot"] == initial["snapshot"]
        assert reset["review"]["state"] == "QUEUED" and reset["proposal"] is None

        rejected = state("POST", "review")["proposal"]
        decided = state(
            "POST",
            f"proposals/{rejected['proposal_id']}/reject",
            json={"payload_hash": rejected["payload_hash"]},
        )
        assert decided["proposal"]["status"] == "REJECTED"
        assert state("POST", "execute")["proposal"]["execution"] is None
        unknown = client.post("/demo/reset", headers=headers, json={"arm": "oracle"})
        assert unknown.status_code == 404
    assert not list(tmp_path.glob("*.json"))


def test_agent_arms_need_the_gateway_key(postgres_server, tmp_path, monkeypatch):
    monkeypatch.delenv("PORTKEY_API_KEY", raising=False)

    def runner(arm="fixed"):
        initial, history = synthetic()
        return EpisodeRunner(
            initial,
            history,
            load_config(),
            {"fixed": fixed_controller(history)},
            arm,
            server_dsn=postgres_server,
            runtime_dir=tmp_path,
        )

    headers = {"X-Demo-Action": "merchant-sandbox"}
    with TestClient(create_demo_app(runner), base_url="http://localhost") as client:
        state = client.get("/demo/state", headers=headers).json()
        assert state["arms"] == {"fixed": True, "single_agent": False, "multi_agent": False}
        blocked = client.post("/demo/reset", headers=headers, json={"arm": "single_agent"})
        assert blocked.status_code == 503 and "PORTKEY_API_KEY" in blocked.json()["detail"]
        assert client.get("/demo/state", headers=headers).json()["arm"] == "fixed"


def test_single_agent_arm_shows_its_activity_and_usage(postgres_server, tmp_path, monkeypatch):
    from test_agent import ORDER, Script, call, reply

    from ecommerce_agent.agent import single_agent_controller

    monkeypatch.setenv("PORTKEY_API_KEY", "test-only")
    script = Script(
        reply(call("forecast_demand", skus=[ORDER["sku"]]), call("no_such_tool")),
        reply(
            call("submit_decision", decision="proposal", explanation="Low cover.", actions=[ORDER])
        ),
    )

    def runner(arm="fixed"):
        initial, history = synthetic()
        controllers = {
            "fixed": fixed_controller(history),
            "single_agent": single_agent_controller(history, script),
        }
        return EpisodeRunner(
            initial,
            history,
            load_config(),
            controllers,
            arm,
            server_dsn=postgres_server,
            runtime_dir=tmp_path,
        )

    headers = {"X-Demo-Action": "merchant-sandbox"}
    with TestClient(create_demo_app(runner), base_url="http://localhost") as client:
        switched = client.post("/demo/reset", headers=headers, json={"arm": "single_agent"})
        assert switched.is_success and switched.json()["arm"] == "single_agent"
        review = client.post("/demo/review", headers=headers).json()["review"]
        assert review["state"] == "PROPOSED"
        assert [s["name"] for s in review["steps"]] == [
            "forecast_demand",
            "no_such_tool",
            "submit_decision",
        ]
        assert "unknown tool" in review["steps"][1]["error"]
        assert review["usage"]["model_calls"] == 2
        assert {t["tool"] for t in review["tools"]} >= {"forecast_demand", "validate_plan"}
        # Reset without a body keeps the chosen arm.
        assert client.post("/demo/reset", headers=headers).json()["arm"] == "single_agent"
