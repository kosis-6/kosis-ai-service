"""계산 응답과 출처를 적용하고 누락된 조회 결과를 보완한다."""

from __future__ import annotations

from typing import Literal

from app.core.config import get_settings
from app.services import qa
from app.services.ask import ask_session
from app.services.ask.answers import turn_table_values
from app.services.ask.turns import turn_request_kinds
from app.services.calculation import multi_indicator
from app.services.language.josa import josa
from app.services.observability import flow
from app.services.presentation import answer_summary, charts, figure
from app.services.qa import asked as asked_mod
from app.services.retrieval import table_guide
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator

# 다음 처리 단계가 판단에 사용하는 기록은 바뀐 답의 기록으로만 남긴다.
# 옮기면 답이 바뀔 수 있어 새 답의 것만 둔다
_DECIDING_TRACE_KEYS = frozenset(
    {
        "dynamic",
        "handoff",
        "answer_judge",
        "refusal",
        "restate",
        "instruction_request",
        "plan_cache",
        "plan_cache_candidates",
        "by",
        "repick",
        "_partial",
        "dynamic_kept",
        "search_session_id",
    }
)


# 차트 · 카드를 붙이는 때: 늘 · 되묻기가 아니면 · 값이 ok 일 때만(아니면 차트 None) · 안 붙임
Attach = Literal["always", "unless_clarify", "if_ok", "never"]


def _swap_answer(
    res: dict, new: dict, asked: str, *, sid: str | None = None, trace: dict | None = None
) -> None:
    """res 를 새 답으로 갈아 끼운다 (res 를 바꾸고 None). 질문 종류(request_type)는 그대로 둔다.
    차트 · 카드는 붙이지 않는다 (붙이려면 _replace_answer).
    sid    있으면 search_session 으로 넣는다 (다음 턴이 표 찾기를 이어받게)
    trace  주면 그 기록으로 둔다 (표 목록 답처럼 새 답에 요청 기록을 붙일 때).
           안 주면 새 답의 기록을 쓰되, 새 답에 기록이 없으면 빈 기록에서 시작한다.
    어느 쪽이든 앞 기록에만 있는 키(질문 해석 · replaced 등)는 채워 넣는다. 계산 단계가 표마다
    따로 만든 기록(sub)을 새 답이 들고 와 앞 단계 기록이 사라지던 것을 막는다.
    판단에 읽는 키(_DECIDING_TRACE_KEYS)는 채우지 않는다 (답이 바뀌지 않게)"""
    kind, before = res.get("request_type"), res.get("trace")
    res.clear()
    res.update(new)
    if trace is not None:
        res["trace"] = trace
    elif "trace" not in res and isinstance(before, dict):
        res["trace"] = {}
    after = res.get("trace")
    if isinstance(before, dict) and isinstance(after, dict) and after is not before:
        for key, value in before.items():
            if key not in _DECIDING_TRACE_KEYS:
                after.setdefault(key, value)
    res["request_type"], res["question"] = kind, asked
    if sid is not None:
        res["search_session"] = sid


async def _replace_answer(
    res: dict,
    new: dict,
    asked: str,
    *,
    sid: str | None = None,
    chart: Attach = "always",
    cards: Attach = "always",
    trace: dict | None = None,
) -> None:
    """_swap_answer 로 갈아 끼우고 차트 · 카드를 붙인다 (chart · cards 는 붙이는 때)"""
    _swap_answer(res, new, asked, sid=sid, trace=trace)

    def wanted(when: Attach) -> bool:
        if when == "unless_clarify":
            return not res.get("clarification")
        if when == "if_ok":
            return (res.get("result") or {}).get("status") == "ok"
        return when == "always"

    if wanted(chart):
        res["chart"] = charts.build(res.get("result"))
    elif chart == "if_ok":
        res["chart"] = None
    if wanted(cards):
        await ask_session._attach_cards(res, asked)


async def _attach_cards(res: dict, asked: str) -> None:
    try:
        cards = await table_guide.cards_for(asked, res.get("sources") or [])
    except Exception:
        ask_session.logger.exception("통계표 카드 만들기 실패")
        cards = []
    if cards:
        res["tables"] = {"status": "ok", "recommendations": cards}


DICTIONARY_ANSWERED = (
    "ok",
    "out_of_range",
    "missing_data",
    "no_region_level",
    "region_not_in_year",
    "missing_region",
)


