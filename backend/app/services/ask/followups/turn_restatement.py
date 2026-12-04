"""LLM의 후속 질문 분류와 재작성 결과를 사용한다."""

from __future__ import annotations

import asyncio
import re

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
    # HCX가 그림 모양을 조건에 넣기도 한다 ("type": "bar" · "chart": "table"). 맞지 않는 type이
    # 남으면 apply_changes가 보는 방식을 다시 맞추는 단계(_retype)를 건너뛴다.
    # type 에 글자 대신 객체({"from": ..., "to": ...})를 넣기도 해서 글자일 때만 TYPES 와 비교한다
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
    """이어 묻기 LLM 복원 (FOLLOW_RESTATE): 직전 질문 · 조건 · 답을 주고 relation 과
    혼자 서는 완전한 질문을 받는다 → {"relation", "question", "why"}. 못 읽으면 relation 은 빈 글"""
    recent = state.get("recent") or []
    system = (
        RESTATE_SYSTEM.replace("{PREV_QUESTION}", recent[-1] if recent else "(없음)")
        .replace("{STATE}", turn_summary.state_text(state["conditions"], state["sources"]))
        .replace("{LAST}", turn_summary.last_text(state.get("last")))
    )
    raw = await ask_session._follow_chat(question, system)
    trace["restate_raw"] = raw
    return parse_restate(raw)


def parse_restate(raw: str) -> dict:
    objects = qa._json_objects(raw)
    data = objects[0] if objects else {}
    relation = str(data.get("relation") or "").strip().lower()
    restored = data.get("question")
    return {
        "relation": relation if relation in RESTATE_RELATIONS else "",
        "question": " ".join(restored.split()) if isinstance(restored, str) else "",
        "why": str(data.get("why") or "").strip(),
    }


def verify_restate(r: dict, conditions: dict, question: str) -> tuple[str, str, str]:
    """독립 질문에는 원문을 쓴다. 이어 묻기에서는 명시 조건과 복원한 기간을 확인한다."""
    relation, restored = r.get("relation") or "", r.get("question") or ""
    if relation == "unclear":
        return relation, "", ""
    if relation == "new":
        return relation, question, ""
    if not relation or not restored:
        return "new", question, "복원 못 읽음 → 새 말 그대로"
    said_indicators = {name for _, _, name in indicators.find_in_text(question) or []}
    restored_indicators = {name for _, _, name in indicators.find_in_text(restored) or []}
    if said_indicators - restored_indicators:
        return "unclear", "", "질문에 명시한 지표가 복원 문장에서 빠짐"
    said_regions = indicators.find_regions(question)
    if said_regions:
        restored_regions = indicators.find_regions(restored)
        if not all(
            any(ask_conditions._same_region(region, other) for other in restored_regions)
            for region in said_regions
        ):
            return "unclear", "", "질문에 명시한 지역이 복원 문장에서 빠짐"
    if indicators.NATIONAL_WORDS.search(question) and not indicators.NATIONAL_WORDS.search(
        restored
    ):
        return "unclear", "", "질문에 명시한 지역이 복원 문장에서 빠짐"
    if set(periods.FULL_YEAR.findall(question)) - set(periods.FULL_YEAR.findall(restored)):
        return "unclear", "", "질문에 명시한 연도가 복원 문장에서 빠짐"
    prev = str(conditions.get("indicator") or conditions.get("term") or "")
    if (
        not said_indicators
        and prev
        and prev not in restored_indicators
        and prev.replace(" ", "") not in restored.replace(" ", "")
    ):
        return "unclear", "", f"복원 문장에 직전 지표({prev})가 없음"
    if (n := periods.recent_years(question)) and not turn_subject.names_indicator(question, {}):
        # "최근 5년은?"의 기간도 코드가 센다: HCX가 "2023년부터 2020년까지"처럼 거꾸로 적기도 한다.
        # 숫자 연도를 지우고 '최근 N년'을 앞에 두면 새 질문 경로가 자료 마지막 해까지 N개 해로 푼다
        bare = re.sub(r"\d{4}\s*년\s*(?:부터|에서|~|까지|과|와|이랑|에)?\s*", "", restored)
        # LLM이 이미 쓴 '최근 N년(간)'도 지운다: 앞에 다시 붙이면 '최근 10년 최근 10년간'이 된다
        bare = re.sub(r"최근\s*\d{1,2}\s*년\s*(?:간|동안|치)?\s*", "", bare)
        bare = re.sub(r"\s{2,}", " ", bare).strip()
        return relation, f"최근 {n}년 {bare}", f"상대 기간은 코드로 최근 {n}년"
    if year := periods.follow_year(question, conditions):
        # 새 말의 상대 시점("작년은?")은 코드가 오늘 기준으로 센다 (상대 연도 원칙). HCX는 직전
        # 연도에서 1을 빼 쓰기도 한다
        if re.search(r"\d{4}\s*년", restored):
            restored = re.sub(r"\d{4}(\s*년)", lambda m: f"{year}{m[1]}", restored, count=1)
        else:
            bare = RELATIVE_WORD.sub("", restored).strip()
            restored = f"{year}년 {bare}"
        return relation, restored, f"상대 시점은 코드로 {year}년"
    if not re.search(
        r"\d{4}\s*년|작년|지난해|재작년|올해|금년|최근|년\s*전|년간|년\s*동안", restored
    ):
        if period := ask_conditions.period_text(conditions):
            return relation, f"{period} {restored}", f"직전 기간 {period} 붙임"
    return relation, restored, ""


