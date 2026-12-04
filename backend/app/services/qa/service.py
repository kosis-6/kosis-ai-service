"""질문 하나를 받아 답을 돌려주는 진입점(ask, answer)."""

import re
import time
from datetime import date

from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.core.stats_db import StatsTableMissing
from app.services.ask import ask_followup
from app.services.calculation import computing, indicator_values
from app.services.language import agegroup
from app.services.observability import flow, progress
from app.services.presentation import wording
from app.services.qa import correction, parsing, patterns, understanding
from app.services.qa.patterns import PERIOD_KINDS, SUPPRESSED_GUIDE, SUPPRESSED_WHY
from app.services.retrieval import slots
from app.services.review import substitute
from app.services.statistics import indicators, load_queue, lookup, table_cache

RECENT_WORDS = re.compile(r"최근|최신|현재|요즘|요새|지금|올해|금년")


async def _refresh_recent(question, parsed, trace):
    if not RECENT_WORDS.search(question):
        return []
    sp = indicators.spec(parsed.get("indicator") or "")
    if sp is None or sp["method"] != "lookup":
        return []
    notes, steps = [], trace.setdefault("refreshed", [])
    for tbl_id in dict.fromkeys(s["table"] for s in sp["sources"] if not s.get("years")):
        try:
            info = await load_queue.table_info(tbl_id)
        except (load_queue.UnknownTable, SQLAlchemyError):
            continue
        step = {"tbl_id": tbl_id}
        outcome = await table_cache.refresh_if_stale(tbl_id, info["org_id"], step)
        step["refresh"] = outcome
        steps.append(step)
        if outcome in ("too_big", "failed", "timeout", "disabled", "busy") and step.get(
            "refresh_kosis_year"
        ):
            try:
                await load_queue.enqueue(tbl_id, "update")
            except SQLAlchemyError:
                continue
            notes.append(
                f"KOSIS에 {step['refresh_kosis_year']}년 자료가 새로 있어 받고 있습니다. "
                f"지금은 {step['refresh_db_year']}년까지 자료로 답합니다"
            )
    return notes


MAX_FETCH = 3


async def _compute_fetching(parsed, trace):
    for _ in range(MAX_FETCH + 1):
        try:
            return await run_in_threadpool(computing.compute, parsed)
        except StatsTableMissing as e:
            error = e
        fetched = trace.setdefault("fetched", [])
        if len(fetched) >= MAX_FETCH or not error.tbl_id:
            break
        if any(f["tbl_id"] == error.tbl_id for f in fetched):
            break
        try:
            info = await load_queue.table_info(error.tbl_id)
        except (load_queue.UnknownTable, SQLAlchemyError):
            break
        step = {"tbl_id": error.tbl_id}
        outcome = await table_cache.fetch_now(error.tbl_id, info["org_id"], step)
        fetched.append(step)
        if outcome != "loaded":
            break
    return await _loading_result(error)


async def _loading_result(error):
    if not error.tbl_id:
        raise error
    try:
        info = await load_queue.table_info(error.tbl_id)
        job = await load_queue.enqueue(error.tbl_id, "question")
    except (load_queue.UnknownTable, SQLAlchemyError):
        raise error from None
    return {
        "status": "data_loading",
        "reason": (
            f"이 질문에 필요한 통계표({info['name']})는 처음 요청되어 데이터를 준비하고 있습니다."
        ),
        "tbl_id": error.tbl_id,
        "source": info["source"],
        "basis": "KOSIS 국가통계포털",
        "url": info["url"],
        "job": {"id": job["id"], "status": job["status"]},
    }


async def ask(question, adjust=None):
    question = parsing._localized_question(question)
    understanding._UNDERSTAND_CACHE_CANDIDATE.set(None)
    understanding._UNDERSTAND_CACHE_HIT.set(None)
    trace = {}
    start = time.perf_counter()
    parsed = await understanding.understand(question, trace)
    trace["understand_ms"] = round((time.perf_counter() - start) * 1000)
    if adjust is not None:
        parsed = adjust(parsed)
    return await answer(parsed, trace, question)


