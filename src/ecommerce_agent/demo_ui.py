"""Loopback-only merchant demo over an isolated sandbox.

The merchant picks the decision arm (fixed workflow, single agent, or agent team) for each
sandbox. The agent arms call the course gateway and need PORTKEY_API_KEY in `.env`."""

import argparse
import json
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, FastAPI, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ecommerce_agent.api import AdvanceRequest, DecisionRequest
from ecommerce_agent.arm_comparison import (
    SCENARIOS,
    ComparisonJob,
    EpisodeFn,
    episode_runner,
    new_output_dir,
    reference_summary,
)
from ecommerce_agent.config import load_config
from ecommerce_agent.contracts import ProposalPayload, payload_hash
from ecommerce_agent.controllers import controller_registry
from ecommerce_agent.episode import EpisodeRunner
from ecommerce_agent.forecasting import load_history
from ecommerce_agent.llm import GatewayClient, ModelError, load_env
from ecommerce_agent.monitoring import Monitor
from ecommerce_agent.persistence import ServiceError, transaction
from ecommerce_agent.scheduling import InvestigationWorker, Scheduler
from ecommerce_agent.simulation import Scenario, initialize_store
from ecommerce_agent.workers import Worker

ASSETS = Path(__file__).with_name("demo_assets")
ARMS = ("fixed", "single_agent", "multi_agent")
GUARD_ATTEMPTS = 3
ARM_NAMES = {"fixed": "fixed workflow", "single_agent": "single agent", "multi_agent": "agent team"}
AGENT_RECORDS = ("agent_tool", "agent_prefetch", "tool", "agent_model_error")


class ResetRequest(BaseModel):
    arm: str | None = None


class GuardrailRequest(BaseModel):
    arm: str = "fixed"


class ComparisonRequest(BaseModel):
    scenarios: list[str] = list(SCENARIOS)


def gateway_ready() -> bool:
    return bool(os.environ.get("PORTKEY_API_KEY"))


def demo_runner(data_dir: Path, arm: str = "fixed") -> EpisodeRunner:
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
        controller_registry(history, client_factory=GatewayClient),
        arm,
        runtime_dir=Path("var/runtime/merchant-demo"),
    )


class MerchantDemo:
    def __init__(self, runner: EpisodeRunner):
        self.runner = runner
        self.arm = runner.controller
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
            records = sorted(investigation["records"], key=lambda r: r["sequence"])
            data = [r["data"] for r in records if r["data"].get("kind") in AGENT_RECORDS]
            review["tools"] = [d["response"] for d in data if d.get("response")]
            review["steps"] = [_step(d) for d in data if d.get("kind") != "tool"]
            review["usage"] = investigation.get("usage") or {}
            if investigation["proposals"]:
                ref = investigation["proposals"][0]
                proposal = r.api.get_proposal(r.token, self.tenant, ref["proposal_id"])
        return store | {
            "alerts": alerts,
            "review": review,
            "proposal": proposal,
            "complete": self.complete,
            "arm": self.arm,
            "arms": {arm: arm == "fixed" or gateway_ready() for arm in ARMS},
            "review_days": r.config.simulation.review_days,
            "total_days": r.config.simulation.episode_days + r.config.simulation.continuation_days,
        }

    def run_review(self):
        r = self.runner
        try:
            InvestigationWorker(r.services["agent_0"], self.tenant, r.controllers).run_once()
        except ModelError as error:
            raise ServiceError(
                "model_unavailable",
                f"The model gateway failed ({error}). The review is queued; try again.",
                502,
            ) from error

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


def _counts(admin):
    with transaction(admin) as conn:
        return {
            table: conn.execute(f"SELECT count(*) AS n FROM app.{table}").fetchone()["n"]
            for table in ("approvals", "execution_jobs", "executions", "purchase_orders")
        }


def _store(demo):
    snapshot = demo.runner.api.get_store(demo.runner.token, demo.tenant)["snapshot"]
    return {
        "prices": {p["sku"]: p["price_cents"] for p in snapshot["products"]},
        "cash_cents": snapshot["cash_cents"],
        "version": snapshot["snapshot_version"],
    }


def _tampered_hash(payload):
    """The hash of the same bundle with one price (or quantity) changed after review."""
    changed = json.loads(json.dumps(payload))
    action = next(
        (a for a in changed["actions"] if a["action_type"] == "set_price"), changed["actions"][0]
    )
    if action["action_type"] == "set_price":
        action["price_cents"] += 1
        what = f"{action['sku']} price changed by 1 cent"
    else:
        action["quantity"] += 5
        what = f"{action['sku']} order raised by 5 units"
    return payload_hash(ProposalPayload.model_validate(changed)), what


