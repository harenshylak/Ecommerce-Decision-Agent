from fastapi.testclient import TestClient
from test_episode import synthetic

from ecommerce_agent.config import load_config
from ecommerce_agent.controllers import fixed_controller
from ecommerce_agent.demo_ui import create_demo_app
from ecommerce_agent.episode import EpisodeRunner


def test_merchant_demo_requires_explicit_approval_and_shows_receipt(postgres_server, tmp_path):
    def runner():
        initial, history = synthetic()
        return EpisodeRunner(
            initial,
            history,
            load_config(),
            {"fixed": fixed_controller(history)},
            "fixed",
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
        assert initial["review"]["state"] == "QUEUED"

        proposed = state("POST", "review")
        proposal = proposed["proposal"]
        assert proposal["status"] == "PENDING" and proposal["execution"] is None
        assert proposed["review"]["outcome"]["usage"]["tool_calls"] == 4
        assert "model_calls" not in proposed["review"]["outcome"]["usage"]
        assert proposed["review"]["tools"][-1]["result"]["feasible"]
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
    assert not list(tmp_path.glob("*.json"))
