from datetime import UTC, datetime
from pathlib import Path

DATA_GAP = {
    "unknown_indicator",
    "out_of_range",
    "region_not_in_year",
    "missing_data",
    "no_region_level",
    "data_loading",
}
REQUESTS_DIR = Path(__file__).resolve().parents[3] / "data" / "requests"
MISSING_LOG = REQUESTS_DIR / "missing.jsonl"
REQUEST_LOG = REQUESTS_DIR / "requests.jsonl"


def _append(path, record):
    from app.services.observability.file_logs import append

    append(path, record)


def _now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def log_missing(question, res, path=None):
    if res.get("status") not in DATA_GAP:
        return False
    result = res.get("result") or {}
    record = {
        "at": _now(),
        "question": question,
        "status": res["status"],
        "parsed": res.get("parsed"),
        "gap": result.get("gap"),
        "related": result.get("related"),
    }
    _append(path or MISSING_LOG, record)
    return True


def log_request(question, res=None, error=None, elapsed_ms=None, path=None, user_id=None):
    res = res or {}
    trace = res.get("trace") or {}
    record = {
        "at": _now(),
        "user_id": user_id,
        "question": question,
        "status": res.get("status"),
        "error": error,
        "elapsed_ms": elapsed_ms,
        "understand_ms": trace.get("understand_ms"),
        "compute_ms": trace.get("compute_ms"),
        "hcx_raw": trace.get("hcx_raw"),
        "parsed": res.get("parsed"),
        "result": res.get("result"),
    }
    if trace.get("fetched"):
        record["fetched"] = trace["fetched"]
    if trace.get("understand_cached"):
        record["understand_cached"] = True
    if trace.get("flow"):
        record["flow"] = trace["flow"]
    if calculations := (trace.get("integrated") or {}).get("calculations"):
        record["calculations"] = calculations
    if trace.get("llm_calls"):
        record["llm_calls"] = trace["llm_calls"]
    if trace.get("plan_cache"):
        record["plan_cache"] = trace["plan_cache"]
    if trace.get("dynamic"):
        record["dynamic"] = trace["dynamic"]
    if trace.get("refreshed"):
        record["refreshed"] = trace["refreshed"]
    if "understand_usage" in trace:
        record["understand_usage"] = trace["understand_usage"]
        record["understand_max_completion_tokens"] = trace.get("understand_max_completion_tokens")
    _append(path or REQUEST_LOG, record)
