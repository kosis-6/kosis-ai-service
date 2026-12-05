from __future__ import annotations

import asyncio
import re
from collections.abc import Callable

from app.core.config import get_settings
from app.prompts.qa import FOLLOW_SYSTEM, RESTATE_SYSTEM
from app.services import qa
from app.services.ask import ask_session, periods
from app.services.ask import conditions as ask_conditions
from app.services.ask.answers import turn_answer
from app.services.ask.followups import (
    turn_inheritance,
    turn_measure_changes,
    turn_region_changes,
    turn_subject,
)
from app.services.ask.turns import turn_request_kinds, turn_responses, turn_summary
from app.services.language import timeref
from app.services.observability import flow
from app.services.statistics import indicators


def parse_delta(raw: str) -> dict:
    objects = qa._json_objects(raw)
    data = objects[0] if objects else {}
    kind = data.get("request_type")
    changes = data.get("changes") if isinstance(data.get("changes"), dict) else {}
    unclear = data.get("unclear")
    unclear = unclear.strip() if isinstance(unclear, str) and unclear.strip() else None
    if kind not in (
        turn_request_kinds.CHANGE,
        turn_request_kinds.CHART,
        turn_request_kinds.SUMMARY,
        turn_request_kinds.NEW,
        turn_request_kinds.REPORT,
        ask_session.STANDALONE,
    ):
        kind = turn_request_kinds.NEW
    if kind == ask_session.STANDALONE:
        return {"request_type": kind, "changes": {}, "chart": None, "unclear": None}
    chart = data.get("chart") if data.get("chart") in ask_session.CHART_VIEWS else None
    changes = dict(changes)
    for key in ("type", "chart"):
        value = changes.get(key)
        if key in changes and (
            key == "chart" or not (isinstance(value, str) and value in ask_conditions.TYPES)
        ):
            changes.pop(key)
            chart = chart or (value if value in ask_session.CHART_VIEWS else None)
    if "ages" in changes and not _valid_age_ranges(changes["ages"]):
        changes.pop("ages")
    if kind == turn_request_kinds.CHANGE and not changes and not unclear:
        kind = turn_request_kinds.CHART if chart else turn_request_kinds.NEW
    return {"request_type": kind, "changes": changes, "chart": chart, "unclear": unclear}


def _valid_age_ranges(ages: object) -> bool:
    return (
        isinstance(ages, list)
        and bool(ages)
        and all(
            isinstance(band, list)
            and len(band) == 2
            and type(band[0]) is int
            and band[0] >= 0
            and (band[1] is None or (type(band[1]) is int and band[1] >= band[0]))
            for band in ages
        )
    )


RESTATE_RELATIONS = ("followup", "new", "unclear", turn_request_kinds.REPORT)


RELATIVE_WORD = re.compile(r"(?:작년|지난해|재작년|올해|금년)(?:에|의|은|는)?\s*")


async def restate(state: dict, question: str, trace: dict) -> dict:
    """직전 대화를 보고 이어 묻는 말을 혼자 서는 질문으로 복원한다.

    FOLLOW_LLM이 gemma인데 호출이 실패하거나 JSON을 내지 않으면 같은 프롬프트로 HCX에 한 번 더
    묻는다.

    Args:
        state: 직전 질문, 조건, 답을 담은 대화 상태.
        question: 이어 묻는 말.
        trace: LLM 원문을 남길 dict.

    Returns:
        relation, question, why를 담은 dict. 읽지 못하면 relation은 빈 문자열.
    """
    recent = state.get("recent") or []
    system = (
        RESTATE_SYSTEM.replace("{PREV_QUESTION}", recent[-1] if recent else "(없음)")
        .replace("{STATE}", turn_summary.state_text(state["conditions"], state["sources"]))
        .replace("{LAST}", turn_summary.last_text(state.get("last")))
        .replace("{EARLIER}", turn_summary.earlier_text(turn_summary.earlier_turns(state)))
    )
    raw = await follow_json(
        question,
        system,
        trace,
        "restate",
        "이어 묻기 판단",
        usable=lambda raw: bool(parse_restate(raw)["relation"]),
    )
    return parse_restate(raw)


