from __future__ import annotations

import logging
import re
from importlib import import_module
from typing import Any
from uuid import uuid4

from app.agent import graph, multi
from app.core.config import get_settings as get_settings
from app.services.language.josa import josa
from app.services.observability import flow, progress, search_log
from app.services.retrieval import search, search_answer, synonyms, table_guide
from app.services.retrieval import slots as slot_parser

logger = logging.getLogger(__name__)


SEARCH_INSTEAD = {"unknown_indicator", "not_supported_question", "parse_error"}


SEARCH_AFTER = {"missing_data", "no_region_level", "out_of_range", "region_not_in_year"}


REFUSED = ("out_of_scope", "not_statistics")


OFF_DOMAIN_EARLY = re.compile(
    r"아파트\s*값|집\s*값|땅\s*값|공시지가|전셋값|"
    r"(?:아파트|주택|집|빌라|오피스텔|땅|토지|부동산)\S*\s*(?:평균\s*|매매\s*)?(?:가격|시세)|"
    r"실업률|취업률|고용률|연봉|급여|최저임금|"
    r"미세먼지|오염|날씨|강수량|폭염|공기\s*질|공기\S*\s*(?:제일\s*|가장\s*)?(?:안\s*좋|나쁜|나빠)|"
    r"경제\s*성장|GDP|국내총생산|물가|금리|환율|교통량|"
    r"사망(?:의)?\s*원인|맞벌이\s*(?:가구|부부|가정)?|귀[농촌](?:하는|한)?\s*(?:인구|사람|가구)?|주택\s*보급률|(?:인구|지방|지역)\s*소멸|소멸\s*위험",
    re.IGNORECASE,
)


POPULATION_SIGNAL = re.compile(
    r"인구|가구|세대|출생|태어|아기|아이|애기|사망|돌아가|혼인|결혼|이혼|외국인|이동|전입|전출|이사|"
    r"노인|어르신|고령|청년|주민"
)


TOP_K = 3


MAX_CARDS = 3


def new_search_session() -> str:
    return f"S_{uuid4().hex[:12]}"


async def cards_for(question: str, sources: list[dict]) -> list[dict]:
    ids = list(dict.fromkeys(s["tbl_id"] for s in sources if s.get("tbl_id")))
    if not ids:
        return []
    tables = await search.load_tables()
    by_id = {t["tbl_id"]: t for t in tables}
    slots = slot_parser.empty_slots(question)
    cards = []
    for tbl_id in ids:
        t = by_id.get(tbl_id)
        if t is None:
            continue
        family = [r for r in tables if r["family_id"] == t["family_id"]]
        card = search_answer.recommendation(len(cards) + 1, t, family, {}, None, slots)
        basis = next((s.get("basis") for s in sources if s.get("tbl_id") == tbl_id), None)
        card["basis"] = basis
        cards.append(card)
        if len(cards) >= MAX_CARDS:
            break
    return cards


async def find_tables(
    question: str,
    session_id: str,
    selections: dict[str, Any] | None,
    user_id: int | None,
    plan: dict[str, Any] | None = None,
) -> dict:
    """통계표 찾기 한 턴을 처리한다. 되묻기 중이면 이어서 처리한다.

    /search와 같은 검색 흐름(app/agent/graph.py)을 쓴다. 지표가 여럿이면 지표마다 찾은 표를 multi에
    덧붙인다.

    Args:
        question: 사용자 질문.
        session_id: 검색 세션 ID.
        selections: 되묻기에서 고른 값.
        user_id: 로그인한 사용자 ID.
        plan: 이미 확정한 계획. 있으면 그 계획의 지표를 찾는다.

    Returns:
        검색 결과.
    """
    progress.now(progress.FIND_TABLE)
    trace: dict = {}
    result, response, error = None, None, None
    handle = multi.handle if get_settings().search_plan else graph.handle
    try:
        if plan and handle is multi.handle:
            result = await handle(
                question, session_id, selections, trace, user_id=user_id, plan=plan
            )
        else:
            result = await handle(question, session_id, selections, trace, user_id=user_id)
        session_id = trace.get("search_session_id", session_id)
        tables = await search.load_tables()
        response = search_answer.respond(result, tables, session_id, TOP_K, trace)
        by_indicator = indicator_tables(result.get("multi"), tables)
        if by_indicator:
            response["multi"] = by_indicator
        try:
            response["handoff"] = table_guide.build_handoff(result, response, tables)
        except Exception:
            logger.exception("넘기기 꾸러미(handoff) 만들기 실패")
            response["handoff"] = None
        recs = response.get("recommendations") or []
        picked = " / ".join(f"{r.get('tbl_id')} {r.get('tbl_nm') or ''}".strip() for r in recs[:3])
        flow.add("통계표 찾기", response.get("status"), picked or response.get("answer") or "")
        return response
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        raise
    finally:
        session_id = trace.get("search_session_id", session_id)
        try:
            await search_log.write(
                question, session_id, result, response, trace, None, error, user_id=user_id
            )
        except Exception:
            logger.exception("검색 요청 기록 실패")


