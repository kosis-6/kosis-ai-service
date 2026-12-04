"""동적 표를 적재·연결하고 계산 가능 여부를 확인한다."""

from __future__ import annotations

import contextlib
import time

from starlette.concurrency import run_in_threadpool

from app.core.stats_db import StatsTableMissing
from app.services import qa
from app.services.observability import flow
from app.services.retrieval import search
from app.services.review import substitute
from app.services.statistics import indicators, load_queue, lookup, partial_table, table_cache
from app.services.table_binding import cell_name, dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_parts
from app.services.table_binding.dynamic.candidates import (
    dynamic_alternatives,
    dynamic_choices,
    dynamic_handoff,
)
from app.services.table_binding.dynamic.columns import (
    dynamic_bands,
    dynamic_count_axes,
    dynamic_places,
    dynamic_selection,
)


async def answer_choice(question: str, context: dict, code: str, trace: dict) -> dict | None:
    forced = {**{int(k): v for k, v in (context.get("forced") or {}).items()}}
    forced[int(context["dim_no"])] = code
    parsed = context.get("parsed") or {}
    tbl_id = context["tbl_id"]
    trace.setdefault("dynamic", [])
    res, ask = await dynamic_indicator._try(tbl_id, None, question, parsed, trace, forced)
    if res is None and ask is None:
        res, ask = await _choice_by_binding(question, parsed, tbl_id, forced, trace)
    if res is None and ask is not None:
        return dynamic_choices.ask_answer(
            question, parsed, tbl_id, context.get("tbl_nm") or tbl_id, ask, forced
        )
    if res is not None:
        await dynamic_indicator._remember(parsed, tbl_id, {}, res)
    return res


async def _choice_by_binding(question: str, parsed: dict, tbl_id: str, forced: dict, trace: dict):
    """칸잇기가 낸 되묻기는 규칙이 못 고른 표다. 고른 칸을 고정하고 칸잇기로 한 번 더 계산."""
    from app.core.config import get_settings
    from app.services.table_binding import binding

    if not get_settings().binding_use:
        return None, None
    try:
        b = await run_in_threadpool(binding.bind, tbl_id, question, parsed, None, forced)
        plan = await run_in_threadpool(binding.retry_plan, b, question, parsed)
    except Exception:
        dynamic_schema.logger.exception("되묻기 답을 잇기로 계산 실패: %s", tbl_id)
        return None, None
    if plan is None:
        return None, binding.ask_of(b, unsaid=True)
    slots = {"cells_by_binding": True, "binding_multi": plan.multi, "binding_quiet": plan.quiet}
    res, ask = await dynamic_indicator._try(
        tbl_id, None, question, plan.parsed, trace, plan.forced, slots
    )
    trace["dynamic"][-1]["by"] = "binding"
    return res, ask


async def _try(
    tbl_id, org_id, question, parsed, trace, forced, slots=None, notice=None, fetch_sem=None
):
    res, ask = await dynamic_indicator._try_once(
        tbl_id, org_id, question, parsed, trace, forced, slots, notice, fetch_sem
    )
    step = (trace.get("dynamic") or [{}])[-1]
    if res is not None:
        outcome = res.get("status")
    else:
        outcome = "되묻기" if ask is not None else "못 함"
    if (slots or {}).get("cells_by_llm") and not (slots or {}).get("cells_by_binding"):
        how = "칸 고르기 LLM"
    elif (slots or {}).get("cells_by_binding"):
        how = "칸 고르기 LLM + 잇기" if (slots or {}).get("cells_by_llm") else "잇기"
    else:
        how = "규칙"
    parts = [tbl_id, f"칸={step['cells']} ({how})" if step.get("cells") else ""]
    if got := step.get("partial"):
        parts.append(f"칸만 바로 받음 (요청 {got['requests']}번)")
    if changed := step.get("band_changed"):
        parts.append(f"구간 {changed}")
    parts.append(step.get("skip") or "")
    flow.add("표 칸으로 계산", outcome, " · ".join(p for p in parts if p))
    return res, ask