def follow_enabled() -> bool:
    """이어 묻기 · 되묻기 답을 LLM으로 다시 쓸 수 있는가."""
    settings = get_settings()
    return settings.follow_restate and (
        settings.follow_llm == "hcx" or bool(settings.gemma_base_url.strip())
    )


async def follow_json(
    question: str,
    system: str,
    trace: dict,
    key: str,
    step: str,
    usable: Callable[[str], bool] | None = None,
) -> str:
    """FOLLOW_LLM에 묻고, gemma가 실패하거나 쓸 수 없는 답을 내면 HCX에 한 번 더 묻는다.

    Args:
        question: 사용자 메시지.
        system: 시스템 프롬프트.
        trace: LLM 원문을 `{key}_raw`(gemma 원문은 `{key}_gemma_raw`)로 남길 dict.
        key: trace 이름 앞부분.
        step: 처리 흐름에 남길 단계 이름.
        usable: 원문을 쓸 수 있는지 보는 함수. JSON이어도 relation이 틀리면 False를 내게 한다.
            없으면 JSON이 있는지만 본다.

    Returns:
        LLM 원문. HCX도 실패하면 예외를 그대로 낸다. HCX 답은 쓸 수 없어도 그대로 돌려준다.
    """
    gemma = get_settings().follow_llm == "gemma"
    try:
        raw = await ask_session._follow_chat(question, system)
    except Exception as e:
        if not gemma:
            raise
        ask_session.logger.warning("%s Gemma 실패 → HCX로 다시: %s", step, e)
        raw, why = None, f"{type(e).__name__}: {e}"
    else:
        why = "JSON 없음" if not qa._json_objects(raw or "") else "쓸 수 없는 답"
    if gemma and (raw is None or not (usable or _has_json)(raw)):
        trace[f"{key}_gemma_raw"] = raw
        flow.add(step, "HCX로 다시", f"Gemma {why}"[:200])
        raw = await ask_session._chat(question, system)
    trace[f"{key}_raw"] = raw
    return raw


def _has_json(raw: str) -> bool:
    return bool(qa._json_objects(raw or ""))


def parse_restate(raw: str) -> dict:
    objects = qa._json_objects(raw)
    data = objects[0] if objects else {}
    relation = str(data.get("relation") or "").strip().lower()
    restored = data.get("question")
    used = data.get("used_turns")
    return {
        "relation": relation if relation in RESTATE_RELATIONS else "",
        "question": " ".join(restored.split()) if isinstance(restored, str) else "",
        "why": str(data.get("why") or "").strip(),
        "used_turns": sorted(
            {n for n in used if type(n) is int and n < 0} if isinstance(used, list) else set()
        ),
    }


def verify_restate(r: dict, conditions: dict, question: str) -> tuple[str, str, str]:
    """Gemma가 고른 관계와 문장을 그대로 쓴다.

    새 질문에는 사용자 말을 그대로 쓰고, 이어 묻기에서는 상대 시점('작년' · '최근 N년')만 코드로
    연도를 정한다. 앞 조건을 덧붙이거나 Gemma 판단을 뒤집지 않는다. 앞선 대화에서 가져온
    턴(used_turns)은 처리 흐름에 남기기만 한다.
    """
    relation, restored = r.get("relation") or "", r.get("question") or ""
    if relation == "unclear":
        return relation, "", ""
    if relation == "new":
        return relation, question, ""
    if not relation or not restored:
        return "new", question, "복원 못 읽음 → 새 말 그대로"
    if used := r.get("used_turns"):
        flow.add("이어 묻기 판단", "앞선 대화 참고", f"턴 {used}")
    if (n := periods.recent_years(question)) and not turn_subject.names_indicator(question, {}):
        bare = re.sub(r"\d{4}\s*년\s*(?:부터|에서|~|까지|과|와|이랑|에)?\s*", "", restored)
        bare = re.sub(r"최근\s*\d{1,2}\s*년\s*(?:간|동안|치)?\s*", "", bare)
        bare = re.sub(r"\s{2,}", " ", bare).strip()
        return relation, f"최근 {n}년 {bare}", f"상대 기간은 코드로 최근 {n}년"
    if year := periods.follow_year(question, conditions):
        if re.search(r"\d{4}\s*년", restored):
            restored = re.sub(r"\d{4}(\s*년)", lambda m: f"{year}{m[1]}", restored, count=1)
        else:
            bare = RELATIVE_WORD.sub("", restored).strip()
            restored = f"{year}년 {bare}"
        return relation, restored, f"상대 시점은 코드로 {year}년"
    return relation, restored, ""


