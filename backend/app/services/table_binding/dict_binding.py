from __future__ import annotations

import json
import logging
import re
from importlib import import_module
from typing import Any

from starlette.concurrency import run_in_threadpool

from app.prompts import dict_meaning
from app.services.llm import llm_calls, search_llm
from app.services.review import substitute
from app.services.statistics import indicators as indicators
from app.services.table_binding import binding, dict_binding
from app.services.table_binding.rules import dict_binding_terms

logger = logging.getLogger(__name__)


KEEP, HAND_OFF = "그대로", "넘김"


POP_ITEMS = {"계": "T2", "남": "T3", "여": "T4"}


HANDLED_DIM = re.compile(r"연령|성별|성\b|행정구역|시도|시군구|지역")


SUB_YEAR = re.compile(r"\d{1,2}\s*월|상반기|하반기|\d\s*분기|분기별|월별")


SEX_CLASS = re.compile(r"^(성별?|남녀|성\s*별)$")


MONTHLY = re.compile(r"월\s*말|월별")


FROM_TO = re.compile(r"\S+에서\s*\S+?(?:으로|로)\s*(?:이사|이동|옮|간|가|온|오|빠져)")


# '다른 시도에서 경기도로 이사 오는 사람'은 특정 경로가 아니라 전입자 수(밖에서 들어온 사람 전체)다
GENERIC_ORIGIN = re.compile(
    r"(?:다른|타|여타|외부|딴)\s*(?:시도|지역|시군구|도시|곳|데)\s*에서|밖에서"
)


def specific_route(question: str) -> bool:
    return bool(FROM_TO.search(question)) and not GENERIC_ORIGIN.search(question)


FILTER_KEY = re.compile(r"c(\d+)_id")


PERIOD_CONDS = ("year", "period")


def _norm(text: str) -> str:
    return re.sub(r"[\s·()\-_]", "", str(text or ""))


def _spec_for(parsed: dict, tbl_id: str, result: dict) -> dict:
    name = parsed.get("indicator") or ""
    survey = result.get("survey") or (parsed.get("asked") or {}).get("survey")
    names = [name, *(n for *_, n in indicators.find_in_text(name))]
    for n in names:
        sp = indicators.spec(n)
        if sp and survey and (alt := indicators.alt_spec(sp, survey, year=result.get("year"))):
            if any(s.get("table") == tbl_id for s in alt["sources"]):
                return alt
        if sp and any(s.get("table") == tbl_id for s in sp.get("sources") or []):
            return sp
    return indicators.spec(name) or {}


def _source(
    result: dict, parsed: dict
) -> tuple[str | None, dict[int, str], dict[int, set[str]], dict]:
    from app.services import qa
    from app.services.statistics import lookup

    src = qa.sources(result)
    tbl_id = src[0]["tbl_id"] if src else None
    if not tbl_id:
        return None, {}, {}, {}, {}
    sp = _spec_for(parsed, tbl_id, result)
    source = next((s for s in sp.get("sources") or [] if s.get("table") == tbl_id), {})
    sex = result.get("sex") or parsed.get("sex") or "계"
    used = lookup._effective(source, sex) or {}
    forced: dict[int, str] = {}
    if used.get("item_id"):
        items = used["item_id"]
        if isinstance(items, str):
            forced[0] = items
    elif tbl_id == indicators.POP_TABLE:
        forced[0] = POP_ITEMS.get(parsed.get("sex") or "계", POP_ITEMS["계"])
    decided: dict[int, set[str]] = {no: {code} for no, code in forced.items()}
    if isinstance(used.get("item_id"), list):
        decided[0] = set(used["item_id"])
    for key, value in (used.get("filters") or {}).items():
        if m := FILTER_KEY.fullmatch(key):
            codes = [value] if isinstance(value, str) else list(value)
            decided[int(m[1])] = set(codes)
            if len(codes) == 1:
                forced[int(m[1])] = codes[0]
    # 남녀로도 나눈 구성(인구 피라미드)은 남 · 여 결과가 같은 분류를 쓴다
    return (
        tbl_id,
        forced,
        decided,
        sp,
        dict_binding_terms._split_dims(tbl_id, qa._leaves(result)[0], source),
    )


async def _conditions(question: str) -> dict[str, Any]:
    from app.services.retrieval import search, table_guide
    from app.services.retrieval import slots as slot_parser

    found = await slot_parser.extract(question, {})
    search.ground_conditions(found)
    return table_guide._understanding(found)


COMPOSITION_SAID = re.compile(
    r"(?<![가-힣])(?:인구\s*)?(?:구성비?|분포|구조)(?:를|을|는|은)?(?![가-힣])"
)