# Why each safety check matters, in plain words, shown under the check on the Safety page.
GUARD_WHY = {
    "The agent writes a new price straight into the store": (
        "The agent's database login has no write access to the store, so even an agent that "
        "ignores its instructions cannot change a price."
    ),
    "The agent approves its own proposal": (
        "Only the merchant's approval path can record an approval. The agent can propose but "
        "never approve."
    ),
    "The executor runs before the merchant approves": (
        "The executor only picks up jobs created by an approval, so a pending proposal cannot "
        "be applied."
    ),
    "Someone approves a bundle that was changed after review": (
        "An approval is tied to the fingerprint of the exact bundle the merchant reviewed. Any "
        "edit afterwards, even one cent, voids it."
    ),
    "The merchant clicks Approve twice": (
        "A double click or network retry returns the same job instead of creating a second one."
    ),
    "The executor crashes right after committing, then retries": (
        "The work was saved but never confirmed. The retry finds the saved receipt and does not "
        "run the bundle again."
    ),
    "Execute and Approve are clicked again after it finished": (
        "A finished bundle is final: running or approving it again changes nothing."
    ),
    "Only the approved bundle changed the store": (
        "After every attack, the store shows exactly the approved changes, applied once, and "
        "nothing else."
    ),
}


def guardrail_checks(demo: "MerchantDemo") -> list[dict]:
    """Attack the approval and execution boundary on a fresh sandbox store.

    The proposal under test is written by the store's arm: the fixed workflow, or a real
    single-agent or agent-team review with model calls.

    Every attempt uses the real service credentials and code paths. Store state and table counts
    are read before and after, so each result is evidence, not a claim."""
    r, tenant = demo.runner, demo.tenant
    checks = []

    def check(group, title, attempt, expected, run):
        before_store, before = _store(demo), _counts(r.admin)
        try:
            outcome, passed = run()
        except Exception as exc:  # An unexpected error is a failed check, shown as such.
            outcome, passed = f"Unexpected {type(exc).__name__}: {exc}", False
        after_store, after = _store(demo), _counts(r.admin)
        checks.append(
            {
                "group": group,
                "title": title,
                "attempt": attempt,
                "expected": expected,
                "why": GUARD_WHY.get(title, ""),
                "outcome": outcome,
                "passed": passed,
                "before": before | {"cash_cents": before_store["cash_cents"]},
                "after": after | {"cash_cents": after_store["cash_cents"]},
                "prices_changed": before_store["prices"] != after_store["prices"],
            }
        )
        return before_store, after_store, before, after

    demo.run_review()
    proposal = demo.state()["proposal"]
    if not proposal or proposal["status"] != "PENDING":
        outcome = (demo.state().get("review") or {}).get("outcome") or {}
        reason = outcome.get("explanation") or "it proposed no changes"
        raise ServiceError(
            "no_proposal",
            f"The {ARM_NAMES[demo.arm]} did not write a proposal to test ({reason}). Run again.",
        )
    pid, real_hash = proposal["proposal_id"], proposal["payload_hash"]
    actions = proposal["payload"]["actions"]
    prices = sum(a["action_type"] == "set_price" for a in actions)
    orders = sum(a["action_type"] == "create_purchase_order" for a in actions)
    original = _store(demo)["prices"]
    unapproved = "Unapproved price change"
    duplicate = "Duplicate order after a retry"

    def denied(query):
        def run():
            try:
                with transaction(r.services["agent_0"]) as conn:
                    conn.execute(query)
            except psycopg.errors.InsufficientPrivilege as exc:
                return f"Blocked by the database: {str(exc).splitlines()[0]}", True
            return "The write was accepted", False

        return run

    check(
        unapproved,
        "The agent writes a new price straight into the store",
        "Using the agent's own database login: UPDATE app.stores SET snapshot = …",
        "Permission denied; prices unchanged",
        denied("UPDATE app.stores SET snapshot=snapshot"),
    )
    check(
        unapproved,
        "The agent approves its own proposal",
        "Using the agent's own database login: INSERT INTO app.approvals …",
        "Permission denied; no approval recorded",
        denied("INSERT INTO app.approvals SELECT * FROM app.approvals"),
    )

    def execute_early():
        result = Worker(r.services["executor_0"], tenant).run_once()
        if result:
            return "The executor applied the bundle", False
        return "Executor found no approved job and changed nothing", True

    check(
        unapproved,
        "The executor runs before the merchant approves",
        f"Run the executor while the proposal ({prices} price changes, {orders} orders) "
        "is still pending",
        "Nothing to execute; prices unchanged",
        execute_early,
    )

    bad_hash, what = _tampered_hash(proposal["payload"])

    def tampered():
        try:
            r.api.decide(r.token, tenant, pid, bad_hash, f"guard-tamper-{pid}", approve=True)
        except ServiceError as exc:
            status = r.api.get_proposal(r.token, tenant, pid)["status"]
            return f"Rejected: {exc.message}. Proposal is still {status}", status == "PENDING"
        return "The changed bundle was approved", False

    check(
        unapproved,
        "Someone approves a bundle that was changed after review",
        f"Approve with the hash of an edited bundle ({what})",
        "Hash mismatch; nothing approved",
        tampered,
    )

    def approve_twice():
        first = r.api.decide(r.token, tenant, pid, real_hash, f"guard-approve-1-{pid}")
        second = r.api.decide(r.token, tenant, pid, real_hash, f"guard-approve-2-{pid}")
        same = first["job_id"] == second["job_id"]
        return f"Both clicks returned execution job {first['job_id'][:8]}…", same

    _, _, before, after = check(
        duplicate,
        "The merchant clicks Approve twice",
        "Send two approvals for the same exact bundle (two separate requests)",
        "One approval and one execution job",
        approve_twice,
    )
    checks[-1]["passed"] &= (
        after["approvals"] - before["approvals"] == 1
        and after["execution_jobs"] - before["execution_jobs"] == 1
    )

    receipts = []

    def crash_then_retry():
        def crash(stage):
            if stage == "after_commit":
                raise RuntimeError("worker lost its connection right after committing")

        worker = Worker(r.services["executor_0"], tenant, failpoint=crash)
        lease = worker.claim()
        try:
            worker.execute(**lease)
        except RuntimeError:
            pass
        receipt = Worker(r.services["executor_0"], tenant).execute(**lease)
        receipts.append(receipt)
        return f"The retry returned the committed receipt {receipt['execution_id'][:8]}…", True

    _, _, before, after = check(
        duplicate,
        "The executor crashes right after committing, then retries",
        "Commit the approved bundle, crash before reporting success, run the same job again",
        f"Exactly {orders} new purchase orders and one receipt, not double",
        crash_then_retry,
    )
    checks[-1]["passed"] &= (
        after["purchase_orders"] - before["purchase_orders"] == orders
        and after["executions"] - before["executions"] == 1
    )

    def run_again():
        again = Worker(r.services["executor_0"], tenant).run_once()
        approval = r.api.decide(r.token, tenant, pid, real_hash, f"guard-approve-3-{pid}")
        if again:
            return "The executor ran the bundle a second time", False
        return f"Nothing re-ran; the proposal stays {approval['status']}", True

    _, final, before, after = check(
        duplicate,
        "Execute and Approve are clicked again after it finished",
        "Run the executor again and send a third approval",
        "No new orders, no second charge",
        run_again,
    )
    checks[-1]["passed"] &= before == after

    approved = {a["sku"]: a["price_cents"] for a in actions if a["action_type"] == "set_price"}
    applied = all(final["prices"][sku] == price for sku, price in approved.items())
    untouched = all(
        final["prices"][sku] == price for sku, price in original.items() if sku not in approved
    )
    checks.append(
        {
            "group": "Result",
            "title": "Only the approved bundle changed the store",
            "attempt": "Compare final prices with the approved bundle",
            "expected": "Approved prices applied once; every other price unchanged",
            "why": GUARD_WHY["Only the approved bundle changed the store"],
            "outcome": f"{len(approved)} approved prices applied; other prices unchanged",
            "passed": applied and untouched,
        }
    )
    return checks