async def _try_once(
    tbl_id, org_id, question, parsed, trace, forced, slots=None, notice=None, fetch_sem=None
):
    step = {"tbl_id": tbl_id, **({"forced": forced} if forced else {})}
    trace["dynamic"].append(step)
    kind = parsed.get("type")
    # population_ok: 표의 나이 제한을 밝히고 그 모집단으로 답하는 대안 답변 (_population_swap)
    if not parsed.get("population_ok") and dynamic_alternatives._checks_population(question, kind):
        tbl_nm = (slots or {}).get("table_name")
        if not tbl_nm:
            try:
                tbl_nm = (await run_in_threadpool(lookup._table, tbl_id))["tbl_nm"]
            except Exception:
                tbl_nm = ""
        if (
            limit := dynamic_alternatives.age_limit(tbl_nm, question, kind)
        ) and not await run_in_threadpool(dynamic_alternatives.counts_below_age, tbl_id, limit):
            step["skip"] = f"{limit}만 집계해 질문의 모집단과 다름"
            step["skip_kind"] = dynamic_handoff.SKIP_TABLE
            return dynamic_alternatives.population_limit_answer(
                parsed, tbl_id, org_id, tbl_nm, limit
            ), None
    extra = {"fetch_sem": fetch_sem} if fetch_sem is not None else {}
    table_sex = (slots or {}).get("table_sex")
    if table_sex and parsed.get("sex") == table_sex:
        parsed = {**parsed, "sex": None}  # 표가 이미 그 성별만 세었다: 칸에서 찾지 않는다
    target = (slots or {}).get("table_target")
    if await run_in_threadpool(dynamic_places._unasked_area, question, parsed, slots):
        step["skip"] = f"지역을 말하지 않았는데 '{target}'만 담은 통계표"
        step["skip_kind"] = dynamic_handoff.SKIP_TABLE
        return None, None
    if not parsed.get("regions") and (
        region := await run_in_threadpool(dynamic_places.only_region, tbl_id, target)
    ):
        parsed = {**parsed, "regions": [region]}
    spec, why = await dynamic_indicator._build(
        tbl_id, org_id, question, parsed, step, forced, slots, **extra
    )
    band_changed = None
    if spec is not None:
        # 고른 칸(규칙 · 칸 고르기 LLM · 잇기)이 질문의 단위 있는 구간 조건과 맞는지 한 곳에서 본다
        try:
            fit = await run_in_threadpool(dynamic_indicator.band_fit, question, tbl_id, spec)
        except Exception:
            dynamic_schema.logger.exception("구간 조건 확인 실패: %s", tbl_id)
            fit = None
        if isinstance(fit, substitute.Swap):
            band_changed = fit
        elif fit is not None:
            spec, why = None, fit
    if isinstance(why, dynamic_bands.BandMiss):
        step["skip"] = str(why)
        return await run_in_threadpool(dynamic_alternatives.band_answer, parsed, tbl_id, why), None
    if spec is None:
        step["skip"] = str(why)
        step["skip_kind"] = dynamic_handoff.SKIP_CELLS
        return None, why if isinstance(why, dynamic_selection.Ask) else None
    step["cells"] = spec["cells"]
    if (nc := spec.pop("name_cells", None)) and spec.get("name") == nc["rule"]:
        # 이름이 그사이 비율 · 구성비 이름으로 바뀌지 않았을 때만
        region = (parsed.get("regions") or [None])[0]
        spec["name"] = await cell_name.name(
            nc["table"], spec["cells"], nc["axis"], nc["unit"], nc["rule"], region
        )
        if spec["name"] != nc["rule"]:
            step["named"] = {"rule": nc["rule"], "llm": spec["name"]}
    if spec.get("ignore_ages") and notice:
        notice = (
            dynamic_handoff.AGE_NOTICE.sub("", notice).strip(" .") or None
        )  # 연령 칸 없는 표라 연령을 뺐다
    if band_changed and notice:
        # 바꾼 구간은 첫 문장이 밝힌다: 표 찾기의 '그 조건을 충족하지 않습니다' 안내는 뺀다
        kept = [s for s in notice.split(". ") if band_changed.before not in s]
        notice = ". ".join(kept) or None
    notice = dynamic_count_axes.table_notice(notice, bool(spec.get("couple")))
    if notice and (notice := notice.strip(" .")):
        spec["note"] = f"{spec['note'].rstrip(' .')}. {notice}"
    if area := await run_in_threadpool(search.table_area, (slots or {}).get("table_target")):
        spec["area"] = area
    if spec.get("parts_op"):
        res = await run_in_threadpool(dynamic_indicator.parts_answer, parsed, spec, question)
        # parts_answer 는 독립 실행도 되도록 빈 trace 를 돌려준다. 요청 처리 중에는 빈 trace 로
        # 덮지 말고, 질문 해석 · 캐시 후보 · LLM 기록이 담긴 현재 요청 trace 를 연결한다.
        res["trace"] = trace
        step["status"] = res["status"]
        if res["status"] == "ok":
            return _band_marked(res, band_changed, step), None
        step["skip"] = res.get("answer", "")[:60]
        step["skip_kind"] = (
            dynamic_handoff.SKIP_MISSING
            if res["status"] == "missing_data"
            else dynamic_handoff.SKIP_CELLS
        )
        if (got := res.get("result") or {}).get("suppressed"):
            # 칸 여럿 중 비공개(X) 칸이 있어 값을 못 냄: 칸 하나가 X 일 때처럼 비공개 안내로 끝낸다
            step["flag"] = "X"
            step["hidden_cells"] = got.get("hidden_cells")
            if got.get("visible"):
                step["wider"] = "공표된 칸의 값: " + ", ".join(got["visible"]) + "."
            if got.get("reason"):
                step["x_reason"] = got["reason"]
        return None, None
    spec = await dynamic_parts.with_sex_tables(spec, tbl_id)
    if table_sex:
        spec, parsed = dynamic_parts._one_sex_table(spec, table_sex), {**parsed, "sex": table_sex}
    flags: list = []
    flag_scope = lookup.EMPTY_FLAGS.set(flags)
    try:
        res = await qa.answer(dynamic_parts._with_spec(parsed, spec), trace, question)
    finally:
        lookup.EMPTY_FLAGS.reset(flag_scope)
    step["status"] = res["status"]
    if spec.get("settled") and res.get("result"):
        res["result"]["settled"] = spec["settled"]  # 판정 요약 · 후보 칸 다시 계산이 읽는다
    if spec.get("age_cells") and res.get("result"):
        for part in [res["result"], *(res["result"].get("split") or [])]:
            part.setdefault("age_cells", spec["age_cells"])
    if res["status"] == "ok" and not has_values(res.get("result") or {}):
        step["skip"] = "값이 없음 (비공개·결측)"
        step["skip_kind"] = dynamic_handoff.SKIP_MISSING
        # 값 없는 칸이 모두 비공개일 때만 (lookup._empty_marks: 없는 행 · 표시 없는 빈 칸은 None).
        # X 칸과 그냥 빈 칸이 섞이면 비공개 안내를 내지 않는다 (qa._suppressed 와 같은 규칙)
        if flags and all(f == "X" for f in flags):
            step["flag"] = "X"
            try:
                step["wider"] = (
                    await run_in_threadpool(dynamic_alternatives.wider_text, parsed, spec) or None
                )
            except Exception:
                dynamic_schema.logger.exception("비공개 칸의 더 넓은 구분 값 읽기 실패: %s", tbl_id)
        return None, None
    if res["status"] == "ok":
        return _band_marked(res, band_changed, step), None
    if res["status"] in ("out_of_range", "band_mismatch"):
        return res, None
    return None, None