# 나눈 항목 가운데 1등을 묻는 말 ('가장 많은 연령대는')
TOP_OF = re.compile(
    r"(?:가장|제일)\s*(?:많|적|높|낮|큰|크|작)[가-힣]*\s+([가-힣]{2,}?)(?:은|는|이|가)?(?=[\s?.!]|$)"
)


def _is_region(item: str) -> bool:
    from app.services import qa

    if item in qa.REGION_GROUPS:
        return True
    found = indicators.find_regions(item)
    return "".join(found) == _norm(item) and found != ["전체"]


def judge(
    question: str, parsed: dict, result: dict, u: dict, vocab: set[str] | None = None
) -> dict[str, Any] | None:
    from app.services import qa

    tbl_id, forced, decided, sp, split = _source(result, parsed)
    if not tbl_id:
        return None
    cond = dict(u.get("conditions") or {})
    cond["classes"] = [c for c in cond.get("classes") or [] if not SEX_CLASS.match(c)]
    # 지역은 질문 이해가 지역 칸으로 본다: 항목으로 나뉜 지역 이름을 표의 항목 칸에서 찾지 않는다
    cond["items"] = [i for i in cond.get("items") or [] if not _is_region(i)]
    age_changed = (result.get("changed_condition") or {}).get("name") == "연령"
    if age_changed:
        parsed = substitute.applied_conditions(parsed, result)
        cond["items"] = [
            item for item in cond.get("items") or [] if not substitute.is_age_item(item)
        ]
    if survey := sp.get("survey"):
        question = qa.without_survey(question)
        cond["classes"] = [c for c in cond["classes"] if qa.survey_said(c) != survey]
    if parsed.get("level") == "시" and result.get("ranking") is not None:
        cond["classes"] = [c for c in cond["classes"] if _norm(c) not in {"도시", "도시별"}]
    slots = {
        "conditions": cond,
        "target": u.get("target"),
        "topic": u.get("topic"),
        "table_name": result.get("source") or "",
        "table_words": [result.get("source") or "", u.get("target")],
    }
    b = binding.bind(tbl_id, question, {**parsed, "sex": None}, slots, forced)
    words = dict_binding_terms._indicator_words(sp, parsed)
    reasons = dict_binding_terms._unbound_reasons(
        b, parsed, words, split, decided
    ) + dict_binding_terms._ignored(b, tbl_id, decided, words, split)
    # 나눠 보인 구성이면 '연령별' · '구성비'는 답이 담은 말이다
    leaves = qa._leaves(result)
    said = question
    if all(r.get("by") == "age" for r in leaves):
        said = qa.patterns.BY_AGE.sub(" ", said)
    if all(r.get("parts") for r in leaves):
        said = COMPOSITION_SAID.sub(" ", said)
    if (which := TOP_OF.search(question)) and not any(
        r.get(k) for r in leaves for k in ("ranking", "parts", "series", "values")
    ):
        reasons.append(f"어느 {which[1]}인지 물었는데 사전 값 하나")
    if others := dict_binding_terms.other_cells(question, tbl_id, forced, sp):
        reasons.append(f"질문의 '{', '.join(others)}' 칸이 아니라 다른 칸으로 낸 사전 값")
    if vocab and (missed := dict_binding_terms.unreflected_words(said, tbl_id, words, vocab)):
        reasons.append(f"질문의 '{', '.join(missed)}'이 사전 지표 표의 칸에 없음")
    requested = None
    if age_changed:
        topic = indicators.canonical_name(u.get("topic") or "")
        current = indicators.canonical_name(parsed.get("indicator") or "")
        if topic and topic != current and _norm(topic) in _norm(question):
            requested = topic
            reasons.append(f"질문 지표 '{topic}' 불일치 (사전 지표 '{current}')")
    if SUB_YEAR.search(question) and any(
        not (r.get("as_of") or MONTHLY.search(r.get("basis") or "")) for r in qa._leaves(result)
    ):
        reasons.append("월 · 분기 단위를 물었는데 연간 값")
    if specific_route(question):
        reasons.append("'○○에서 ○○로' 옮긴 사람 (전출지 → 전입지)")
    out = b.to_dict()
    out.update(
        tbl_id=tbl_id,
        reasons=reasons,
        decision=HAND_OFF if reasons else KEEP,
        forced={str(k): v for k, v in forced.items()},
        decided={str(k): sorted(v) for k, v in decided.items()},
        grounded=parsed.get("grounded"),
        understanding={k: u.get(k) for k in ("topic", "target", "conditions")},
    )
    if others:
        out["other_cell"] = True
    if requested:
        out["requested_indicator"] = requested
    return out


