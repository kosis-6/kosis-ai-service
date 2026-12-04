"""통합 보고서 생성: 비교 검사 → LLM 문장 → 검증 → 자리표시자 채우기 (명세서 5장)

LLM은 수치 자리에 {r1.value} 같은 자리표시자를 쓴다. 결과가 둘 이상 걸린 문장은 그 값의 시점 ·
지역 · 지표도 {r1.subject}로 쓰고 코드가 채운다 (값과 지역 · 연도를 코드가 묶는다). 두 시점의
변화는 {c1.statement}를 선택하면 코드가 시점, 값, 방향을 한 문장으로 채운다.
LLM을 부르지 못하면 코드가 보고서를 쓴다.
"""

from __future__ import annotations

import json
import logging
import re
from importlib import import_module
from typing import Any

from app.prompts import report as prompt
from app.services.language.josa import josa, ro
from app.services.llm import llm_calls, llm_json
from app.services.llm import search_llm as search_llm
from app.services.presentation import figure as figure_mod
from app.services.reporting import report_compare, report_overview
from app.services.reporting.documents import report_claims
from app.services.statistics import indicators as indicators

logger = logging.getLogger(__name__)


MODEL = "HCX-007"


MAX_TOKENS = 1500


PLACEHOLDER = re.compile(r"\{([rc]\d+)\.value\}")


SUBJECT_PLACEHOLDER = re.compile(r"\{(r\d+)\.subject\}")


# 값 · 주어 자리표시자를 쓴 순서 ('{r1.subject}는 {r1.value}'): 값마다 바로 앞 주어가 그 결과인가
BOUND_PLACEHOLDER = re.compile(r"\{(r\d+)\.(subject|value)\}")


ANY_PLACEHOLDER = re.compile(r"\{[rc]\d+\.\w+\}")


# 주어 자리표시자 뒤 조사: 채운 말의 받침에 맞춘다
SUBJECT_JOSA = re.compile(r"\{(r\d+)\.subject\}(은|는|이|가|을|를|과|와|으로|로)?")


JOSA_PAIRS = {"은": "은는", "는": "은는", "이": "이가", "가": "이가", "을": "을를", "를": "을를",
              "과": "과와", "와": "과와"}  # fmt: skip


DIRECTION_PLACEHOLDER = re.compile(r"\{(c\d+)\.direction\}")


STATEMENT_PLACEHOLDER = re.compile(r"\{(c\d+)\.statement\}")


NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


CAUSAL = ("때문", "원인", "영향")


UP = re.compile(r"증가|늘|상승|높아|올라|커졌")


DOWN = re.compile(r"감소|줄|하락|낮아|떨어|작아졌")


# 담은 결과에 없는 추측 · 제언 · 근거 없는 정도 표현
SPECULATION = ("필요", "대비", "마련", "시사", "우려", "상당", "대부분", "급격", "크게", "심각")


# 비교 · 증감 표현: 코드가 계산한 비교(c*)를 근거로 달아야 쓸 수 있다
COMPARISON = re.compile(r"증가|감소|늘|줄|많|적|높|낮|상승|하락|보다|차이|커|작")


TREND = ("추세", "증가세", "감소세", "꾸준히")


STEADY = ("꾸준히", "계속", "지속", "줄곧", "매년")


PROJECTION = ("예상", "전망", "추계")


GUESS = ("예상", "전망", "추계", "것으로 보", "것으로 예측", "될 것")


SECTIONS = ("summary", "analysis")


# 말로 쓴 배수 · 절반: 숫자 검사를 비껴간다. 계산된 비교(c*)에도 배수는 없다
MULTIPLE = re.compile(
    r"(?:두|세|네|다섯|여섯|일곱|여덟|아홉|열|몇|\d+(?:\.\d+)?)\s*배(?!경|치|우|달|구|추)|절반|곱절|갑절"
)


YEAR_WORD = re.compile(r"((?:19|20)\d{2})\s*년")


YEAR_ONLY = re.compile(r"(?:19|20)\d{2}")


REGION_TAIL = re.compile(r"(특별자치시|특별자치도|특별시|광역시|도)$")


METRO_SHORT = re.compile(r"^(서울|부산|대구|인천|대전|울산|세종)시$")


PROVINCE_NAME = re.compile(
    r"(?<![가-힣])(?:서울(?:특별시|시)?|(?:부산|대구|인천|대전|울산)(?:광역시|시)?|광주(?:광역시)?"
    r"|세종(?:특별자치시|시)?|경기(?:도)?|강원(?:특별자치도|도)?|제주(?:특별자치도|도)?"
    r"|전북(?:특별자치도)?|(?:충청|전라|경상)[남북]도|충북|충남|전남|경북|경남|전국)"
    r"(?=(?:은|는|이|가|의|을|를|과|와|에(?:서)?|도)?(?:[^가-힣]|$))"
)


# 코드가 문장을 쓰는 비교: 두 시점 변화 · 추이 · 지역 · 성별 차이 (어느 쪽이 큰지 · 어느 값이
# 어느 시점 · 지역의 것인지를 LLM이 글로 묶지 않게)
STATED = ("change", "series_change", "gap")