def _add_data_end_note(parsed, result, today=None):
    if result.get("status") != "ok":
        return
    today = today or date.today()
    refs = [r for r in parsed.get("time_refs") or [] if r.get("kind") in PERIOD_KINDS]
    recent = indicator_values._asked_years(parsed)
    kinds = {r["kind"] for r in refs}
    if not recent and not kinds - {"span_from", "span_until"}:
        return
    parts = indicator_values._leaves(result) if result.get("split") else [result]
    years = [
        (p["series"][0]["year"], p["series"][-1]["year"], len(p["series"]))
        for p in parts
        if p.get("series")
    ]
    if not years:
        return
    first, last = min(y[0] for y in years), max(y[1] for y in years)
    count = max(y[2] for y in years)
    if last >= today.year:
        return
    if recent and count < recent:
        note = f"자료가 {first}~{last}년만 있어 {count}개 연도로 계산했습니다"
    elif recent:
        note = f"가장 최근 자료가 {last}년까지라 {first}~{last}년({recent}개 연도)으로 계산했습니다"
    elif "compare_ago" in kinds:
        note = f"가장 최근 자료가 {last}년까지라 {first}년과 {last}년을 비교했습니다"
    else:
        note = f"가장 최근 자료가 {last}년까지라 {first}~{last}년으로 계산했습니다"
    holder = parts[0]
    holder["notes"] = [*(holder.get("notes") or []), note]


def _suppressed(result: dict, flags: list | None) -> dict:
    """값을 낸 답인데 값이 모두 비었고 값이 없는 칸이 모두 비공개(X)면 비밀보호 안내
    (dynamic_indicator.suppressed_answer 와 같은 말). flags 는 lookup._empty_marks 가 값 없는 칸마다
    남긴 표시(없는 행 · 표시 없는 빈 칸은 None). 하나라도 X 가 아니거나 값이 있으면 그대로 둔다:
    X 칸과 그냥 빈 칸이 섞인 답을 통째로 비공개라 하지 않게 (11/30 #291 리뷰)"""
    from app.services.table_binding.dynamic_indicator import has_values

    if not flags or any(f != "X" for f in flags) or result.get("status") != "ok":
        return result
    if has_values(result):
        return result
    if "value" in result and result["value"] is None and result.get("region"):
        head = wording._value_text(result).replace(
            "자료가 없습니다.", "값이 'X'로 표시되어 알 수 없습니다."
        )
    else:
        head = "질문한 조건의 칸은 값이 'X'로 표시되어 알 수 없습니다."
    kept = ("indicator", "region", "year", "sex", "unit", "source", "basis", "tbl_id", "url")
    return {
        **{k: result[k] for k in kept if result.get(k) is not None},
        "status": "missing_data",
        "reason": f"{head} {SUPPRESSED_WHY}",
        "guide": SUPPRESSED_GUIDE,
        "suppressed": True,
        "final": True,  # 비공개는 다른 통계표에서도 같다: 표를 다시 찾지 않는다 (searchable_after)
    }