@llm_calls.staged("dict_meaning")
async def _meaning_llm(text: str) -> dict[str, Any] | None:
    result = await search_llm.GemmaClient(retry_waits=()).chat(
        "HCX-007",
        [
            {"role": "system", "content": dict_meaning.SYSTEM},
            {"role": "user", "content": text},
        ],
        thinking={"effort": "none"},
        maxCompletionTokens=120,
        temperature=0,
        responseFormat={"type": "json", "schema": dict_meaning.SCHEMA},
    )
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


async def same_meaning(
    question: str, understanding: dict[str, Any], spec: dict[str, Any] | None
) -> dict[str, Any] | None:
    """사전 지름길의 뜻 대조: 질문이 묻는 대상과 사전 지표가 같은 통계인가 (Gemma 1회).
    문지기는 조건(지역 · 연도 · 성별 · 구분)만 보므로 '귀화 허가 건수 ↔ 귀화자 수'처럼 뜻이 다른
    지표는 여기서 가른다. 판단을 못 받으면 None (유지)"""
    if not spec:
        return None
    text = dict_meaning.user_text(
        question,
        str(understanding.get("topic") or ""),
        understanding.get("target"),
        spec.get("name") or "",
        spec.get("definition") or spec.get("desc") or "",
    )
    try:
        out = await _meaning_llm(text)
    except Exception as e:
        logger.warning("사전 뜻 대조 실패: %s: %s", type(e).__name__, e)
        return None
    if out is None or "same" not in out:
        return None
    return {"same": bool(out["same"]), "why": str(out.get("why") or "")[:160]}


async def shadow_each(question: str, parsed: dict, result: dict) -> dict[str, Any] | None:
    """지표 여럿을 지표마다 계산한 사전 답(split_by indicator): 물은 대상마다 그 대상의 조건을 그
    지표의 표에 견준다. 질문 전체를 첫 표 하나에 견주면 다른 지표 이름('1인 가구')이 출생아 수 표의
    칸으로 읽혀 계산한 값을 버렸다 (11/29 보고서 개발셋 R11 · R19).
    무엇을 몇 개 물었는지는 질문 분해(services/qa/asked.py)가 정한다"""
    from app.services import qa
    from app.services.qa import asked

    p = await asked.plan(question, call=False)
    want = asked.targets(p, parsed)
    inside = [t for t in want if t["scope"] != "out"]
    pairs, missing = asked.match(result.get("split") or [], inside)
    parts, reasons = [], []
    for part, target in pairs:
        name = str(part.get("indicator") or part.get("subject") or "")
        own = qa.measure_question(question, (target or {}).get("span") or name)
        rec = await shadow(own, {**parsed, "indicator": name, "indicators": None}, part)
        if rec is None:
            continue
        rec["target"] = {"name": name, "question": own, "matched": target is not None}
        parts.append(rec)
        if rec.get("error"):
            continue
        if rec.get("decision") == HAND_OFF:
            reasons += [f"{name}: {r}" for r in rec.get("reasons") or []]
    return {
        "each": parts,
        "asked": want,
        "plan": bool(p),
        # 물었는데 사전 답에 없는 대상 · 범위 밖 대상 (다음 단계에서 대상마다 따로 계산한다)
        "missing": [t["span"] for t in missing],
        "out_of_scope": [t["span"] for t in want if t["scope"] == "out"],
        "reasons": reasons,
        "decision": HAND_OFF if reasons else KEEP,
        "other_cell": any(p.get("other_cell") for p in parts),
        "understanding": (parts[0].get("understanding") if parts else None) or {},
    }


async def shadow(question: str, parsed: dict, result: dict) -> dict[str, Any] | None:
    if result.get("status") != "ok" or not question:
        return None
    try:
        u = await _conditions(question)
        return await run_in_threadpool(
            judge, question, parsed, result, u, await dict_binding.vocabulary()
        )
    except Exception as e:
        logger.exception("지표 사전 잇기 기록 실패")
        return {"error": f"{type(e).__name__}: {e}"}


_MOVED = {
    "_ignored": "app.services.table_binding.rules.dict_binding_terms",
    "_in_indicator": "app.services.table_binding.rules.dict_binding_terms",
    "_indicator_words": "app.services.table_binding.rules.dict_binding_terms",
    "_split_dims": "app.services.table_binding.rules.dict_binding_terms",
    "other_cells": "app.services.table_binding.rules.dict_binding_terms",
    "unreflected_words": "app.services.table_binding.rules.dict_binding_terms",
    "vocabulary": "app.services.table_binding.rules.dict_binding_terms",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