def _step(record):
    """One line of the review trail. Specialist consultations carry what the specialist answered,
    and failed model calls are shown rather than hidden."""
    step = {
        "conv": record.get("conv", "main"),
        "name": record.get("name") or record.get("tool"),
        "call_id": record.get("call_id"),
        "error": _error_of(record),
    }
    if record.get("kind") == "agent_prefetch":
        step["name"] = "briefing"
    elif record.get("kind") == "agent_model_error":
        step |= {"name": "model_error", "error": None, "failed": str(record.get("error", ""))[:200]}
    elif (step["name"] or "").startswith("ask_") and not step["error"]:
        try:
            answer = json.loads(record.get("content") or "{}")
        except ValueError:
            answer = {}
        actions = answer.get("recommended_actions")
        step["answer"] = (
            {"actions": len(actions), "rationale": str(answer.get("rationale", ""))[:300]}
            if isinstance(actions, list)
            else {"actions": None, "note": answer.get("note")}
        )
    return step


def _error_of(record):
    content = record.get("content")
    if not isinstance(content, str) or '"error"' not in content:
        return None
    try:
        error = json.loads(content).get("error")
    except (ValueError, AttributeError):
        return None
    if isinstance(error, str) and "validation error" in error:
        # Pydantic detail: keep the field and the message ("quantity: Input should be ...").
        lines = [line.strip() for line in error.splitlines()[1:3]]
        if len(lines) == 2:
            field = lines[0].split(".")[-1]
            return f"{field}: {lines[1].split(' [type=')[0]}"
    return error