# 차이를 '많습니다'로 말하는 단위 (그 밖은 '높습니다')
COUNT_UNITS = ("명", "가구", "건", "개", "곳", "세대", "호")


# 추이 문장에 중간 시점 값을 모두 적는 최대 시점 수 (넘으면 처음 · 끝만, 시점별 값은 보고서 그림에)
MAX_LISTED_ROWS = 6


def llm_input(title: str, purpose: str | None, items: list[dict], cmp: dict) -> dict[str, Any]:
    """LLM에 줄 것: 이름 · 조건 · 단위 · 방향. 값은 주지 않는다"""
    return {
        "title": title,
        "purpose": purpose,
        "items": [
            {
                "id": it["id"],
                "label": it["figure"].get("label"),
                "indicator": it["figure"].get("indicator"),
                "kind": it["figure"].get("kind"),
                "unit": it["figure"].get("unit"),
                "value": None if it["figure"].get("value") is None else f"{{{it['id']}.value}}",
                "subject": f"{{{it['id']}.subject}}",
                "conditions": it["figure"].get("conditions"),
                "projection": bool(it["figure"].get("is_projection")),
            }
            for it in items
        ],
        "derived": [
            {
                "id": d["id"],
                "of": d["of"],
                "meaning": d["meaning"],
                "unit": d["unit"],
                # 추이 결과의 변화도 코드가 문장을 쓴다
                **(
                    {"statement": f"{{{d['id']}.statement}}"}
                    if d["kind"] in STATED
                    else {"direction": d["direction"]}
                ),
                **({"steady": d["steady"]} if "steady" in d else {}),
            }
            for d in cmp["derived"]
        ],
        "not_comparable": [{"pair": x["pair"], "why": x["why"]} for x in cmp["not_comparable"]],
        "trend_ok": cmp["trend_ok"],
    }


def fill(
    text: str,
    values: dict[str, str],
    units: dict[str, str] | None = None,
    subjects: dict[str, str] | None = None,
) -> str:
    """자리표시자를 값으로 바꾼다. 값에 단위가 들어 있으니 바로 뒤에 LLM이 다시 쓴 단위는 지운다.
    주어 자리표시자 뒤 조사는 채운 말의 받침에 맞춘다"""
    for key, unit in (units or {}).items():
        if unit:
            pattern = r"(\{" + key + r"\.value\})\s*" + re.escape(unit)
            text = re.sub(pattern, r"\1", text)

    def subject(m: re.Match) -> str:
        word = (subjects or {}).get(m.group(1), "")
        if not m.group(2):
            return word
        return ro(word) if m.group(2) in ("으로", "로") else josa(word, JOSA_PAIRS[m.group(2)])

    text = SUBJECT_JOSA.sub(subject, text)
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


def subject_of(it: dict) -> str:
    """값의 시점 · 지역 · 지표 ('2024년 서울특별시 총인구'). 추이 결과의 값은 마지막 시점 값"""
    f = it["figure"]
    cond = f.get("conditions") or {}
    when = cond.get("period")
    if f.get("kind") == "series" and f.get("rows"):
        when = f["rows"][-1].get("label") or when
    return figure_mod.name_of(
        when, cond.get("region"), cond.get("sex"), cond.get("ages"), f.get("indicator") or ""
    )


@llm_calls.staged("report_write")
async def _ask(messages: list[dict]) -> tuple[dict | None, str]:
    """문장 JSON 과 쓴 LLM 이름 (REPORT_LLM=auto 면 Gemma 가 안 될 때 hcx)"""
    result, used = await search_llm.report_chat(
        MODEL,
        messages,
        thinking={"effort": "none"},
        maxCompletionTokens=MAX_TOKENS,
        temperature=0.2,
    )
    return llm_json.loads(result.content)[0], used


def _fallback(items: list[dict]) -> dict[str, list[dict]]:
    """LLM 없이: 각 결과의 요약 첫 문장 (코드가 만든 문장이라 숫자가 결과 그대로다)"""
    lines = []
    for it in items:
        # 한 답에 지표가 여럿이면 답의 요약 첫 문장이 모든 지표를 말해 결과마다 되풀이된다
        shared = it.get("shared")
        headline = "" if shared else ((it["snapshot"].get("summary") or {}).get("headline") or "")
        headline = headline.strip()
        if not headline:
            headline = f"{it['figure'].get('label')}: {report_compare.value_text(it)}"
        if it["figure"].get("is_projection") and not any(w in headline for w in PROJECTION):
            headline += " (장래추계 예상값)"
        lines.append({"text": headline, "refs": [it["id"]]})
    return {"summary": lines, "analysis": []}


def body_length(content: dict) -> int:
    return sum(
        len(line["text"].strip()) for section in SECTIONS for line in content.get(section) or []
    )


