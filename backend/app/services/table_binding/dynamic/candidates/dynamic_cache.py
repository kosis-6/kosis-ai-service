"""확정된 통계표 조회 명세의 재사용과 기록을 처리한다."""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool

from app.services.calculation import plan_cache
from app.services.observability import flow
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.candidates import dynamic_alternatives, dynamic_choices
from app.services.table_binding.dynamic.columns import dynamic_labels, dynamic_places


async def cached_answer(question: str, parsed: dict, trace: dict) -> dict | None:
    from app.core.config import get_settings

    if not get_settings().plan_cache:
        return None
    try:
        found = await run_in_threadpool(plan_cache.key_of, parsed)
        plans = await plan_cache.find(found[0]) if found else []
    except Exception:
        dynamic_schema.logger.exception("계산 방법 캐시 읽기 실패")
        return None
    trace["plan_cache"] = "miss" if found else "skip"
    if not plans:
        flow.add("계산 방법 캐시", "없음" if found else "건너뜀", (found or ["", ""])[1])
    steps = trace.setdefault("dynamic", [])
    for plan in plans:
        saved = {int(k): v for k, v in (plan.get("forced") or {}).items()}
        forced = saved
        if saved:
            try:
                dims, region_dim, _ = await run_in_threadpool(
                    dynamic_indicator.schema, plan["tbl_id"]
                )
            except Exception:
                dynamic_schema.logger.exception("캐시한 표의 칸 목록 읽기 실패: %s", plan["tbl_id"])
                continue
            forced = reusable_forced(question, saved, plan.get("words") or [], dims, region_dim)
        res, ask = await dynamic_indicator._try(
            plan["tbl_id"], None, question, parsed, trace, forced
        )
        step = steps[-1]
        if dropped := {k: v for k, v in saved.items() if k not in forced}:
            step["cache_dropped"] = dropped
        if step.get("flag") == "X":
            res = await run_in_threadpool(
                dynamic_alternatives._suppressed_from, parsed, plan["tbl_id"], step
            )
            res["trace"] = trace
        elif res is not None and res.get("status") != "ok":
            step.setdefault("skip", f"캐시한 표로 답하지 못함 ({res.get('status')})")
            continue
        if res is None and ask is not None:
            res = dynamic_choices.ask_answer(
                question, parsed, plan["tbl_id"], plan["tbl_id"], ask, forced
            )
        if res is not None:
            trace["plan_cache"] = {"hit": plan["id"], "tbl_id": plan["tbl_id"]}
            used = f"전에 계산한 표 {plan['tbl_id']} (통계표 찾기 건너뜀)"
            flow.add("계산 방법 캐시", "씀", used)
            res.setdefault("trace", trace)
            return res
    return None


def reusable_forced(
    question: str,
    forced: dict[int, str],
    words,
    dims: list[dynamic_schema.Dim],
    region_dim: int | None,
) -> dict[int, str]:
    by_no = {d.no: d for d in dims}
    hits = dynamic_places._drop_region_words(
        question, dynamic_labels._text_hits(question, dims, {region_dim}), dims, region_dim
    )
    q = dynamic_schema._norm(question)
    out = {}
    for no, code in forced.items():
        d = by_no.get(no)
        if d is None or code not in d.codes:
            continue
        if dynamic_places._place_cell_unasked(question, d, code, region_dim):
            continue
        said = hits.get(no) or []
        if said and code not in said:
            continue
        name = dynamic_schema._norm(d.codes[code])
        grounded = any(
            len(dynamic_schema._norm(a)) >= 2
            and dynamic_schema._norm(a) in q
            and dynamic_schema._norm(b) in name
            for a, b in words or []
        )
        if code in (d.total(), d.default()) or code in said or grounded:
            out[no] = code
    return out


async def _remember(parsed: dict, tbl_id: str, forced: dict, res: dict, words=()) -> None:
    """계산 방법을 바로 저장하지 않고 답 판정이 통과할 때까지 보류한다.

    status=ok 은 표에서 숫자를 계산했다는 뜻일 뿐, 질문한 지표·조건을 맞게 골랐다는 뜻은 아니다.
    바로 저장하면 답 판정이 틀렸다고 찾아낸 표·칸도 다음 질문에서 재사용된다.
    """
    spec = (res.get("parsed") or {}).get("dynamic_spec")
    from app.core.config import get_settings

    if res.get("status") != "ok" or not spec or not get_settings().plan_cache:
        return
    try:
        found = await run_in_threadpool(plan_cache.key_of, parsed)
        if found:
            trace = res.setdefault("trace", {})
            candidates = trace.setdefault("plan_cache_candidates", [])
            candidate = {
                "key": found[0],
                "term": found[1],
                "tbl_id": tbl_id,
                "forced": dict(forced or {}),
                "spec": dict(spec),
                "words": list(words or []),
            }
            if candidate not in candidates:
                candidates.append(candidate)
    except Exception:
        dynamic_schema.logger.exception("계산 방법 캐시 후보 만들기 실패")


async def finish_plan_cache(res: dict, verdict: str | None) -> None:
    """최종 답 판정에 따라 보류한 계산 방법을 저장하거나, 틀린 캐시 항목을 폐기한다.

    verdict=None 은 판정 불가/미실행: 새 항목은 저장하지 않고 기존 검증 항목도 유지한다.
    """
    trace = res.get("trace") or {}
    candidates = trace.pop("plan_cache_candidates", [])
    hit = trace.get("plan_cache")
    hit_id = hit.get("hit") if isinstance(hit, dict) else None
    if verdict not in ("ok", "retry", "refuse"):
        return
    from app.core.config import get_settings

    if not get_settings().plan_cache:
        return
    try:
        if verdict == "ok":
            if hit_id is not None:
                await plan_cache.used(hit_id)
            for candidate in candidates:
                await plan_cache.save(**candidate)
                flow.add(
                    "계산 방법 캐시",
                    "답 판정 통과 후 저장",
                    f"{candidate['tbl_id']} · {candidate['term']}",
                )
        elif hit_id is not None:
            # 판정기가 캐시 경로의 답을 틀렸다고 판단했다. 저장 경로 자체를 지워 다음번에
            # 같은 잘못된 표·칸을 다시 내지 않게 하고, 일반 표 검색/재계획으로 보낸다.
            removed = await plan_cache.drop(hit_id)
            flow.add(
                "계산 방법 캐시",
                "판정 불통과 항목 폐기",
                f"항목 {hit_id} · 삭제 {'완료' if removed else '이미 없음'}",
            )
    except Exception:
        dynamic_schema.logger.exception("답 판정 뒤 계산 방법 캐시 정리 실패")