async def answer(parsed, trace=None, question=""):
    progress.now(progress.COMPUTE)
    trace = {} if trace is None else trace
    start = time.perf_counter()
    child_counts = agegroup.child_counts(question)
    condition_reason = None
    if slots.entry_cohort_years(question) and not indicator_values._dynamic_fits(parsed):
        condition_reason = "입국연도로 나눈 통계표를 찾아야 합니다."
    if len(child_counts) == 1:
        expected = list(next(iter(child_counts)))
        supplied = (parsed.get("dynamic_spec") or {}).get("child_count")
        if supplied != expected or not indicator_values._dynamic_fits(parsed):
            condition_reason = "자녀 수 조건에 해당하는 항목을 집계한 통계표를 찾아야 합니다."
    if condition_reason:
        result = {
            "status": "unknown_indicator",
            "indicator": parsed.get("indicator"),
            "reason": condition_reason,
        }
    elif ask_followup.needs_year(question) and indicators.spec(parsed.get("indicator") or ""):
        result = await run_in_threadpool(ask_followup.missing_year, parsed)
    else:
        notes = await _refresh_recent(question, parsed, trace)
        # 사전 경로도 빈 칸의 표시(flag)를 모은다: 표 경로(dynamic_indicator._try_once)만 모아,
        # 비공개(X) 칸이 "자료가 없습니다" · status ok 로 나갔다 (11/30 S-39 양구군 80~84세)
        flags = [] if lookup.EMPTY_FLAGS.get() is None else None
        flag_scope = lookup.EMPTY_FLAGS.set(flags) if flags is not None else None
        try:
            result = await _compute_fetching(parsed, trace)
        finally:
            if flag_scope is not None:
                lookup.EMPTY_FLAGS.reset(flag_scope)
        result = _suppressed(result, flags)
        if notes and result.get("status") == "ok":
            result["notes"] = list(result.get("notes") or []) + notes
        _add_data_end_note(parsed, result)
    trace["compute_ms"] = round((time.perf_counter() - start) * 1000)
    if not parsed.get("dynamic_spec"):
        flow.add("사전 계산", result.get("status"), flow_result(result))
        from app.core.config import get_settings
        from app.services.table_binding.dynamic_indicator import has_values

        months = parsed.get("months") or parsed.get("months_each")
        unpublished = result.get("status") == "out_of_range" and result.get("latest_month")
        if months and not has_values(result) and not unpublished:
            # 사전 표에 월별 값이 없을 때만 넘긴다. 월별 값은 있는데 그달이 아직 없으면(공표 전)
            # 다른 표에도 없다: 마지막 달을 알리는 사전 답을 둔다
            correction._hard_ungrounded(parsed, "월별 값 없음")
            parsed["gate_reasons"] = ["월을 물었는데 사전 표에 월별 값이 없음"]
            flow.add("사전 게이트", "넘김", parsed["gate_reasons"][0])
        elif has_values(result) and question and (missed := _dictionary_misses(question, parsed)):
            # 사전 답이 물은 꼴(남녀 나누기 · 기준 N명)을 담지 못한다:
            # 그 꼴로 집계한 표를 찾게 넘긴다
            correction._hard_ungrounded(parsed, missed)
            parsed["gate_reasons"] = [missed]
            flow.add("사전 게이트", "넘김", missed)
            # 표 경로가 값을 내지 못해 이 답이 남으면 물은 꼴과 다른 점을 밝힌다
            for leaf in indicator_values._leaves(result):
                leaf["notes"] = [*(leaf.get("notes") or []), _MISS_NOTES[missed.split(":")[0]]]
        settings = get_settings()
        # 사전 지름길 (D1): 질문에 지표 이름이 글자로 없어 '근거 없음'이 된 것은 바로 넘기지 않고
        # 사전 게이트가 조건을 검사한다. 조건을 모두 담았으면 사전 답을 둔다
        shortcut = parsed.get("grounded") is False and parsed.get("ungrounded_by") == "name"
        changed = result.get("changed_condition") or {}
        age_changed = changed.get("name") == "연령"
        gate = (
            settings.binding_dict_gate
            and (parsed.get("grounded") is not False or shortcut)
            and not parsed.get("movement_route")
            and not parsed.get("cross")
            and (not changed or age_changed)
        )
        if (gate or settings.binding_dict_shadow) and result.get("status") == "ok" and question:
            from app.services.table_binding import dict_binding

            # 지표 여럿을 지표마다 계산한 답은 물은 대상마다 그 지표의 표에 견준다
            check = (
                dict_binding.shadow_each
                if result.get("split_by") == "indicator"
                else dict_binding.shadow
            )
            if (rec := await check(question, parsed, result)) is not None:
                trace["dict_binding"] = rec
                if gate and rec.get("decision") == dict_binding.HAND_OFF:
                    parsed["grounded"] = False
                    parsed["gate_reasons"] = rec.get("reasons") or []
                    if rec.get("other_cell"):
                        parsed["other_cell"] = True
                    flow.add("사전 게이트", "넘김", " · ".join(parsed["gate_reasons"])[:200])
                    if age_changed:
                        if requested := rec.get("requested_indicator"):
                            parsed["indicator"] = requested
                        result = {"status": "unknown_indicator", "indicator": parsed["indicator"]}
                elif gate and shortcut and rec.get("decision") == dict_binding.KEEP:
                    # 조건은 다 이어졌다. 뜻이 같은 통계인지 한 번 더 (귀화 허가 ↔ 귀화자 수)
                    meaning = await dict_binding.same_meaning(
                        question,
                        rec.get("understanding") or {},
                        indicators.spec(parsed.get("indicator") or ""),
                    )
                    trace["dict_meaning"] = meaning
                    if meaning and meaning["same"] is False:
                        parsed["grounded"] = False
                        parsed["gate_reasons"] = [f"대상이 사전 지표와 다름: {meaning['why']}"]
                        flow.add("사전 지름길", "넘김", parsed["gate_reasons"][0][:200])
                    else:
                        parsed["grounded"] = True
                        parsed["dictionary_shortcut"] = True
                        why = f" · 뜻 같음: {meaning['why']}" if meaning else ""
                        flow.add("사전 지름길", "사전 답 유지", f"조건을 모두 담음{why}"[:200])
    return {
        "status": result.get("status"),
        "answer": f"{wording.summary(result)}\n\n{wording.render(result)}".strip(),
        "parsed": substitute.applied_conditions(parsed, result),
        "result": result,
        "sources": wording.sources(result),
        "trace": trace,
    }