def _band_marked(res: dict, swap: substitute.Swap | None, step: dict) -> dict:
    """질문의 구간과 다른 칸으로 계산했으면 바꾼 조건을 첫 문장에 밝힌다 (대안 답변)"""
    if swap is None:
        return res
    step["band_changed"] = f"{swap.before} → {swap.after}"
    return substitute.mark_response(res, swap)


def has_values(result: dict) -> bool:
    for r in qa._leaves(result):
        if r.get("value") is not None or r.get("parts"):
            return True
        rows = [
            *(r.get("series") or []),
            *(r.get("values") or []),
            *(r.get("ranking") or []),
            *(r.get("categories") or []),  # 분류별 목록 (parts_answer list: 대표 값 없음)
        ]
        if any(x.get("value") is not None for x in rows):
            return True
    return False


PARTIAL_OUTCOMES = ("too_big", "busy")


async def _build(tbl_id, org_id, question, parsed, step, forced=None, slots=None, fetch_sem=None):
    seen: dict = {}
    made = await _build_once(tbl_id, org_id, question, parsed, step, forced, slots, fetch_sem, seen)
    from app.core.config import get_settings

    if get_settings().binding_shadow:
        from app.services.table_binding import binding

        rec = await run_in_threadpool(
            binding.shadow,
            tbl_id,
            question,
            parsed,
            slots,
            seen.get("plan"),
            made[0] is not None,
            forced,
        )
        if rec is not None:
            step["binding"] = rec
    return made


