"""Version 1 evidence exported from the persisted application and evaluator records."""

import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from psycopg.conninfo import conninfo_to_dict

from ecommerce_agent.scheduling import WORKER_LEASE_SECONDS, WORKER_WALL_SECONDS

_SECRET_FIELD = re.compile(
    r"(?:^|[_-])(?:authorization|bearer|api[_-]?key|password|passwd|secret|dsn|"
    r"connection[_-]?string|(?:access|refresh|auth|api)[_-]?token|private[_-]?key|"
    r"session[_-]?(?:id|token))"
    r"(?:$|[_-])|^(?:token|credentials?)$",
    re.IGNORECASE,
)
_SECRET_TEXT = re.compile(
    r"\bbearer\s+[^\s\"',;]+|\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)"
    r"://[^\s\"'<>]+|(?:[\w+.-]+://)[^\s/\"']+:[^\s/\"']+@[^\s\"'<>]+|"
    r"\b(?:host(?:addr)?|dbname|service)\s*=.*|"
    r"[\w-]*(?:api[_-]?key|secret|password|passwd|token|authorization|dsn|"
    r"connection[_-]?string)[\"']?\s*[:=]\s*.+|\bsk-[\w-]{12,}",
    re.IGNORECASE,
)


def secret_field(key):
    return _SECRET_FIELD.search(re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key))


def controller_limits(config, controller):
    model = config.model
    limits = {
        "max_model_calls": 0 if controller == "fixed" else model.max_model_calls,
        "max_input_tokens": 0 if controller == "fixed" else model.max_input_tokens,
        "max_output_tokens": 0 if controller == "fixed" else model.max_output_tokens,
        "max_tool_calls": model.max_tool_calls,
        "max_compare_calls": model.max_compare_calls,
        "worker_wall_seconds_per_attempt": WORKER_WALL_SECONDS,
        "worker_lease_seconds": WORKER_LEASE_SECONDS,
    }
    if controller != "fixed":
        from ecommerce_agent.agent import MAX_OUTPUT_PER_CALL

        limits["max_output_tokens_per_main_call"] = MAX_OUTPUT_PER_CALL
    if controller == "multi_agent":
        from ecommerce_agent.multi_agent import (
            SPECIALIST_CALLS,
            SPECIALIST_OUTPUT_PER_CALL,
            SUPERVISOR_INPUT_RESERVE,
            SUPERVISOR_OUTPUT_RESERVE,
            TEAM_MAX_OUTPUT_TOKENS,
        )

        limits.update(
            max_output_tokens=TEAM_MAX_OUTPUT_TOKENS,
            max_calls_per_specialist_consultation=SPECIALIST_CALLS,
            max_output_tokens_per_specialist_call=SPECIALIST_OUTPUT_PER_CALL,
            supervisor_input_reserve=SUPERVISOR_INPUT_RESERVE,
            supervisor_output_reserve=SUPERVISOR_OUTPUT_RESERVE,
        )
    return limits


def tool_record(trace):
    data = trace["data"]
    kind = data.get("kind")
    response = data.get("response")
    if kind not in {"tool", "agent_tool", "agent_prefetch", "agent_start"}:
        return None
    if not response and kind != "agent_tool":
        return None
    return {
        "run_id": trace["run_id"],
        "sequence": trace["sequence"],
        "trace_kind": kind,
        "conversation": data.get("conv"),
        "call_id": data.get("call_id"),
        "evidence_id": response["tool_call_id"] if response else None,
        "tool": data.get("name") or response["tool"],
        "arguments": data.get("arguments", (response or {}).get("inputs")),
        "output": response,
        "model_view": json.loads(data["content"]) if kind == "agent_tool" else None,
    }


def redact_evidence(value, *, dsns=(), token=None):
    # No auth tables, raw environment, or credential records are queried for export.
    # Scrub echoed values and recognizable credential text in the remaining free-form fields.
    secrets = {dsn for dsn in dsns if dsn}
    for dsn in secrets.copy():
        password = conninfo_to_dict(dsn).get("password")
        if password:
            secrets.add(password)
    if token:
        secrets.add(token)
    secrets.update(
        value
        for key, value in os.environ.items()
        if value and (secret_field(key) or key.upper() == "PORTKEY_BASE_URL")
    )
    known = (
        re.compile("|".join(map(re.escape, sorted(secrets, key=len, reverse=True))))
        if secrets
        else None
    )

    def scrub(item):
        if isinstance(item, dict):
            return {
                scrub(key): scrub(value) for key, value in item.items() if not secret_field(key)
            }
        if isinstance(item, list | tuple):
            return [scrub(value) for value in item]
        if isinstance(item, str):
            if _SECRET_TEXT.search(item):
                return "[REDACTED]"
            if known:
                return known.sub("[REDACTED]", item)
        return item

    return scrub(value)


def write_json(path: Path, value):
    """Publish a complete JSON file atomically, without replacing an existing file."""
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, indent=2, sort_keys=True, default=str, allow_nan=False)
            stream.write("\n")
            stream.close()
            os.link(temporary, path)
        finally:
            temporary.unlink()