UNIT_BASE = re.compile(r"(\d[\d,]*)\s*명당")
SEX_MISS = "남녀를 나눠 물었는데 사전 표에 성별 구분이 없음"
BASE_MISS = "기준 인원이 다름"
_MISS_NOTES = {
    SEX_MISS: "이 통계의 기본 표에는 성별 구분이 없어 남녀를 나누지 못하고 전체 값으로 답했습니다",
    BASE_MISS: "물은 기준 인원과 이 통계의 기준 인원이 달라 이 통계의 기준으로 답했습니다",
}


def _dictionary_misses(question, parsed):
    """사전 지표의 표로는 낼 수 없는 꼴을 물었는가 (이유 문장, 없으면 None).
    - 남녀를 나눠 물었는데 사전 표에 성별 구분이 없다 (남녀를 말없이 합친 값이 된다)
    - 기준 N명당을 물었는데 사전 지표의 기준이 다르다 (인구 10만 명당 ↔ 1,000명당)"""
    sp = indicators.spec(parsed.get("indicator") or "")
    if sp is None or parsed.get("cross") or parsed.get("indicators"):
        return None
    if (
        parsed.get("split_sex")
        and parsed.get("type") in computing.SEX_SPLIT_KINDS
        and sp["name"] not in computing.NO_SEX_SPLIT
        and sp.get("method") == "lookup"
        and not any(s.get("by_sex") for s in sp.get("sources") or [])
    ):
        return SEX_MISS
    asked = patterns.asked_base(question)
    own = UNIT_BASE.search(sp.get("unit") or "")
    # 출생성비의 기준 인원은 계산이 바꿔 낸다 (birth_ratio_base)
    rebased = parsed.get("birth_ratio_base") is not None
    if asked and own and not rebased and asked != int(own[1].replace(",", "")):
        return f"{BASE_MISS}: {asked:,}명당을 물었는데 사전 지표는 {own[1]}명당"
    return None


def flow_result(result):
    tbl = ",".join(s.get("tbl_id") or "" for s in wording.sources(result))[:60]
    if result.get("status") == "ok":
        value = result.get("value")
        shown = f"값={value}{result.get('unit') or ''}" if value is not None else "값 여러 개"
        return f"{result.get('indicator') or ''} {shown} 표={tbl or '-'}".strip()
    return str(result.get("reason") or result.get("indicator") or "")
