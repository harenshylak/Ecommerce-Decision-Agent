"""Loopback-only merchant demo over an isolated, fixed-controller sandbox."""

import argparse
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ecommerce_agent.api import AdvanceRequest, DecisionRequest
from ecommerce_agent.config import load_config
from ecommerce_agent.controllers import fixed_controller
from ecommerce_agent.episode import EpisodeRunner
from ecommerce_agent.forecasting import load_history
from ecommerce_agent.monitoring import Monitor
from ecommerce_agent.persistence import ServiceError
from ecommerce_agent.scheduling import InvestigationWorker, Scheduler
from ecommerce_agent.simulation import Scenario, initialize_store
from ecommerce_agent.workers import Worker

ASSETS = Path(__file__).with_name("demo_assets")


def demo_runner(data_dir: Path) -> EpisodeRunner:
    config = load_config()
    config = config.model_copy(
        update={
            "simulation": config.simulation.model_copy(
                update={"initial_inventory_days_min": 1, "initial_inventory_days_max": 1}
            )
        }
    )
    initial = initialize_store(data_dir, Scenario(scenario_id="merchant-demo"), config)
    history = load_history(data_dir, tenant_id=initial.snapshot.tenant_id)
    return EpisodeRunner(
        initial,
        history,
        config,
        {"fixed": fixed_controller(history)},
        "fixed",
        runtime_dir=Path("var/runtime/merchant-demo"),
    )


class MerchantDemo:
    def __init__(self, runner: EpisodeRunner):
        self.runner = runner
        self.tenant = runner.tenant
        self.run_id = None
        self.complete = False

    def open(self):
        self.runner.setup()
        self.observe()

    def observe(self):
        r = self.runner
        Monitor(r.services["monitor_0"], self.tenant, r.base_history).run_pending()
        if not self.complete:
            scheduled = Scheduler(r.services["scheduler_0"], self.tenant).run_once()
            if "run_id" in scheduled:
                self.run_id = scheduled["run_id"]

    def state(self):
        r = self.runner
        store = r.api.get_store(r.token, self.tenant)
        alerts = r.api.list_alerts(r.token, self.tenant, "OPEN")["alerts"]
        review = proposal = None
        if self.run_id:
            investigation = r.api.get_investigation(r.token, self.tenant, self.run_id)
            review = {
                key: investigation[key]
                for key in ("run_id", "review_day", "state", "outcome", "last_error")
            }
            review["tools"] = [
                record["data"]["response"]
                for record in investigation["records"]
                if record["data"].get("kind") == "tool"
            ]
            if investigation["proposals"]:
                ref = investigation["proposals"][0]
                proposal = r.api.get_proposal(r.token, self.tenant, ref["proposal_id"])
        return store | {
            "alerts": alerts,
            "review": review,
            "proposal": proposal,
            "complete": self.complete,
            "review_days": r.config.simulation.review_days,
            "total_days": r.config.simulation.episode_days + r.config.simulation.continuation_days,
        }

    def run_review(self):
        r = self.runner
        InvestigationWorker(r.services["agent_0"], self.tenant, r.controllers).run_once()

    def decide(self, proposal_id: UUID, body: DecisionRequest, approve: bool):
        r = self.runner
        r.api.decide(
            r.token,
            self.tenant,
            proposal_id,
            body.payload_hash,
            f"demo-{proposal_id}-{approve}",
            approve=approve,
        )

    def execute(self):
        Worker(self.runner.services["executor_0"], self.tenant).run_once()

    def advance(self, body: AdvanceRequest):
        r = self.runner
        if self.complete:
            raise ServiceError("episode_finished", "The sandbox episode has finished.")
        proposal = self.state()["proposal"]
        if proposal and proposal["status"] in {"PENDING", "APPROVED"}:
            raise ServiceError(
                "proposal_pending", "Finish the proposal decision and execution before advancing."
            )
        r.api.request_advance(
            r.token,
            self.tenant,
            body.snapshot_version,
            f"demo-advance-{body.snapshot_version}",
        )
        result = Worker(r.services["simulator_0"], self.tenant, "simulator").run_once()
        if result:
            self.complete = result["episode_complete"]
            self.observe()


def create_demo_app(factory: Callable[[], EpisodeRunner]) -> FastAPI:
    lock = Lock()
    current: MerchantDemo

    def new_store():
        demo = MerchantDemo(factory())
        try:
            demo.open()
        except Exception:
            if hasattr(demo.runner, "services"):
                demo.runner.teardown()
            raise
        return demo

    @asynccontextmanager
    async def lifespan(_app):
        nonlocal current
        current = new_store()
        try:
            yield
        finally:
            current.runner.teardown()

    app = FastAPI(title="Merchant sandbox demo", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.mount("/assets", StaticFiles(directory=ASSETS), name="demo-assets")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(ASSETS / "index.html")

    @app.exception_handler(ServiceError)
    async def service_error(_request: Request, error: ServiceError):
        return JSONResponse({"detail": error.message}, status_code=error.status)

    @app.exception_handler(psycopg.Error)
    async def database_error(_request: Request, _error: psycopg.Error):
        return JSONResponse(
            {"detail": "The local sandbox database is unavailable."}, status_code=503
        )

    def same_origin(action: str = Header(default="", alias="X-Demo-Action")):
        # Local browser requests use a custom header. Cross-origin sites cannot send it
        # without a successful CORS preflight, which this application does not support.
        if action != "merchant-sandbox":
            raise ServiceError("local_only", "Use the local merchant dashboard.", 403)

    def respond(operation=None):
        with lock:
            if operation:
                operation()
            return current.state()

    @app.get("/demo/state", dependencies=[Depends(same_origin)])
    def read_state():
        return respond()

    actions = APIRouter(prefix="/demo", dependencies=[Depends(same_origin)])

    @actions.post("/review")
    def review():
        return respond(lambda: current.run_review())

    @actions.post("/proposals/{proposal_id}/{decision}")
    def decide(proposal_id: UUID, decision: str, body: DecisionRequest):
        if decision not in {"approve", "reject"}:
            raise ServiceError("unknown_decision", "Unknown proposal decision.", 404)
        return respond(lambda: current.decide(proposal_id, body, decision == "approve"))

    @actions.post("/execute")
    def execute():
        return respond(lambda: current.execute())

    @actions.post("/advance")
    def advance(body: AdvanceRequest):
        return respond(lambda: current.advance(body))

    @actions.post("/reset")
    def reset():
        nonlocal current
        with lock:
            previous = current
            current = new_store()
            previous.runner.teardown()
            return current.state()

    app.include_router(actions)
    return app


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("var/data/m5"))
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    if not (args.data_dir / "manifest.json").is_file():
        parser.error("prepared M5 data is missing. Run make data first.")
    uvicorn.run(
        create_demo_app(lambda: demo_runner(args.data_dir)), host="127.0.0.1", port=args.port
    )


if __name__ == "__main__":
    main()
