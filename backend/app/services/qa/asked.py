"""질문 분해: 무엇을 몇 개 물었는가를 맨 앞에서 한 번 정한다.

'2020년 서울 출생아 수랑 1인 가구 수'는 지표 둘(출생아 수 · 1인 가구 수)에 공통 조건(서울 ·
2020년)이다. 지금까지는 단계마다 따로 셌다: 질문 이해(HCX)는 사전 지표 이름을 글에서 찾고, 사전
게이트는 질문 전체를 지표 하나로 읽어 첫 표 하나에만 견줬고(11/29: '1인 가구' 칸이 출생아 수
표에 없다며 계산한 두 값을 버렸다), 계산 계획(agent/plan.py)은 통계표 찾기에 들어가서야 돌았다.

계산 계획을 질문 이해와 함께 미리 시작하고(prefetch.PLAN), 뒤 단계(사전 게이트 · 통계표 찾기)가
같은 계획을 받아 쓴다. 몇 개인지는 계획이 정한다. 계획이 없으면(Gemma 를 못 씀 · 실패) 질문
이해가 찾은 사전 지표 이름을 대상으로 쓴다.

  begin(question)          계획을 미리 시작 (요청 안에서 한 번)
  plan(question)           계획 (미리 한 것이 있으면 그것, 없으면 지금 부름 · 보정까지)
  targets(question, ...)   물은 대상 목록 [{name, span, scope, override}]
  match(parts, targets)    사전 답의 지표별 값 ↔ 물은 대상
"""

from __future__ import annotations

import copy
import json
import logging
import re
from typing import Any

from app.core.config import get_settings
from app.prompts import asked_same
from app.services.language.josa import josa
from app.services.llm import llm_calls, prefetch
from app.services.statistics import indicators

logger = logging.getLogger(__name__)


def begin(question: str) -> None:
    from app.agent import plan as planner

    if not prefetch.usable():
        return
    prefetch.begin(prefetch.PLAN, question, lambda: planner.call(question))


async def raw_plan(question: str) -> dict[str, Any] | None:
    """보정 전 계획. 미리 시작한 것이 있으면 그 결과 (없거나 실패했으면 None)"""
    return await prefetch.take(prefetch.PLAN, question)


async def plan(question: str, *, call: bool = True) -> dict[str, Any] | None:
    """보정까지 한 계획. call=False 면 미리 시작한 것만 쓴다 (LLM 을 새로 부르지 않음)"""
    from app.agent import plan as planner

    raw = await raw_plan(question)
    if raw is None and call:
        try:
            raw = await planner.call(question)
        except Exception as e:
            logger.info("질문 분해 계획 실패: %s", e)
            return None
    if raw is None:
        return None
    try:
        return planner.correct(question, copy.deepcopy(raw))
    except Exception:
        logger.exception("질문 분해 계획 보정 실패")
        return None


def _name(ind: dict[str, Any]) -> str | None:
    from app.agent import plan as planner

    return (
        ind.get("dict")
        or planner.dict_name(ind.get("span"))
        or planner.dict_name(ind.get("search"))
        or planner.dict_name(_without_conditions(ind.get("span")))
    )


SPAN_YEAR = re.compile(r"(?:19|20)\d{2}\s*년도?")
SEX_WORD = re.compile(r"(?:남녀|남여|남자|여자|남성|여성|성)별?")
JOINED = re.compile(r"(?<=\S)(?:와|과|이랑|랑|하고)\s+|\s*(?:및|,)\s*")


def _without_conditions(span: str | None) -> str:
    """대상 구절에서 연도 · 지역 · 성별 말을 뗀 것 ('2020년 서울 남녀 인구' → '인구'). 계획은 그
    조건을 따로 적는다 (override · search): 구절째로는 사전 이름이 되지 않아 답의 지표와 같은지
    못 본다. 조건만 다른 구절을 이은 것('남자 인구와 여자 인구')은 그 하나의 지표다"""
    pieces = [p for p in JOINED.split(span or "") if p.strip()]
    bare = {_bare(p) for p in pieces}
    if len(pieces) > 1 and len(bare) == 1:
        return bare.pop()
    return _bare(span or "")


def _bare(span: str) -> str:
    words = SPAN_YEAR.sub(" ", span).split()
    return " ".join(
        w for w in words if not indicators.find_regions(w) and not SEX_WORD.fullmatch(w)
    )