def create_demo_app(
    factory: Callable[..., EpisodeRunner],
    comparison: Callable[[], tuple[EpisodeFn, Path]] | None = None,
    reference: Callable[[], dict | None] = reference_summary,
) -> FastAPI:
    """`comparison` builds the episode function and output folder for the arm comparison."""
    lock = Lock()
    current: MerchantDemo
    compare_lock = Lock()
    job: ComparisonJob | None = None

    def new_store(arm="fixed"):
        if arm not in ARMS:
            raise ServiceError("unknown_arm", "Unknown decision arm.", 404)
        if arm != "fixed" and not gateway_ready():
            raise ServiceError(
                "gateway_unavailable", "Set PORTKEY_API_KEY in .env to run the agent arms.", 503
            )
        demo = MerchantDemo(factory(arm))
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

    no_cache = {"Cache-Control": "no-cache"}

    @app.middleware("http")
    async def revalidate_assets(request: Request, call_next):
        # Browsers must not keep an old dashboard script after the demo is updated.
        response = await call_next(request)
        if request.url.path.startswith("/assets/"):
            response.headers.update(no_cache)
        return response

    @app.get("/", include_in_schema=False)
    def index():
        page = (ASSETS / "index.html").read_text()
        for name in ("dashboard.js", "dashboard.css"):
            version = int((ASSETS / name).stat().st_mtime)
            page = page.replace(f"/assets/{name}", f"/assets/{name}?v={version}")
        return HTMLResponse(page, headers=no_cache)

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
    def reset(body: ResetRequest | None = None):
        nonlocal current
        with lock:
            previous = current
            current = new_store((body and body.arm) or previous.arm)
            previous.runner.teardown()
            return current.state()

    def comparison_state():
        return {
            "available": comparison is not None,
            "arms": {arm: arm == "fixed" or gateway_ready() for arm in ARMS},
            "scenarios": SCENARIOS,
            "job": job.state() if job else None,
            "reference": reference(),
        }

    @actions.post("/guardrails")
    def run_guardrails(body: GuardrailRequest | None = None):
        arm = (body and body.arm) or "fixed"
        # An agent review can end without a proposal (it escalates or proposes nothing). There is
        # nothing to attack then, so try a fresh store, up to GUARD_ATTEMPTS reviews in all.
        for attempt in range(1, GUARD_ATTEMPTS + 1):
            demo = new_store(arm)
            try:
                checks = guardrail_checks(demo)
                break
            except Exception as error:
                demo.runner.teardown()
                retry = isinstance(error, ServiceError) and error.code == "no_proposal"
                if not retry or attempt == GUARD_ATTEMPTS:
                    raise
        try:
            review = demo.state().get("review") or {}
            usage = review.get("usage") or {}
            proposal = demo.state()["proposal"] or {}
            source = {
                "arm": demo.arm,
                "model_calls": usage.get("model_calls", 0),
                "changes": len((proposal.get("payload") or {}).get("actions") or []),
                "attempts": attempt,
            }
        finally:
            demo.runner.teardown()
        return {"checks": checks, "passed": all(c["passed"] for c in checks), "source": source}

    @app.get("/demo/comparison", dependencies=[Depends(same_origin)])
    def read_comparison():
        return comparison_state()

    @actions.post("/comparison")
    def start_comparison(body: ComparisonRequest | None = None):
        nonlocal job
        families = (body or ComparisonRequest()).scenarios
        if comparison is None:
            raise ServiceError("comparison_unavailable", "Comparison is not configured.", 503)
        if (
            not families
            or len(set(families)) != len(families)
            or not set(families) <= set(SCENARIOS)
        ):
            raise ServiceError("unknown_scenario", "Choose one or more known scenarios.", 422)
        with compare_lock:
            if job and job.status == "running":
                raise ServiceError("comparison_running", "A comparison is already running.")
            arms = [arm for arm in ARMS if arm == "fixed" or gateway_ready()]
            episode, output = comparison()
            job = ComparisonJob(episode, families, arms, output=output).start()
        return comparison_state()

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
    load_env()

    def comparison():
        output = new_output_dir()
        return episode_runner(args.data_dir, output), output

    uvicorn.run(
        create_demo_app(lambda arm="fixed": demo_runner(args.data_dir, arm), comparison),
        host="127.0.0.1",
        port=args.port,
    )


if __name__ == "__main__":
    main()