def indicator_tables(multi_result: dict | None, tables: list[dict]) -> dict | None:
    if not multi_result or multi_result.get("mode") != "multi":
        return None
    by_id = {t["tbl_id"]: t for t in tables}

    def cards(candidates: list[dict], question: str) -> list[dict]:
        slots = slot_parser.empty_slots(question)
        out = []
        for c in candidates:
            t = by_id.get(c["tbl_id"])
            if t is None:
                continue
            family = [r for r in tables if r["family_id"] == t["family_id"]]
            out.append(
                search_answer.recommendation(
                    len(out) + 1, t, family, c.get("checks") or {}, c.get("score"), slots
                )
            )
        return out

    plan = multi_result.get("plan") or {}
    return {
        "indicators": [
            {
                "indicator": ind.get("span"),
                "merged": ind.get("merged_spans") or [],
                "question": ind.get("question"),
                "conditions": ind.get("conditions") or {},
                "tables": cards(ind.get("candidates") or [], ind.get("question") or ""),
            }
            for ind in multi_result.get("indicators") or []
        ],
        "whole": cards(multi_result.get("whole") or [], ""),
        "combine": plan.get("combine") or {},
        "out_of_scope": plan.get("out_of_scope") or [],
    }


def year_missing(found: dict) -> str | None:
    """첫 통계표가 물은 대상은 맞는데 물은 해만 없으면 어느 해까지 있는지 알리는 문장."""
    first = next(iter(found.get("recommendations") or []), None) or {}
    checks = first.get("checks") or {}
    cond = ((found.get("handoff") or {}).get("understanding") or {}).get("conditions") or {}
    start, end = cond.get("year"), cond.get("year_end")
    if not start or not first.get("period") or not checks.get("target"):
        return None
    if [k for k, ok in checks.items() if not ok] != ["year"]:
        return None
    asked = f"{start}~{end}" if end and end != start else start
    name = f"'{first['tbl_nm']}' 통계"
    return f"{josa(name, '은는')} {first['period']}년 자료만 있어 {asked}년 값은 없습니다."


def tables_answer(found: dict, refused: dict | None = None) -> dict:
    parsed = (refused or {}).get("parsed") or {}
    lines = [found["answer"]]
    if (
        (housing := parsed.get("housing_condition"))
        and found.get("recommendations")
        and not waiting_choice(found)
    ):
        lines = [
            f"'{housing}' 조건에 맞는 인원 수를 확인하지 못했습니다.",
            "아래는 주거 조건과 관련된 참고 통계표입니다.",
        ]
    elif parsed.get("gate_reasons") and found["status"] in ("ok", "partial_match"):
        lines = [
            year_missing(found) or "질문의 모든 조건을 충족하는 수치를 확인하지 못했습니다.",
            "아래는 관련 통계표입니다.",
        ]
        found = {**found, "answer": "\n".join(lines)}
    elif refused and found["status"] in ("ok", "partial_match"):
        lines.append("이 통계는 아직 수치를 바로 계산하지 못해 통계표를 안내합니다.")
    if parsed.get("population_survey") and found["status"] in ("ok", "partial_match"):
        lines = [
            "질문의 집계 대상과 조건을 확인할 수치를 찾지 못했습니다.",
            "아래는 관련 통계표입니다.",
        ]
        found = {**found, "answer": "\n".join(lines)}
    return {
        "status": found["status"] if found["status"] in REFUSED else "tables",
        "answer": "\n".join(lines),
        "parsed": parsed,
        "result": {"status": "tables", "search_status": found["status"]},
        "sources": [],
        "chart": None,
        "tables": found,
        "trace": {},
    }


GROUP_INSTEAD = {
    "청년": "청년 인구",
    "노인": "노인 인구",
    "어르신": "노인 인구",
    "고령": "고령인구 비율",
    "외국인": "외국인 주민 수",
    "여성": "여성 인구",
    "남성": "남성 인구",
}


def out_of_scope_text(word: str, question: str) -> str:
    from app.services.language.josa import josa
    from app.services.statistics import indicators

    quoted = f"'{word}'"
    text = f"{josa(quoted, '은는')} 제공 범위(KOSIS 인구 분야 통계)에 없는 통계라 답할 수 없습니다."
    group = next((g for g in GROUP_INSTEAD if g in question), None)
    if group is None:
        return f"{text} 인구 · 가구 · 출생 · 사망 · 혼인 · 인구 이동 통계로 질문해 주세요."
    try:
        region = next(iter(indicators.find_regions(question)), "서울")
    except Exception:  # noqa: BLE001
        region = "서울"
    instead = GROUP_INSTEAD[group]
    told = josa(f"'{instead}'", "은는")
    return f"{text} 대신 {told} 볼 수 있습니다. 예) {region} {josa(instead, '은는')}?"