async def _each_instead(res: dict, question: str) -> dict | None:
    """거절 사유 분류가 '함께 집계한 표 없음'으로 보고 두 조건을 각각 묻는 질문을 냈으면 조건마다의
    값을 새로 계산해 나란히 보인다 (multi_indicator.each_instead). 계산하지 못하면 None"""
    picked = (res.get("trace") or {}).get("refusal_reason") or {}
    parts = picked.get("parts") or []
    if len(parts) < 2:
        return None
    answers = []
    for part in parts:
        sub, _, _ = await ask_session._new(part, None)
        answers.append((part, sub))
    trace = res.setdefault("trace", {})
    done = multi_indicator.each_instead(question, res.get("parsed") or {}, answers, trace, parts)
    if done is None:
        return None
    flow.add("함께 집계한 표 없음", "조건마다의 값", " · ".join(parts))
    return {**res, **done, "request_type": res.get("request_type"), "question": res.get("question")}


async def _also_answer(
    parsed: dict, asked: str, sid: str, user_id: int | None, trace: dict
) -> tuple[dict | None, dict | None]:
    """함께 물은 지표(parsed['also_asked']) 하나만 계산한다. (계산한 답, 통계표 찾기 결과)"""
    also = parsed["also_asked"]
    question = qa.measure_question(asked, also)
    target = {"span": also, "unsaid_age": not multi_indicator.says_age(question)}
    sub = multi_indicator.target_parsed(parsed, target)
    if not target["unsaid_age"] and parsed.get("also_asked_ages"):
        sub.update(parsed["also_asked_ages"])
    computed = found = None
    try:
        computed = await dynamic_indicator.cached_answer(question, sub, trace)
        if computed is None:
            found = await table_guide.find_tables(question, sid, None, user_id)
            computed = await dynamic_indicator.compute_from_handoff(question, sub, found, trace)
    except Exception:
        ask_session.logger.exception("함께 물은 지표의 바로 계산 실패: %s", also)
    trace["also_asked"] = {
        "term": also,
        "question": question,
        "by": (computed or {}).get("status") or (found or {}).get("status"),
    }
    return computed, found


async def _with_also_asked(
    res: dict, parsed: dict, asked: str, sid: str, user_id: int | None, trace: dict
) -> bool:
    also = parsed["also_asked"]
    computed, found = await ask_session._also_answer(parsed, asked, sid, user_id, trace)
    pair = [(parsed.get("indicator") or "", dict(res)), (also, computed)]
    both = (
        multi_indicator.side_by_side(asked, parsed, pair, trace)
        if _one_indicator(computed)
        else None
    )
    if both is None:
        res["answer"] = f"{res.get('answer') or ''}\n※ {_also_asked_note(also, found)}"
        res["also_missing"] = also  # 한쪽만 답함: 보고서에 담지 않는다 (figure.reportable)
        return False
    await _replace_answer(res, both, asked, sid=sid)
    return True


