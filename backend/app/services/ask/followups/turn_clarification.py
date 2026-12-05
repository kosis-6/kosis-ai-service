from __future__ import annotations

import asyncio
import re

from app.prompts.qa import CLARIFY_SYSTEM
from app.services import qa
from app.services.ask import ask_session, dialog, question_clarify
from app.services.ask import conditions as ask_conditions
from app.services.ask.answers import turn_answer, turn_search
from app.services.ask.followups import turn_region_changes, turn_restatement
from app.services.ask.turns import turn_request_kinds
from app.services.language import timeref
from app.services.observability import flow
from app.services.presentation import charts
from app.services.retrieval import table_guide
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator


def table_choice_options(found: dict) -> list[str]:
    clarify = found.get("clarify") or {}
    options = [str(o) for a in clarify.get("axes", []) for o in a.get("options", [])]
    options.extend(str(f["tbl_nm"]) for f in clarify.get("families", []) if f.get("tbl_nm"))
    return options


CHOICE_SPACE = re.compile(r"[\s,/·.?!]+")


CHOICE_YEAR = re.compile(r"(?:19|20)\d{2}(?:~(?:19|20)\d{2})?(?:년도?)?판?")


CHOICE_TAIL = re.compile(
    r"(?:년도|년|판|부터|까지|에서|사이|해줘|해주세요|괜찮아|이요|어|아|요|으로|로|만)*"
)


SEX_CHOICE = {"남": ("남자", "남성"), "여": ("여자", "여성")}


def is_choice_reply(question: str, options: list[str]) -> bool:
    """통계표 되묻기에 고른 답인가: 선택지 · 연도 · '아무거나'를 빼면 남는 말이 없다."""
    if not options:
        return False
    said = CHOICE_SPACE.sub("", question)
    if re.fullmatch(r"[1-9](?:번)?(?:이요|요)?", said):
        return True
    words = {
        CHOICE_SPACE.sub("", w) for o in options for w in (o, *o.split("·"), *SEX_CHOICE.get(o, ()))
    }
    rest = dialog.ANYTHING.sub(" ", said)
    for word in sorted(filter(None, words), key=len, reverse=True):
        rest = rest.replace(word, " ")
    rest = CHOICE_YEAR.sub(" ", timeref.RECENT_N_YEARS.sub(" ", rest))
    return rest != said and all(CHOICE_TAIL.fullmatch(part) for part in rest.split())


def pending_of(result: dict, question: str) -> dict | None:
    status = result.get("status")
    if status == "missing_year":
        return {"missing": "year", "original_question": question, "prompt": result.get("reason")}
    if status == "ambiguous_region" and result.get("candidates"):
        return {
            "missing": "region",
            "region": result.get("region"),
            "options": list(result["candidates"]),
            "original_question": question,
        }
    return None


def _ask_indicator(regions: list[str], rest: str) -> dict:
    several = turn_region_changes._several_places(regions, rest)
    place = " · ".join(regions) if several else " ".join(regions)
    first = regions[0] if several else place
    reason = f"{place}의 어떤 통계를 볼지 알려 주세요."
    return {
        "status": "unclear",
        "answer": f"{reason}\n예) 2025년 {first} 인구 / 최근 5년 {first} 출생아 수 추이 / "
        f"{first} 고령인구 비율",
        "parsed": {},
        "result": {"status": "unclear", "reason": reason},
        "sources": [],
        "chart": None,
        "request_type": turn_request_kinds.UNCLEAR,
        "trace": {},
        ask_session.ASK_INDICATOR: ", ".join(regions) if several else place,
    }


def with_asked_place(question: str, place: str) -> str | None:
    if indicators.find_regions(question) or qa.NATIONWIDE.search(question):
        return None
    return f"{place} {question.strip()}"


def _clarification_answer(question: str, clarification: dict) -> dict:
    return {
        "status": "clarify_question",
        "answer": clarification["prompt"],
        "parsed": {},
        "result": {"status": "clarify_question"},
        "sources": [],
        "chart": None,
        "trace": {},
        "question": question,
        "request_type": turn_request_kinds.REPLY,
        "clarification": clarification,
    }


async def _clarified(question: str, state: dict | None):
    """되묻기 답을 합친 질문으로 답한다. state가 None이면 되묻기 전 대화 조건을 잇지 않는다."""
    regions = await asyncio.to_thread(indicators.find_regions, question)
    if clarification := question_clarify.detect(question, regions):
        return _clarification_answer(question, clarification), {}, None
    context = (state or {}).get("clarification_context")
    res, sources, notice = await ask_session._new(question, context)
    res["request_type"], res["question"] = turn_request_kinds.REPLY, question
    return res, sources, notice


REWRITTEN_KINDS = ("local_region", "metro_count", "year")
REPLY_RELATIONS = ("reply", "new", "unclear")