# unclear 일 때 사용자에게 보이는 문장. LLM 의 why 는 판단 메모라 화면에 내지 않고 기록에만 둔다
RESTATE_UNCLEAR = "앞 대화에서 무엇을 가리키는지 알 수 없습니다."


def restate_outcome(r: dict, raw: str | None) -> str:
    """복원 결과를 어떻게 쓸까 → "ok" · "unclear" · "failed".
    · failed: 호출 실패 · JSON 이 없음 · 문장은 있는데 relation 이 셋 중 하나가 아님 → 기존 경로로
    · unclear: JSON 은 읽혔는데 문장을 채우지 못함 → 되묻기. LLM 이 무엇을 가리키는지 못 찾은 것이다
      ("거기는 작년에?")"""
    if not qa._json_objects(raw or ""):
        return "failed"
    if (
        r.get("relation") == turn_request_kinds.REPORT
    ):  # 지금까지의 답을 묶어 달라는 말: 문장이 없는 게 정상
        return turn_request_kinds.REPORT
    if r.get("relation") == "new":
        return "ok"
    if r.get("relation") == "unclear" or not r.get("question"):
        return "unclear"
    return "ok" if r.get("relation") else "failed"


async def _sure_rule(state: dict, question: str) -> str | None:
    """LLM 복원보다 먼저 쓸 '확실한' 코드 규칙이 이 말을 잡는가 → 규칙 이름 (아니면 None).
    확실한 규칙: 비율 후속 · 지역만 · 구별로. 구성비로는 규칙이 틀릴 수 있어 넣지 않는다.
    기존 경로가 구성비로를 먼저 보므로 그 말이면 규칙으로 보내지 않는다. 직전 답이 정상(ok)이
    아니면(거절 · 표 안내 뒤) 쓰지 않는다: 거절된 조건을 이어받지 않게.
    develop 의 후속 질문 규칙(출생성비 반대로 · N명 기준 · 연도만 · 끝 연도를 정한 기간)도
    기존 경로가 코드로 처리하므로 같은 조건에서 복원보다 먼저 본다. 판정은 기존 경로와 같은 식"""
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
    """FOLLOW_RESTATE: LLM 복원 → 코드 확인 → 복원 문장을 새 질문 경로로.
    복원을 쓸 수 없으면 None: 호출한 _turn 이 기존 경로(코드 규칙 + 변경 추출)로 이어 간다.
    새 말만 새 질문으로 보내면 직전 대화를 잃는다 ("2020년은?")"""
    trace: dict = {}
    try:
        r = await ask_session.restate(state, question, trace)
    except Exception:
        ask_session.logger.exception("이어 묻기 복원 실패 → 기존 경로")
        r = {"relation": "", "question": "", "why": "호출 실패"}
    outcome = restate_outcome(r, trace.get("restate_raw"))
    if outcome == "failed":
        # LLM 이 실제로 무엇을 냈는지 기록에 남긴다 (다음 경로의 trace 에는 restate 가 붙지 않는다)
        raw = trace.get("restate_raw")
        said = f"원문: {raw}" if raw else r.get("why") or "응답 없음"
        flow.add("이어 묻기 판단", "실패", f"{said} → 기존 경로")
        return None
    if outcome == turn_request_kinds.REPORT and await asyncio.to_thread(
        turn_inheritance.asks_new_numbers, question, state.get("answered")
    ):
        flow.add("이어 묻기 판단", "report 아님", "지표 · 연도를 말함 → 기존 경로")
        return None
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
    if relation == "unclear" and note:
        flow.add("이어 묻기 판단", "검증 실패", f"{note} → 기존 경로")
        return None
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
            ask_conditions.restate_sources, question, previous, applied, sources
        )
        inherited = ask_conditions.inherited_notice(applied, sources)
        notice = " ".join(filter(None, (notice, inherited))) or None
    if isinstance(res.get("trace"), dict):
        res["trace"]["restate"] = {**r, "note": note, "asked": question, **trace}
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