async def _fill_asked(res: dict, state: dict | None, asked: str, user_id: int | None) -> bool:
    """질문 분해(services/qa/asked.py)가 센 대상 가운데 사전 답에 없는 것을 채운다 (2단계).
    범위 안인데 빠진 대상은 그 대상만 통계표로 계산해 나란히 놓고(함께 물은 지표와 같은 길),
    범위 밖 대상은 표를 찾지 않고 '제공 범위 밖'이라고 알린다 (보고서에는 담지 않는다).
    계획이 없거나 나란히 놓는 결합이 아니거나 복합 질문의 답이면 False (지금 경로).
    사전 답의 지표를 확인하지 못했으면(ungrounded) 채우지 않고 False: 통계표로 질문 전체를 다시
    계산하는 길(_dynamic_instead)이 먼저다. 미덥지 않은 답에 지표를 붙이거나 빼서 내보내지 않게.
    11/29: '1인 가구 수랑 월평균 가구 소득'이 소득을 말없이 빼고 담을 수 있는 답이 됐고,
    '출생아 수랑 난임 시술 건수'는 범위 밖 지표를 찾느라 LLM 을 13번 불렀다"""
    parsed = res.get("parsed") or {}
    if (
        res.get("status") != "ok"
        or res.get("request_type") != turn_request_kinds.NEW
        or parsed.get("composite")
    ):
        return False
    if turn_table_values.ungrounded(res):
        return False
    try:
        need = await asked_mod.gap(asked, parsed, res.get("result"))
    except Exception:
        ask_session.logger.exception("질문 분해로 빠진 대상 찾기 실패")
        return False
    if need and need.get("same_one"):
        res.setdefault("trace", {})["asked_gap"] = need  # 이름만 다른 같은 대상으로 봤다
    if need and need.get("same"):
        # 글자 · 규칙은 다르다 했지만 뜻으로 같은 대상인지 물은 짝 (ASKED_SAME_LLM): 빠진 것이
        # 없어도 무엇을 같다 · 다르다고 봤는지 남긴다
        res.setdefault("trace", {})["asked_same"] = need["same"]
        flow.add(
            "질문 분해",
            "뜻 맞추기",
            " · ".join(
                f"'{x['span']}' {'=' if x['answered'] else '≠'} {x['answer']}" for x in need["same"]
            )[:200],
        )
    if not need or not (need["missing"] or need["out"] or need.get("extra")):
        return False
    trace = res.setdefault("trace", {})
    trace["asked_gap"] = need
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    also = parsed.get("also_asked")
    # 질문 이해가 '함께 물은 지표'로 읽은 낱말이 범위 밖 대상이면 표를 찾지 않는다
    if also and asked_mod.said(also, need["out"]):
        parsed["also_asked"] = None
    limit = max(0, get_settings().asked_fill_max)
    spans, over = need["missing"][:limit], need["missing"][limit:]
    if spans or need.get("extra"):
        await _fill_missing(res, parsed, asked, sid, user_id, trace, spans, need.get("extra") or [])
    if over:
        # 한도를 넘은 대상은 계산하지 않는다. 말없이 빠지지 않게 알린다
        trace["asked_over"] = over
        res["answer"] = f"{res.get('answer') or ''}\n※ {_over_limit_note(over, limit)}"
        res["also_missing"] = res.get("also_missing") or over[0]
    if need["out"]:
        res["answer"] = f"{res.get('answer') or ''}\n※ {asked_mod.out_note(need['out'])}"
        if isinstance(res.get("result"), dict):
            res["result"]["left_out"] = need["out"]
        res["also_missing"] = res.get("also_missing") or need["out"][0]
        res["reportable"] = False
        res["unreportable"] = figure.ALSO_MISSING
    said = f"빠진 대상 {need['missing']} · 범위 밖 {need['out']}"
    if need.get("extra"):
        said += f" · 묻지 않아 뺀 지표 {need['extra']}"
    flow.add("질문 분해", "채움", said[:200])
    await ask_session._attach_cards(res, asked)
    return True


async def _fill_missing(
    res: dict,
    parsed: dict,
    asked: str,
    sid: str,
    user_id: int | None,
    trace: dict,
    spans: list[str],
    drop: list[str] | None = None,
) -> None:
    """빠진 대상을 하나씩 계산해, 지금 답의 지표별 값과 함께 한 번에 나란히 놓는다.
    - 지금 답이 이미 지표마다 나눈 답이면 그 값들을 펼쳐 놓는다 (합친 답을 다시 합쳐 답 안에
      답이 들어가지 않게)
    - 묻지 않은 것이 확실한 지표(drop, asked.gap 의 extra)는 펼친 값에서 뺀다. 다 빠지면 빼지 않는다
    - 계산한 칸이 지금 답의 칸과 같으면 이름만 달랐던 같은 지표다: 다시 놓지 않는다
    - 계산하지 못한 대상은 답 끝에 알리고 보고서에 담지 않는다"""
    base = res.get("result") or {}
    if base.get("split_by") == "indicator":
        have = [
            (str(p.get("indicator") or p.get("subject") or ""), {"status": "ok", "result": p})
            for p in base.get("split") or []
            if p.get("status") == "ok"
        ]
    else:
        have = [(parsed.get("indicator") or "", dict(res))]
    drop = drop or []
    kept = [h for h in have if h[0] not in drop] if base.get("split_by") == "indicator" else have
    dropped = bool(kept) and len(kept) < len(have)
    if dropped:
        trace["asked_dropped"] = [name for name, _ in have if name in drop]
        have = kept
    cells = {multi_indicator._cell_key(r["result"]) for _, r in have}
    values: dict[tuple, list[str]] = {}
    for name, r in have:
        if v := _value_key(r.get("result") or {}):
            values.setdefault(v, []).append((r.get("result") or {}).get("indicator") or name)
    added: list[tuple[str, dict]] = []
    missed: list[tuple[str, dict | None]] = []
    for span in spans:
        computed, found = await ask_session._also_answer(
            {**parsed, "also_asked": span}, asked, sid, user_id, trace
        )
        if not _one_indicator(computed):
            missed.append((span, found))
            continue
        cell = multi_indicator._cell_key((computed or {}).get("result") or {})
        if cell and cell in cells:
            trace.setdefault("asked_same_cell", []).append(span)
            continue
        value = _value_key((computed or {}).get("result") or {})
        new_names = [span, ((computed or {}).get("result") or {}).get("indicator")]
        if value and any(not _surely_other(new_names, n) for n in values.get(value, [])):
            # 표는 달라도 같은 지역 · 같은 해의 같은 값이다: 두 번 말하지 않는다. 서로 다른 사전
            # 지표(출생아 수 5명 · 사망자 수 5명)는 숫자가 같아도 다른 값이라 둘 다 남긴다
            trace.setdefault("asked_same_value", []).append(span)
            continue
        cells.add(cell)
        if value:
            values.setdefault(value, []).append(new_names[1] or span)
        added.append((span, computed))
    both = (
        multi_indicator.side_by_side(asked, parsed, [*have, *added], trace, allow_partial=True)
        if added or dropped
        else None
    )
    if both is not None:
        await _replace_answer(res, both, asked, sid=sid)
    for span, found in missed:
        res["answer"] = f"{res.get('answer') or ''}\n※ {_also_asked_note(span, found)}"
        res["also_missing"] = res.get("also_missing") or span