RESTATE_UNCLEAR = "앞 대화에서 무엇을 가리키는지 알 수 없습니다."
RESTATE_FAILED = "지금은 앞 질문에 어떻게 이어지는지 판단하지 못했습니다."
UNRESOLVED = "unresolved_followup"


EARLIER_SAID = "앞서 판단하지 못한 말"
NOW_SAID = "지금 한 말"


def restate_message(earlier: list[str], question: str) -> str:
    """복원에 넘길 사용자 메시지.

    앞서 판단하지 못한 말은 지금 말과 한 줄로 붙이지 않고 따로 적는다. '2023년은? 서울은?'처럼
    붙이면 모델이 '서울은?'을 지역을 더하는 말로 읽는다.
    """
    if not earlier:
        return question
    return "\n".join([*(f"{EARLIER_SAID}: {w}" for w in earlier), f"{NOW_SAID}: {question}"])


def unresolved_words(state: dict | None) -> list[str]:
    """두 모델이 모두 읽지 못해 되물었던 이어 묻는 말들. 없으면 빈 목록."""
    pending = (state or {}).get("pending") or {}
    return list(pending.get("words") or []) if pending.get("missing") == "followup" else []


def restate_outcome(r: dict, raw: str | None) -> str:
    """복원 결과를 어떻게 쓸지 정한다.

    Args:
        r: 읽은 복원 결과.
        raw: LLM이 낸 원문.

    Returns:
        "ok", "unclear", "failed" 중 하나나 보고서 요청. unclear는 가리키는 대상을 찾지 못해 되물을
        때, failed는 호출에 실패했거나 형식이 틀려 기존 경로로 갈 때다.
    """
    if not qa._json_objects(raw or "") or not r.get("relation"):
        return "failed"
    if r.get("relation") == turn_request_kinds.REPORT:
        return turn_request_kinds.REPORT
    if r.get("relation") == "new":
        return "ok"
    if r.get("relation") == "unclear" or not r.get("question"):
        return "unclear"
    return "ok"


async def _sure_rule(state: dict, question: str) -> str | None:
    """LLM 복원보다 먼저 쓸 확실한 코드 규칙이 이 말을 잡는지 본다.

    비율 후속, 지역만 바꾸기, 구별로와 연도만 바꾸기 같은 규칙을 기존 경로와 같은 조건으로 본다.
    구성비로는 틀릴 수 있어 넣지 않는다. 거절된 조건을 이어받지 않게 직전 답이 정상일 때만 쓴다.

    Returns:
        규칙 이름. 잡는 규칙이 없으면 None.
    """
    if (state.get("last") or {}).get("status") != "ok" or turn_region_changes.composition_request(
        question
    ):
        return None
    if qa.BIRTH_RATIO_OPPOSITE.get(state["conditions"].get("indicator")):
        if turn_measure_changes.BIRTH_RATIO_REVERSE_REPLY.fullmatch(question):
            return "출생성비 반대로"
        if turn_measure_changes.BIRTH_RATIO_COUNT_REPLY.fullmatch(question):
            return "출생성비 기준 인원"
    if periods.YEAR_ONLY_REPLY.fullmatch(question):
        return "연도만"
    if periods.month_reply(question):
        return "달만"
    if await asyncio.to_thread(turn_measure_changes.ratio_followup, question, state):
        return "비율 후속"
    if await asyncio.to_thread(
        turn_region_changes.region_split_changes, question, state["conditions"]
    ):
        return "구별로"
    if await asyncio.to_thread(
        turn_region_changes.region_only_changes, question, state["conditions"]
    ):
        return "지역만"
    if not turn_subject.names_indicator(question, {}) and any(
        r["kind"] == "span_until" for r in timeref.find(question)
    ):
        return "끝 연도 기간"
    return None