def _compact_sections(sections: dict[str, list[dict]], statements: dict[str, dict]) -> dict:
    """시점 비교 문장에 시점별 수치가 모두 있으면 중복 소개를 덜어낸다."""
    comparisons = {line["text"] for line in statements.values()}
    covered = {
        ref
        for section in SECTIONS
        for line in sections[section]
        if line["text"] in comparisons
        for ref in PLACEHOLDER.findall(line["text"])
        if ref.startswith("r")
    }
    seen = set()
    compact = {section: [] for section in SECTIONS}
    for section in SECTIONS:
        for line in sections[section]:
            refs = frozenset(line["refs"])
            key = (line["text"], refs)
            if key in seen or (refs and refs <= covered):
                continue
            compact[section].append(line)
            seen.add(key)
    if not compact["summary"] and compact["analysis"]:
        compact["summary"].append(compact["analysis"].pop(0))
    return compact


async def write(
    title: str,
    purpose: str | None,
    snapshots: list[dict],
    style: str | None = None,
    *,
    compact: bool = False,
) -> dict[str, Any]:
    """보고서 content. snapshots 는 report_items 행({turn_id, snapshot})을 순서대로"""
    items = report_compare.items_of(snapshots)
    if not items:
        raise ValueError("담긴 결과가 없습니다")
    cmp = report_compare.compare(items)
    if title == report_overview.DEFAULT_TITLE:
        title = report_overview.title_of(items)
    allowed = report_claims._allowed_numbers(title, purpose, items, cmp)
    messages = [
        {"role": "system", "content": prompt.SYSTEM},
        {
            "role": "user",
            "content": json.dumps(
                {**llm_input(title, purpose, items, cmp), **({"style": style} if style else {})},
                ensure_ascii=False,
            ),
        },
    ]
    sections, dropped, how, warnings = None, [], "", []
    for attempt in range(2):
        try:
            out, how = await _ask(messages)
        except Exception as e:  # HCX · Gemma 오류: 코드 문장으로 만든다
            logger.warning("보고서 문장 LLM 실패: %s", e)
            warnings.append("자동 분석 문장을 만들지 못해 코드로 생성한 문장을 실었습니다.")
            break
        kept, problems, dropped = report_claims.check(out, items, cmp, allowed)
        if not problems or (attempt == 1 and kept["summary"]):
            # 두 번째에도 걸리면 걸린 문장만 빼고 쓴다 (요약이 하나도 안 남으면 대체 문장)
            sections = kept
            if bad_lines := [d for d in dropped if d["why"] in problems]:
                warnings.append(f"검증을 통과하지 못한 문장 {len(bad_lines)}개는 뺐습니다.")
            if missing := set(
                report_claims.unvalued(kept, items)
            ):  # 값이 빠진 결과는 코드 요약 문장으로 채운다
                more = [x for x in _fallback(items)["summary"] if x["refs"][0] in missing]
                sections = {**kept, "analysis": kept["analysis"] + more}
            break
        logger.info("보고서 문장 검증 %d회차 문제: %s", attempt + 1, problems)
        messages += [
            {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
            {
                "role": "user",
                "content": prompt.RETRY.format(problems="\n".join(f"- {p}" for p in problems)),
            },
        ]
    else:
        warnings.append("자동 분석 문장이 검증을 통과하지 못해 코드로 생성한 문장을 실었습니다.")
    if sections is None:
        sections, how = _fallback(items), "fallback"
    statements = report_claims._change_statements(items, cmp)
    if statements and not any(
        statements.keys() & set(line["refs"]) for lines in sections.values() for line in lines
    ):
        sections["analysis"].append(next(iter(statements.values())))
    if compact:
        sections = _compact_sections(sections, statements)
    values = {it["id"]: report_compare.value_text(it) for it in items}
    values |= {d["id"]: report_compare.value_text(d) for d in cmp["derived"]}
    units = {it["id"]: it["figure"].get("unit") or "" for it in items}
    units |= {d["id"]: d.get("unit") or "" for d in cmp["derived"]}
    subjects = {it["id"]: subject_of(it) for it in items}
    return {
        "title": title,
        "purpose": purpose,
        "generated_by": how,
        "scope": report_overview.scope_of(items),
        "overview": report_overview.overview(items, cmp),
        "charts": report_overview.comparison_charts(items),
        "summary": [
            {**s, "text": fill(s["text"], values, units, subjects)} for s in sections["summary"]
        ],
        "analysis": [
            {**s, "text": fill(s["text"], values, units, subjects)} for s in sections["analysis"]
        ],
        "limits": cmp["limits"],
        "items": [
            {
                "id": it["id"],
                "turn_id": it["turn_id"],
                "question": it["snapshot"].get("question"),
                "label": it["figure"].get("label"),
                "value_text": values[it["id"]] if it["figure"].get("value") is not None else None,
                "figure": it["figure"],
                "sources": it["snapshot"].get("sources") or [],
                "chart": it["snapshot"].get("chart"),
            }
            for it in items
        ],
        "derived": [{**d, "value_text": values[d["id"]]} for d in cmp["derived"]],
        "not_comparable": cmp["not_comparable"],
        "dropped": dropped,
        "warnings": warnings,
    }


_MOVED = {
    "_allowed_numbers": "app.services.reporting.documents.report_claims",
    "_change_statements": "app.services.reporting.documents.report_claims",
    "check": "app.services.reporting.documents.report_claims",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