async def off_domain_early(question: str) -> dict | None:
    from app.services.retrieval.llm_pick import OFF_DOMAIN
    from app.services.statistics import indicators

    words = [m.group(0) for rx in (OFF_DOMAIN, OFF_DOMAIN_EARLY) for m in rx.finditer(question)]
    if not words:
        return None
    rest = question
    for word in words:
        rest = re.sub(rf"\S*\s*{re.escape(word)}", " ", rest)
    beside = question
    for word in words:
        beside = beside.replace(word, " ")
    population = bool(POPULATION_SIGNAL.search(rest) or indicators.find_in_text(beside))
    asked = coordinated_words(question, words) if population else {}
    if population and not asked:
        return None
    tables = await search.load_tables()
    catalog = [t["name_n"] + t["meta_n"] + t["path_n"] for t in tables]
    for word in words:
        n = search.norm(asked_word(asked.get(word, question), word))
        if any(n in text for text in catalog):
            continue
        if population and word not in asked:
            continue
        from app.services.language.josa import josa

        if population:
            from app.services.review import refusal

            inside = list(dict.fromkeys(name for *_, name in indicators.find_in_text(question)))
            answer = refusal._outside_text([asked[word]], inside)
            said = josa(f"'{asked[word]}'", "은는")
            reason = f"{said} 인구 통계 범위 밖입니다 (함께 물은 지표, LLM 호출 전 검사)"
        else:
            answer = out_of_scope_text(word, question)
            said = josa(f"'{word}'", "은는")
            reason = f"{said} 인구 통계 범위 밖입니다 (LLM 호출 전 단어 검사)"
        found = {
            "session_id": None,
            "status": "out_of_scope",
            "answer": answer,
            "parsed": {},
            "clarify": None,
            "recommendations": [],
            "together": [],
            "notice": None,
            "reason": reason,
        }
        return tables_answer(found)
    return None


PHRASE_JOSA = re.compile(r"(?:을|를|은|는|이|가|도|의)$")


def coordinated_words(question: str, words: list[str]) -> dict[str, str]:
    tokens = synonyms.tokenize(question)
    joins = [t for t in tokens if t.tag == "JC" or t.form in {",", "및", "그리고"}]
    out = {}
    bounds = [0, *(join.end for join in joins), len(question)]
    for i, join in enumerate(joins):
        left = question[bounds[i] : join.start].rstrip()
        right = question[join.end : joins[i + 1].start if i + 1 < len(joins) else bounds[-1]]
        for word in words:
            if word in out:
                continue
            phrase = rf"(?:[^\s,]+\s+)?[^\s,]*{re.escape(word)}[^\s,]*"
            if m := re.search(rf"{phrase}$", left):
                out[word] = _trim_phrase(m[0], word)
            elif (m := re.match(rf"\s*({phrase})", right)) and not _modifies_next(
                tokens, join.end + m.end()
            ):
                out[word] = _trim_phrase(m[1], word)
    return out


def _trim_phrase(phrase: str, word: str) -> str:
    phrase = phrase.rstrip("?.!~,")
    trimmed = PHRASE_JOSA.sub("", phrase)
    return trimmed if word in trimmed else phrase


def asked_word(question: str, word: str) -> str:
    i = question.find(word)
    if i < 0:
        return word
    j = i + len(word)
    while j < len(question) and not question[j].isspace():
        j += 1
    return _trim_phrase(question[i:j], word)


def _modifies_next(tokens: list, end: int) -> bool:
    tail = [t for t in tokens if t.start >= end]
    noun = ("NN", "NP", "NR", "SN")
    for token, following in zip(tail, tail[1:], strict=False):
        if token.tag == "ETM":
            return following.tag.startswith((*noun, "MM"))
        if token.tag in {"JC", "MAJ", "SP", "SF", "EF"}:
            return False
        if token.tag.startswith(noun) and not (
            following.tag == "JKB" and token.end == following.start
        ):
            return False
    return False


def waiting_choice(found: dict | None) -> bool:
    return bool(found and found.get("status") in ("clarify", "ambiguous"))


HANDOFF_VERSION = 1


MAX_CANDIDATES = 5


COMPUTABLE = ("ok", "partial_match")


REGION_SUFFIX = re.compile(r"(특별자치시|특별자치도|특별시|광역시|도|시|군|구)$")


SEX_SAID = {
    "남": re.compile(r"남(자|성|녀)|(?<![구특])성별"),
    "여": re.compile(r"여(자|성)|남녀|(?<![구특])성별"),
}


YEAR_SAID = re.compile(r"(?:19|20)\d{2}(?!\d|\s*세대)")


REVIEW_COVERS = ("exact", "partial")


SPLIT_OPS = ("ratio", "diff", "sum", "compare", "which_larger")

_MOVED = {
    "_plan_conditions": "app.services.retrieval.candidates.table_handoff",
    "_review_of": "app.services.retrieval.candidates.table_handoff",
    "_understanding": "app.services.retrieval.candidates.table_handoff",
    "build_handoff": "app.services.retrieval.candidates.table_handoff",
    "plan_outside": "app.services.retrieval.candidates.table_handoff",
    "review_split": "app.services.retrieval.candidates.table_handoff",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