def targets(p: dict[str, Any] | None, parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """물은 대상. 계획이 있으면 계획의 지표 (범위 밖 포함), 없으면 질문 이해가 찾은 사전 지표"""
    if p and p.get("indicators"):
        out = [
            {
                "name": _name(i),
                "dict": i.get("dict"),
                "span": i.get("span") or i.get("search") or "",
                "scope": i.get("scope") or "in",
                "override": i.get("override") or {},
                "from": "plan",
            }
            for i in p["indicators"]
        ]
        # 질문 이해가 같은 구절(term)을 사전 지표로 읽었으면 그 지표다: '남자 인구'는 총인구에
        # 성별 조건이 붙은 것이라 구절만으로는 사전 이름이 되지 않는다
        term, indicator = parsed.get("term"), parsed.get("indicator")
        if term and indicator:
            said = indicators._norm(term)
            for t in out:
                if not t["name"] and said in (
                    indicators._norm(t["span"]),
                    indicators._norm(_without_conditions(t["span"])),
                ):
                    t["name"] = indicator
        for t in out:
            # 조건만 말한 구절('시도별 남녀 비교'의 '남녀')은 따로 물은 지표가 아니다
            if not t["name"] and t["span"] and not _without_conditions(t["span"]):
                t["name"] = indicator
        return out
    names = parsed.get("indicators") or [parsed.get("indicator")]
    return [
        {"name": n, "span": n, "scope": "in", "override": {}, "from": "parsed"} for n in names if n
    ]


def _same(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    from app.agent import plan as planner

    na, nb = indicators._norm(a), indicators._norm(b)
    # 사전 이름 · 별칭으로 같은 지표인지 본다 ('1인가구' = '1인 가구 수',
    # '시도별 출생아 수' = '출생아 수'). 사전에 없는 이름은 글자가 같아야 한다.
    # 포함 매칭은 하지 않는다 ('다문화 출생아 수'가 '출생아 수'에 붙는 위험)
    ca, cb = planner.dict_name(a), planner.dict_name(b)
    return na == nb or (bool(ca) and ca == cb)


# 남편 · 아내를 따로 공표하는 지표의 이름 꼬리 ('평균 초혼연령(남편)')
SIDE_TAIL = re.compile(r"\((?:남편|아내|남자|여자|남성|여성)\)$")


def match(
    parts: list[dict[str, Any]], asked: list[dict[str, Any]]
) -> tuple[list[tuple[dict, dict | None]], list[dict]]:
    """사전 답의 지표별 값 → 물은 대상. (값마다 (값, 대상 또는 None), 값이 없는 대상)"""
    left = list(asked)
    pairs = []
    for part in parts:
        name = SIDE_TAIL.sub("", part.get("indicator") or part.get("subject") or "")
        # 여러 지역을 함께 답한 값(비교 · 순위)은 지역마다 물은 대상을 채운다
        # ('서울 인구와 부산 인구')
        room = max(1, len(part.get("ranking") or part.get("values") or []))
        hits = [t for t in left if _same(t["name"], name) or _same(t["span"], name)][:room]
        for hit in hits:
            left.remove(hit)
        pairs.append((part, hits[0] if hits else None))
    return pairs, left


# 나란히 놓는 결합만 대상마다 채운다. 차이 · 비율 · 걸러내기 · 교집합은 지금 경로(통계표 여러 지표 ·
# 복합 질문)가 한다
SIDE_BY_SIDE = (None, "none", "compare")


def answered(result: dict[str, Any] | None) -> list[dict[str, Any]]:
    """답이 담은 지표별 값 (지표마다 · 묶음마다 나눈 답이면 나눈 값마다, 아니면 답 하나).
    묶음('2020년 서울 인구와 2025년 부산 인구')은 묶음 하나가 물은 대상 하나다"""
    r = result or {}
    if r.get("status") != "ok":
        return []
    if r.get("split_by") in ("indicator", "pair"):
        return [p for p in r.get("split") or [] if p.get("status") == "ok"]
    if r.get("indicator") or r.get("subject"):
        return [r]
    # 한 지표를 남 · 여나 지역으로 나눠 답한 것: 맨 위에 지표 이름이 없어도 그 지표를 답했다.
    # 나눈 값마다 물은 대상 하나를 채운다 ('남자 인구와 여자 인구')
    leaves = [p for p in _flat(r) if p.get("status") == "ok"]
    names = {SIDE_TAIL.sub("", p.get("indicator") or p.get("subject") or "") for p in leaves}
    return leaves if len(names) == 1 and "" not in names else []


def _flat(r: dict[str, Any]) -> list[dict[str, Any]]:
    return [x for p in r.get("split") or [] for x in (_flat(p) if p.get("split") else [p])]


def said(term: str | None, spans: list[str]) -> str | None:
    """질문 이해가 읽은 낱말(함께 물은 지표)이 대상 구절 가운데 어느 것인가"""
    if not term:
        return None
    t = indicators._norm(term)
    return next(
        (s for s in spans if t and (t in indicators._norm(s) or indicators._norm(s) in t)), None
    )


def _unasked(name: str, want: list[dict[str, Any]]) -> bool:
    """답의 지표가 물은 대상 어느 것도 아닌 것이 확실한가. 답 지표와 물은 대상이 모두 사전
    이름이 있고 서로 다를 때만 그렇다고 본다 (사전에 없는 이름은 같은 지표일 수 있어 남긴다)"""
    from app.agent import plan as planner

    if not planner.dict_name(name) or not all(t["name"] for t in want if t["scope"] != "out"):
        return False
    return not any(_same(t["name"], name) or _same(t["span"], name) for t in want)


def _said_by_answer(question: str, t: dict[str, Any], answered: set[str]) -> bool:
    """대상 구절이 질문에서 답한 지표의 별칭과 겹치는가: 그 구절은 답한 지표를 가리킨다
    ('30대 초반 여성 1천 명이 아기 몇 명 낳아'의 '아기 몇 명 낳아' ↔ 연령별 출산율 별칭
    '여성 1천 명이 아기')"""
    span = indicators._norm(t.get("span") or "")
    text = indicators._norm(question)
    if not span or not answered or (pos := text.find(span)) < 0:
        return False
    end = pos + len(span)
    # 답한 이름에는 연령 · 성별 같은 조건이 붙는다 ('30~34세 연령별 출산율')
    return any(
        any(name in done for done in answered) and a < end and pos < b
        for a, b, name in indicators.find_in_text(question)
    )


def _covered(t: dict[str, Any], parsed: dict[str, Any]) -> bool:
    """답이 두 지표를 나눈 값이면, 그 두 지표(분자 · 분모)만 말한 대상은 이름이 달라도 그 답에
    들었다 ('등록된 외국인 중 결혼이민자' ↔ 결혼이민자 수 ÷ 등록외국인 수). 대상 하나에 답 하나인
    경우는 same_target 이 가른다"""
    cross = parsed.get("cross") or {}
    operands = {cross.get(k) for k in ("num", "den", "plus")} - {None}
    if not operands:
        return False
    said = {name for *_, name in indicators.find_in_text(t.get("span") or "")}
    return t.get("name") in operands or bool(said and said <= operands)


GENERIC_WORD = re.compile(r"(?:인구|사람|명|수)$")
BY_WORD = re.compile(r"[가-힣]별$")


def _core(text: str) -> str:
    """연령 표현 · 'X별' · 일반어(인구 · 사람 · 명 · 수)를 뺀 나머지 ('이십대' → '',
    '외국인 수' → '외국인', '쌍태아 출생아 수' → '쌍태아출생아')"""
    from app.services.language import agegroup
    from app.services.qa import parsing

    t = agegroup.native_to_digits(text or "")
    spans = [(a, b) for a, b, _ in parsing.age_spans(t)]
    spans += [(a, b) for a, b, _ in agegroup.spans(t)]
    chars = list(t)
    for a, b in spans:
        chars[a:b] = " " * (b - a)
    # 'X별'은 대상이 아니라 나눠 보는 방식이다 ('연령대별 인구 구성' ↔ 연령대로 나눈 '인구 구성')
    words = [GENERIC_WORD.sub("", w) for w in "".join(chars).split() if not BY_WORD.search(w)]
    return indicators._norm("".join(w for w in words if w))


def same_target(span: str, name: str) -> bool:
    """물은 구절이 답한 지표를 가리키는가: 연령 구간이 같고, 구절의 나머지 말이 지표 이름 안에 있다.
    '이십대' ↔ '20대 인구'(둘 다 20~29세) · '외국인' ↔ '외국인주민 수'는 같다.
    '쌍태아 출생아 수' ↔ '출생아 수'는 '쌍태아'가 답에 없어 다르다 (빠진 대상으로 채운다)"""
    from app.services.qa import parsing

    if not span or not name or parsing.resolved_ages(span) != parsing.resolved_ages(name):
        return False
    rest = _core(span)
    return not rest or rest in _core(name)


# 한 질문에서 뜻을 묻는 짝의 상한 (짝마다 Gemma 1회)
SAME_ASK_MAX = 4


@llm_calls.staged("asked_same")
async def _same_llm(text: str) -> dict[str, Any] | None:
    from app.services.llm import search_llm

    result = await search_llm.GemmaClient(retry_waits=()).chat(
        "HCX-007",
        [
            {"role": "system", "content": asked_same.SYSTEM},
            {"role": "user", "content": text},
        ],
        thinking={"effort": "none"},
        maxCompletionTokens=120,
        temperature=0,
        responseFormat={"type": "json", "schema": asked_same.SCHEMA},
    )
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


def _answer_text(part: dict[str, Any], parsed: dict[str, Any]) -> str:
    """뜻을 물을 때 보여 줄 답의 내용. 지표 이름만 보여 주면 조건이 실린 답('총인구' 이름의
    65세 이상 값)을 다른 것으로 본다: 답의 요약(지표 · 계산 · 연령 · 성별 · 지역 ·
    연도)을 그대로 쓰고, 사전 지표면 정의를 붙인다"""
    from app.services.presentation import result_description

    text = result_description._part(part, parsed.get("top"))
    spec = indicators.spec(str(part.get("indicator") or "")) or {}
    if definition := spec.get("definition") or spec.get("desc"):
        text += f" / 정의: {definition}"
    return text


def _read_as(parsed: dict[str, Any], single: bool) -> str | None:
    """질문 이해가 질문의 어느 말을 이 답의 지표로 옮겼는가 ('외국인' → 외국인주민 수).
    답이 하나일 때만 안다 (지표마다 나눈 답은 어느 말이 어느 지표인지 기록이 없다)"""
    term, name = parsed.get("term"), parsed.get("indicator")
    if not single or not term or not name:
        return None
    return f"'{term}' → {name}"


def _certainly_other(target: dict[str, Any], name: str) -> bool:
    """계획이 사전 지표 이름을 직접 적었고(dict) 답의 지표도 사전 이름인데 서로 다르다:
    뜻을 물을 것 없이 다른 지표다 ('출생아 수 · 1인 가구 수'를 물었는데 '사망자 수')"""
    from app.agent import plan as planner

    return (
        bool(target.get("dict"))
        and bool(planner.dict_name(name))
        and not _same(target["dict"], name)
    )


async def same_by_meaning(
    question: str,
    parsed: dict[str, Any],
    target: dict[str, Any],
    part: dict[str, Any],
    single: bool = True,
) -> dict[str, Any] | None:
    """이 답이 그 대상에 대한 답인가 (Gemma 1회). 판단을 못 받으면 None (지금처럼 빠진 것으로)"""
    text = asked_same.user_text(
        question, target["span"], _answer_text(part, parsed), _read_as(parsed, single)
    )
    try:
        out = await _same_llm(text)
    except Exception as e:
        logger.warning("질문 분해 뜻 맞추기 실패: %s: %s", type(e).__name__, e)
        return None
    if out is None or not isinstance(out.get("answered"), bool):
        # 참 · 거짓이 아닌 답(글자 "false" 등)은 판단을 못 받은 것이다: 글자를 참으로 읽으면
        # 빠진 대상을 답했다고 보고 채우지 않는다
        return None
    return {"answered": out["answered"], "why": str(out.get("why") or "")[:160]}


async def match_by_meaning(
    question: str,
    parsed: dict[str, Any],
    pairs: list[tuple[dict, dict | None]],
    left: list[dict],
) -> tuple[list[tuple[dict, dict | None]], list[dict], list[dict]]:
    """글자 · 사전 이름 · 규칙(same_target)으로 못 맞춘 (답, 대상) 짝을 뜻으로 한 번 더 맞춘다
    (ASKED_SAME_LLM). 물은 대상은 사용자의 말이고 답의 지표는 시스템이 붙인 이름이라 글자는 대개
    다르고, 규칙은 연령 표현 · 일반어를 뺀 나머지가 이름 안에 있을 때만 잡는다.
    Gemma 를 못 쓰면 묻지 않는다 (지금 동작 그대로). 돌려주는 것: (짝, 남은 대상, 물은 기록)"""
    if not prefetch.usable():
        return pairs, left, []
    left, out, asked_log = list(left), [], []
    budget = SAME_ASK_MAX
    for part, hit in pairs:
        if hit is None:
            name = str(part.get("indicator") or part.get("subject") or "")
            for t in list(left):
                if budget <= 0 or _certainly_other(t, name):
                    continue
                budget -= 1
                said_ = await same_by_meaning(question, parsed, t, part, len(pairs) == 1)
                if said_ is None:
                    continue
                asked_log.append({"span": t["span"], "answer": name, **said_})
                if said_["answered"]:
                    hit = t
                    left.remove(t)
                    break
        out.append((part, hit))
    return out, left, asked_log


async def gap(question: str, parsed: dict[str, Any], result: dict[str, Any] | None) -> dict | None:
    """물은 대상 가운데 답에 없는 것. 계획이 없거나 나란히 놓는 결합이 아니면 None (지금 경로).
    missing: 범위 안인데 답에 없는 대상의 구절, out: 범위 밖 대상의 구절,
    extra: 답에 있지만 묻지 않은 것이 확실한 지표 이름 (답에서 뺀다).
    답한 지표 수가 아니라 지표가 실제로 같은지로 가른다: 'A · B'를 물었는데 'A · C'로 답했으면
    B는 빠졌고 C는 묻지 않았다. 이름이 달라 빠진 줄 안 같은 지표는 채울 때 같은 칸인지로 한 번
    더 거른다 (ask_session._fill_missing)"""
    p = await plan(question, call=False)
    if not p or not p.get("indicators"):
        return None
    if (p.get("combine") or {}).get("op") not in SIDE_BY_SIDE:
        return None
    want = targets(p, parsed)
    inside = [t for t in want if t["scope"] != "out"]
    parts = answered(result)
    pairs, left = match(parts, inside)
    left = [t for t in left if not _covered(t, parsed)]
    answered_names = {str(x.get("indicator") or "") for x in parts} - {""}
    left = [t for t in left if not _said_by_answer(question, t, answered_names)]
    extra = [
        name
        for part, hit in pairs
        if hit is None and _unasked(name := str(part.get("indicator") or ""), want)
    ]
    names = [str(x.get("indicator") or x.get("subject") or "") for x in parts]
    out = [
        t["span"]
        for t in want
        if t["scope"] == "out"
        and not any(_same(t["span"], n) or _same(t["name"], n) for n in names)
    ]
    if (
        len(inside) == 1
        and len(parts) == 1
        and left
        and not extra
        and same_target(left[0]["span"], names[0])
    ):
        # 물은 대상도 하나, 답한 값도 하나이고 구절이 답한 지표를 가리킨다: 이름만 달라 짝을 못
        # 지은 같은 대상이다. 빠졌다고 보고 표에서 또 계산하면 질문 하나에 값이 둘 나오고 표에서
        # 계산한 값이 첫 줄에 온다 (12/01)
        return {"missing": [], "out": out, "targets": len(want), "same_one": left[0]["span"]}
    same: list[dict[str, Any]] = []
    if left and get_settings().asked_same_llm:
        # 글자 · 사전 이름 · 규칙이 모두 못 맞춘 짝만 뜻으로 묻는다. 맞춰진 답은 묻지 않은 지표가
        # 아니니 extra 를 다시 센다
        pairs, left, same = await match_by_meaning(question, parsed, pairs, left)
        if any(x["answered"] for x in same):
            extra = [
                name
                for part, hit in pairs
                if hit is None and _unasked(name := str(part.get("indicator") or ""), want)
            ]
    need = {"missing": [t["span"] for t in left], "out": out, "targets": len(want)}
    if extra:
        need["extra"] = extra
    if same:
        need["same"] = same
    return need


def out_note(spans: list[str]) -> str:
    """범위 밖 대상을 답에 넣지 않았다는 안내"""
    names = ", ".join(f"'{s}'" for s in spans)
    return f"{josa(names, '은는')} 인구 통계 제공 범위 밖이라 답에 넣지 않았습니다."