def _value_key(result: dict) -> tuple | None:
    """값 하나짜리 답의 (지역, 연도, 단위, 값). 값이 하나가 아니면(추이 · 순위 · 나눈 답) None"""
    value = result.get("value")
    if isinstance(value, bool) or not isinstance(value, int | float) or result.get("series"):
        return None
    return (result.get("region"), result.get("year"), result.get("unit"), round(float(value), 4))


def _surely_other(new_names: list[str | None], answered: str | None) -> bool:
    """새로 구한 값(물은 구절 · 그 값의 지표 이름)과 이미 답한 지표가 서로 다른 사전 지표인가.
    한쪽이라도 사전 이름이 아니면(표 경로가 지은 이름 · 일상어) 모른다 → False"""
    from app.agent import plan as planner

    have = planner.dict_name(answered)
    if not have:
        return False
    return any((name := planner.dict_name(n)) and name != have for n in new_names if n)


def _over_limit_note(spans: list[str], limit: int) -> str:
    said = josa(", ".join(f"'{s}'" for s in spans), "은는")
    return (
        f"함께 물은 {said} 이번 답에 넣지 못했습니다 "
        f"(빠진 지표는 한 번에 {limit}개까지 계산합니다). 따로 물어봐 주세요."
    )


def _also_asked_note(also: str, found: dict | None) -> str:
    said = josa(f"'{also}'", "은는")
    recs = (found or {}).get("recommendations") or []
    if (found or {}).get("status") not in ("out_of_scope", None) and recs:
        where = f"'{recs[0].get('tbl_nm') or recs[0].get('tbl_id')}' 표에서 확인할 수 있습니다"
        return f"함께 물은 {said} 바로 계산하지 못했습니다 ({where})."
    return f"함께 물은 {said} 맞는 통계표를 찾지 못해 답에 넣지 못했습니다."


async def _axis_rank(asked: str, parsed: dict, trace: dict) -> dict | None:
    spec = indicators.spec(parsed.get("indicator") or "")
    if not spec or spec.get("method") != "lookup":
        return None
    q = {
        **parsed,
        "regions": parsed.get("regions") or ["전국"],
        "dynamic_spec": None,
    }
    step: dict = {"dynamic": []}
    for src in spec.get("sources") or []:
        try:
            part, _ = await dynamic_indicator._try(src["table"], None, asked, q, step, {})
        except Exception:
            ask_session.logger.exception("분류 순위 계산 실패 (%s)", src.get("table"))
            continue
        if (part or {}).get("status") == "ok" and part.get("answer"):
            trace["axis_rank"] = {"tbl_id": src["table"], "axis": parsed.get("rank_axis")}
            return part
    return None