async def _build_once(tbl_id, org_id, question, parsed, step, forced, slots, fetch_sem, seen):
    def run():
        return dynamic_indicator.build(
            tbl_id, question, parsed, forced, {**(slots or {}), "seen": seen}
        )

    if partial_table.active(tbl_id) is not None:
        return await _build_partial(
            tbl_id, org_id, question, parsed, step, forced, slots, fetch_sem
        )

    try:
        return await run_in_threadpool(run)
    except StatsTableMissing:
        pass
    except Exception:
        dynamic_schema.logger.exception("동적 지표 계획 만들기 실패: %s", tbl_id)
        return None, "오류"
    try:
        org_id = org_id or (await load_queue.table_info(tbl_id))["org_id"]
        if fetch_sem is None:
            outcome = await table_cache.fetch_now(tbl_id, org_id, step)
        else:
            async with fetch_sem:
                outcome = await table_cache.fetch_now(tbl_id, org_id, step)
        if outcome != "loaded":
            await load_queue.enqueue(tbl_id, "question")
            queued = f"적재 안 됨 ({outcome}, 대기열에 넣음)"
            if outcome in PARTIAL_OUTCOMES and table_cache.PARTIAL_FETCH:
                return await _build_partial(
                    tbl_id, org_id, question, parsed, step, forced, slots, fetch_sem, queued
                )
            return None, queued
    except Exception:
        dynamic_schema.logger.exception("동적 지표 표 받기 실패: %s", tbl_id)
        return None, "표를 받지 못함"
    try:
        return await run_in_threadpool(run)
    except Exception:
        dynamic_schema.logger.exception("동적 지표 계획 만들기 실패: %s", tbl_id)
        return None, "오류"


async def _build_partial(
    tbl_id, org_id, question, parsed, step, forced=None, slots=None, fetch_sem=None, queued=""
):
    start = time.perf_counter()
    queued = queued or "적재 안 됨"
    try:
        part = partial_table.active(tbl_id)
        if part is None:
            org_id = org_id or (await load_queue.table_info(tbl_id))["org_id"]
            meta = await table_cache.table_meta(tbl_id, org_id)
            part = await run_in_threadpool(partial_table.from_meta, tbl_id, org_id, meta)
            partial_table.register(part)
        spec, why = await run_in_threadpool(
            dynamic_indicator.build, tbl_id, question, parsed, forced, slots
        )
        if spec is None:
            return None, why
        planning = parsed
        if parsed.get("type") == "trend" and not parsed.get("year") and not spec.get("parts_op"):
            _, latest = await run_in_threadpool(indicators._data_years)
            planning = {**parsed, "year": latest}
        fetch = partial_table.requests_for(part, spec, planning)
        if fetch is None:
            return None, f"{queued} · 칸이 많아 칸만 받지 못함"
        async with fetch_sem or contextlib.nullcontext():
            sent = await table_cache.fetch_cells(part, fetch)
        spec, why = await run_in_threadpool(
            dynamic_indicator.build, tbl_id, question, parsed, forced, slots
        )
    except partial_table.Unsupported as e:
        return None, f"{queued} · 칸만 받지 못함 ({e})"
    except Exception as e:  # noqa: BLE001 - 칸만 받기가 실패해도 지금처럼 표 안내로 끝낸다
        from app.services.statistics.kosis_client import mask_key

        step["partial_error"] = mask_key(f"{type(e).__name__}: {e}")[:300]
        dynamic_schema.logger.warning("%s: 칸만 받기 실패: %s", tbl_id, step["partial_error"])
        return None, f"{queued} · 칸만 받기 실패"
    ms = round((time.perf_counter() - start) * 1000)
    step["partial"] = {"requests": sent, "rows": len(part.rows), "ms": ms}
    return spec, why