async def _restated(state: dict, question: str) -> tuple[dict, dict, str | None] | None:
    """이어 묻는 말을 LLM으로 복원해 이어 묻기인지 새 질문인지 정하고 답한다.

    FOLLOW_LLM과 HCX가 모두 실패하거나 쓸 수 없는 답을 내면, 지표를 말하지 않은 짧은 말
    ('2023년은?')은 직전 정상 조건을 그대로 두고 되묻는다. 이 말은 다음 턴 복원 때 함께 넘긴다.
    지표를 말한 질문은 앞 조건을 잇지 않고 사용자 말 그대로 새 질문으로 답한다.

    Returns:
        답, 조건 출처, 안내 문장.
    """
    trace: dict = {}
    earlier = unresolved_words(state)
    said_all = " ".join([*earlier, question])
    try:
        r = await ask_session.restate(state, restate_message(earlier, question), trace)
    except Exception:
        ask_session.logger.exception("이어 묻기 복원 실패")
        r = {"relation": "", "question": "", "why": "호출 실패"}
    outcome = restate_outcome(r, trace.get("restate_raw"))
    if outcome == "failed":
        raw = trace.get("restate_raw")
        said = f"원문: {raw}" if raw else r.get("why") or "응답 없음"
        if not turn_subject.names_indicator(question, {}):
            flow.add("이어 묻기 판단", "실패", f"{said} → 앞 조건을 두고 되묻기")
            res = turn_responses._unclear(state, RESTATE_FAILED)
            res["trace"] = {"restate": {**r, **trace}, UNRESOLVED: [*earlier, question]}
            return res, state["sources"], None
        flow.add("이어 묻기 판단", "실패", f"{said} → 새 질문으로")
        return await _as_new(question)
    if outcome == turn_request_kinds.REPORT and await asyncio.to_thread(
        turn_inheritance.asks_new_numbers, question, state.get("answered")
    ):
        flow.add("이어 묻기 판단", "report 아님", "지표 · 연도를 말함 → 새 질문으로")
        return await _as_new(question)
    if outcome == turn_request_kinds.REPORT:
        flow.add(
            "이어 묻기 판단",
            turn_request_kinds.REPORT,
            r.get("why") or "지금까지의 답을 묶어 달라는 말",
        )
        return await ask_session._talk_summary(state, question)
    if outcome == "unclear":
        r = {**r, "relation": "unclear"}
    previous = state["conditions"]
    relation, restored, note = await asyncio.to_thread(verify_restate, r, previous, question)
    flow.add("이어 묻기 판단", relation, " · ".join(x for x in (restored, r.get("why"), note) if x))
    if relation == "unclear":
        res = turn_responses._unclear(state, RESTATE_UNCLEAR)
        res["trace"] = {"restate": {**r, "note": note, **trace}}
        return res, state["sources"], None
    res, sources, notice = await ask_session._new(restored, None)
    res["request_type"] = (
        turn_request_kinds.CHANGE if relation == "followup" else turn_request_kinds.NEW
    )
    res["question"] = restored
    if relation == "followup":
        res[turn_answer.READ_AS] = restored
        applied = ask_conditions.effective(res.get("parsed") or {}, res.get("result") or {})
        sources = await asyncio.to_thread(
            ask_conditions.restate_sources, said_all, previous, applied, sources
        )
        inherited = ask_conditions.inherited_notice(applied, sources, previous)
        notice = " ".join(filter(None, (notice, inherited))) or None
    if isinstance(res.get("trace"), dict):
        res["trace"]["restate"] = {**r, "note": note, "asked": question, **trace}
    return res, sources, notice


async def _as_new(question: str) -> tuple[dict, dict, str | None]:
    """앞 조건을 잇지 않고 사용자 말 그대로 새 질문으로 답한다."""
    res, sources, notice = await ask_session._new(question, None)
    res["request_type"], res["question"] = turn_request_kinds.NEW, question
    return res, sources, notice


async def extract(state: dict, question: str, trace: dict) -> dict:
    system = (
        FOLLOW_SYSTEM.replace(
            "{STATE}", turn_summary.state_text(state["conditions"], state["sources"])
        )
        .replace("{LAST}", turn_summary.last_text(state.get("last")))
        .replace("{INDICATORS}", ", ".join(indicator_names(state["conditions"])))
    )
    raw = await ask_session._chat(question, system)
    trace["follow_raw"] = raw
    return parse_delta(raw)


def indicator_names(conditions: dict) -> list[str]:
    names = list(indicators.specs())
    current = conditions.get("indicator")
    if conditions.get("dynamic_spec") and current and current not in names:
        names.append(current)
    return names