def same_number(a: dict | None, b: dict | None) -> bool:
    """두 결과가 값 하나짜리이고 값 · 단위 · 연도가 같은가 (사전 답과 표 경로 답이 같은 숫자인지)"""
    if not a or not b or a.get("status") != "ok" or b.get("status") != "ok":
        return False
    va, vb = a.get("value"), b.get("value")
    if not isinstance(va, (int, float)) or not isinstance(vb, (int, float)):
        return False
    if a.get("unit") != b.get("unit") or a.get("year") != b.get("year"):
        return False
    return abs(float(va) - float(vb)) <= max(1e-9, 1e-6 * abs(float(va)))


def _numbers(result: dict | None) -> tuple | None:
    """결과의 숫자 모양: 값 하나 · 연도별 값 · 지역 순위 · 지역 비교 (단위 · 연도 포함)"""
    if not result or result.get("status") != "ok":
        return None
    head = (result.get("unit"), result.get("year"))
    if series := result.get("series"):
        return ("series", head, tuple((x.get("year"), x.get("value")) for x in series))
    if ranking := result.get("ranking"):
        return ("ranking", head, tuple((x.get("region"), x.get("value")) for x in ranking))
    if isinstance(values := result.get("values"), list) and values:
        return ("values", head, tuple((x.get("region"), x.get("value")) for x in values))
    return None


def same_numbers(a: dict | None, b: dict | None) -> bool:
    """두 결과의 숫자가 같은가: 값 하나, 연도별 값 · 순위 · 지역 비교는 숫자 줄 전체"""
    if same_number(a, b):
        return True
    na, nb = _numbers(a), _numbers(b)
    return na is not None and na == nb


def _source_tables(result: dict | None) -> frozenset:
    """결과가 값을 읽은 통계표들 (지표 · 지역마다 나눈 답은 부분마다)"""
    return frozenset(
        str(p.get("tbl_id") or p.get("source"))
        for p in qa._leaves(result or {})
        if p.get("tbl_id") or p.get("source")
    )


def same_answer(a: dict | None, b: dict | None) -> bool:
    """다시 계산한 답이 지금 답과 같은 답인가: 숫자가 같고 값을 읽은 통계표도 같다"""
    return same_numbers(a, b) and _source_tables(a) == _source_tables(b)


def _one_indicator(computed: dict | None) -> bool:
    return bool(
        computed
        and computed.get("status") == "ok"
        and not computed.get("clarification")
        and (computed.get("result") or {}).get("split_by") != "indicator"
    )


def _same_dictionary_table(parsed: dict, computed: dict | None, found: dict | None) -> str | None:
    spec = indicators.spec(parsed.get("indicator") or "")
    tables = {src.get("table") for src in (spec or {}).get("sources") or []}
    if not tables:
        return None
    picked: list[str | None] = []
    if computed:
        picked += [s.get("tbl_id") for s in computed.get("sources") or []]
        context = (computed.get("clarification") or {}).get("context") or {}
        picked.append(context.get("tbl_id"))
    elif found:
        picked += [r.get("tbl_id") for r in (found.get("recommendations") or [])[:1]]
    used = [t for t in picked if t]
    # 다른 표의 수를 사전 표의 수로 나눈 답('장애인 인구 ÷ 총인구')은 사전 답과 같은 계산이 아니다
    return used[0] if used and set(used) <= tables else None


def _attach_figure(res: dict) -> None:
    """대표 수치(figure)와 보고서에 담을 수 있는지(reportable)를 붙인다. 답은 바꾸지 않는다"""
    try:
        figs = figure.figures_of(res.get("result"), res.get("parsed")) or []
        # 지표 하나면 figure, 지표 여럿을 함께 물은 묶음이면 figures (지표마다 하나)
        res["figure"] = figs[0] if len(figs) == 1 else None
        res["figures"] = figs if len(figs) > 1 else None
        res["reportable"] = figure.reportable(res)
        res["unreportable"] = None if res["reportable"] else figure.why_not(res)
    except Exception:
        ask_session.logger.exception("대표 수치 만들기 실패")
        res["figure"], res["figures"], res["reportable"] = None, None, False


def _summary(result: dict | None) -> dict | None:
    try:
        return answer_summary.build(result)
    except Exception:
        ask_session.logger.exception("답변 요약 실패")
        return None