async def restated_reply(original: str, clarification: dict, reply: str) -> tuple[str, str] | None:
    """되물은 말에 사용자가 직접 쓴 답을 원래 질문과 합쳐 LLM이 완전한 질문으로 다시 쓴다.

    지역 · '7개 광역시' · 비교 연도를 되물었을 때만 쓴다. 선택지를 눌러 고른 답과 표 칸 · 이사 범위
    같은 선택지 되묻기는 코드가 그대로 맞춘다.

    Args:
        original: 되묻기 전 원래 질문.
        clarification: kind, prompt, options를 담은 되물은 내용.
        reply: 사용자가 쓴 답.

    Returns:
        (relation, question). relation은 reply · new · unclear. LLM을 쓸 수 없거나 Gemma와 HCX가
        모두 실패하거나 답을 읽지 못하면 None (코드 규칙으로 맞춘다). Gemma 답을 읽지 못하면 HCX에
        한 번 더 묻는다.
    """
    if clarification.get("kind") not in REWRITTEN_KINDS or not turn_restatement.follow_enabled():
        return None
    options = clarification.get("options") or []
    system = (
        CLARIFY_SYSTEM.replace("{ORIGINAL}", original)
        .replace("{ASKED}", clarification.get("prompt") or "(없음)")
        .replace(
            "{OPTIONS}",
            " / ".join(f"{i}. {o}" for i, o in enumerate(options, 1)) if options else "(없음)",
        )
    )

    def read(raw: str) -> tuple[str, str, bool]:
        objects = qa._json_objects(raw or "")
        data = objects[0] if objects else {}
        relation = str(data.get("relation") or "").strip().lower()
        said = data.get("question")
        said = " ".join(said.split()) if isinstance(said, str) else ""
        return relation, said, relation in REPLY_RELATIONS and (relation != "reply" or bool(said))

    try:
        raw = await turn_restatement.follow_json(
            reply, system, {}, "clarify", "되묻기 답", usable=lambda raw: read(raw)[2]
        )
    except Exception as e:
        ask_session.logger.warning("되묻기 답 다시 쓰기 실패 → 코드 규칙으로: %s", e)
        flow.add("되묻기 답", "실패 → 코드 규칙으로", f"{type(e).__name__}: {e}"[:200])
        return None
    relation, said, ok = read(raw)
    if not ok:
        flow.add("되묻기 답", "못 읽음 → 코드 규칙으로", (raw or "")[:200])
        return None
    flow.add("되묻기 답", relation, said)
    return relation, said


def _one_place(name: str) -> bool:
    return indicators.resolve_region(name)["status"] == "ok"


def _gave_up_asking(pending: dict) -> bool:
    return (pending.get("count") or 1) >= question_clarify.MAX_ASKS


async def _after_asking(original: str, kind: str, user_id: int | None):
    if kind == "move_scope":
        told = f"범위를 알아듣지 못해 '{question_clarify.MOVE_OPTIONS[1]}'으로 답했습니다."
        return await turn_answer._movement(original, "exclude", user_id, told)
    if kind in ("table_cell", "alternative"):
        return await turn_search._find_tables(original, None, user_id)
    return (
        {
            "status": "unknown_region",
            "answer": "어느 지역인지 알 수 없어 답하지 못했습니다. "
            "지역 이름을 넣어 다시 질문해 주세요 (예: 수원시 인구).",
            "parsed": {},
            "result": {"status": "unknown_region"},
            "sources": [],
            "chart": None,
            "trace": {},
            "question": original,
            "request_type": turn_request_kinds.REPLY,
        },
        {},
        None,
    )


async def _with_understanding(pending: dict | None) -> dict | None:
    """표만 찾은 질문에 질문 이해를 채워 고른 표로 계산할 수 있게 한다."""
    if not (pending and pending.get("original_question")) or pending.get("parsed"):
        return pending
    try:
        parsed = await qa.understanding.understand(pending["original_question"])
    except Exception:
        ask_session.logger.exception("고른 표로 계산할 질문 이해 실패")
        return pending
    return pending if parsed.get("type") == "parse_error" else {**pending, "parsed": parsed}


async def _after_table_choice(pending: dict | None, found: dict) -> dict | None:
    original = (pending or {}).get("original_question")
    parsed = (pending or {}).get("parsed")
    if not original or not parsed or table_guide.waiting_choice(found):
        return None
    trace: dict = {}
    parsed = _with_chosen_period(parsed, found)
    try:
        computed = await dynamic_indicator.compute_from_handoff(
            original, parsed, {**found, "table_chosen": True}, trace
        )
    except Exception:
        ask_session.logger.exception("표를 고른 뒤 바로 계산 실패")
        return None
    if not computed or computed.get("status") != "ok":
        return None
    trace.pop("plan_cache_candidates", None)
    res = dict(computed)
    res["chart"] = charts.build(res.get("result"))
    await ask_session._attach_cards(res, original)
    res.update(request_type=turn_request_kinds.REPLY, question=original, trace=trace)
    return res


def _chosen_period(found: dict) -> tuple[int | None, int | None, int | None]:
    """되묻기에서 고르거나 말한 연도 (시작, 끝, 최근 N년의 N).

    한 해면 끝은 None.
    """
    cond = (found.get("parsed") or {}).get("conditions") or {}
    return cond.get("year"), cond.get("year_end"), cond.get("recent")


def _chosen_sources(pending: dict, found: dict) -> dict[str, str]:
    """되묻기에서 고른 조건은 기본값이 아니라 사용자가 말한 것이다."""
    sources = ask_conditions.sources_of(pending["original_question"], pending["parsed"])
    if any(_chosen_period(found)):
        sources["period"] = "user"
    if ((found.get("parsed") or {}).get("conditions") or {}).get("sex"):
        sources["sex"] = "user"
    return sources


def _with_chosen_period(parsed: dict, found: dict) -> dict:
    """되묻기에서 기간을 골랐으면 값 하나가 아니라 그 기간의 추이로 본다.

    순위나 비교처럼 보는 방식을 말한 질문은 그대로 둔다.
    """
    start, end, recent = _chosen_period(found)
    if parsed.get("type") not in (*ask_conditions.NO_CONDITIONS, "value"):
        return parsed
    if recent:
        return ask_conditions.with_recent({**parsed, "type": "value"}, set(), recent)[0]
    if not (start and end):
        return parsed
    return {**parsed, "type": "trend", "year": None, "start_year": start, "end_year": end}
