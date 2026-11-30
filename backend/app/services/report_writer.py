"""통합 보고서 생성: 비교 검사 → LLM 문장 → 검증 → 자리표시자 채우기 (명세서 5장)

LLM은 수치 자리에 {r1.value} 같은 자리표시자를 쓴다. 두 시점의 변화는 {c1.statement}를
선택하면 코드가 시점, 값, 방향을 한 문장으로 채운다. LLM을 부르지 못하면 코드가 보고서를 쓴다.
"""

import json
import logging
import re
from typing import Any

from app.core.config import get_settings
from app.prompts import report as prompt
from app.services import llm_calls, llm_json, report_compare, search_llm
from app.services.hcx_client import HcxClient
from app.services.josa import josa

logger = logging.getLogger(__name__)

MODEL = "HCX-007"
MAX_TOKENS = 1500
PLACEHOLDER = re.compile(r"\{([rc]\d+)\.value\}")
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
                    if d["kind"] in ("change", "series_change")
                    else {"direction": d["direction"]}
                ),
                **({"steady": d["steady"]} if "steady" in d else {}),
            }
            for d in cmp["derived"]
        ],
        "not_comparable": [{"pair": x["pair"], "why": x["why"]} for x in cmp["not_comparable"]],
        "trend_ok": cmp["trend_ok"],
    }


def _allowed_numbers(title: str, purpose: str | None, items: list[dict], cmp: dict) -> set[str]:
    """문장에 직접 써도 되는 숫자: 결과의 이름 · 조건 · 비교 뜻에 있는 숫자. 제목 · 목적은 연도만
    (제목의 숫자로 LLM 문장의 같은 숫자가 통과하지 않게)"""
    words = [" ".join(YEAR_ONLY.findall(f"{title} {purpose or ''}"))]
    for it in items:
        f = it["figure"]
        words += [f.get("label") or "", f.get("indicator") or ""]
        words += [str(v) for v in (f.get("conditions") or {}).values() if v]
    words += [d["meaning"] for d in cmp["derived"]]
    return {n for w in words for n in NUMBER.findall(w)}


def _subject(figure: dict) -> str:
    conditions = figure.get("conditions") or {}
    parts = (
        conditions.get("region"),
        conditions.get("sex"),
        conditions.get("ages"),
        figure.get("indicator"),
    )
    return " ".join(s for s in parts if s) or "값"


def _num(value: float, unit: str) -> str:
    return report_compare.value_text({"figure": {"value": value, "unit": unit}})


def _series_statement(it: dict, d: dict) -> dict | None:
    """추이 결과 하나: 처음 → 끝 증감과 시점별 값.
    대표 값({rN.value})은 마지막 시점 값뿐이다. LLM이 '처음~끝 구간의 값'처럼 쓰지 않게
    코드가 쓴다"""
    f = it["figure"]
    unit = f.get("unit") or ""
    rows = [r for r in f.get("rows") or [] if r.get("value") is not None]
    if len(rows) < 2:
        return None
    mark = "추계값 " if f.get("is_projection") else ""
    first, last = rows[0], rows[-1]
    source = f"{first['label']}({mark}{_num(first['value'], unit)})"
    target = f"{last['label']}({mark}{{{it['id']}.value}})"
    change = (
        f"{target}까지 같은 값이었습니다."
        if d["direction"] == "같음"
        else f"{target}으로 {d['direction']}했습니다 (증감 {{{d['id']}.value}})."
    )
    middle = ""
    if 2 < len(rows) <= MAX_LISTED_ROWS:
        middle = ", ".join(f"{r['label']}({mark}{_num(r['value'], unit)})" for r in rows[1:-1])
        middle += "을 거쳐 "
    text = f"{josa(_subject(f), '은는')} {source}에서 {middle}{change}"
    return {"text": text, "refs": sorted([it["id"], d["id"]])}


def _change_statements(items: list[dict], cmp: dict) -> dict[str, dict]:
    """두 시점과 해당 수치, 증감 방향을 한 단위로 렌더링한다. 추이 결과 하나의 변화도 같다"""
    figures = {it["id"]: it["figure"] for it in items}
    by_id = {it["id"]: it for it in items}
    statements = {}
    for d in cmp["derived"]:
        if d["kind"] == "series_change":
            if line := _series_statement(by_id[d["of"][0]], d):
                statements[d["id"]] = line
            continue
        if d["kind"] != "change":
            continue
        start, end = d["of"]
        a, b = figures[start], figures[end]
        conditions = a["conditions"]
        subject = _subject(a)
        source_value = f"{'추계값 ' if a.get('is_projection') else ''}{{{start}.value}}"
        target_value = f"{'추계값 ' if b.get('is_projection') else ''}{{{end}.value}}"
        source = f"{conditions['period']}({source_value})"
        target = f"{b['conditions']['period']}({target_value})"
        change = (
            f"{target}까지 같은 값이었습니다."
            if d["direction"] == "같음"
            else f"{target}으로 {d['direction']}했습니다 (증감 {{{d['id']}.value}})."
        )
        statements[d["id"]] = {
            "text": f"{josa(subject, '은는')} {source}에서 {change}",
            "refs": sorted([start, end, d["id"]]),
        }
    return statements


def check(
    out: dict | None, items: list[dict], cmp: dict, allowed: set[str]
) -> tuple[dict[str, list[dict]], list[str], list[dict]]:
    """(쓸 문장, 다시 쓰게 할 문제, 버린 문장)"""
    if not isinstance(out, dict):
        return {section: [] for section in SECTIONS}, ["JSON을 읽지 못했습니다."], []
    by_id = {it["id"]: it for it in items}
    valued = {i for i, it in by_id.items() if it["figure"].get("value") is not None}
    valued |= {d["id"] for d in cmp["derived"]}
    known = set(by_id) | {d["id"] for d in cmp["derived"]}
    projected = {i for i, it in by_id.items() if it["figure"].get("is_projection")}
    directions = {
        d["id"]: d["direction"]
        for d in cmp["derived"]
        if d["kind"] != "change" and d["direction"] in ("증가", "감소")
    }
    statements = _change_statements(items, cmp)
    change_pairs = {d["id"]: set(d["of"]) for d in cmp["derived"] if d["kind"] == "change"}
    # 추이 결과의 값({rN.value})은 마지막 시점 값뿐이다.
    # 그 결과를 근거로 단 문장은 코드 추이 문장으로 바꾼다
    series_of = {
        d["of"][0]: d["id"]
        for d in cmp["derived"]
        if d["kind"] == "series_change" and d["id"] in statements
    }
    used_statements: set[str] = set()
    blocked = [set(x["pair"]) for x in cmp["not_comparable"]]
    steady = {d["id"] for d in cmp["derived"] if d.get("steady")}
    problems: list[str] = []
    dropped: list[dict] = []
    kept: dict[str, list[dict]] = {}

    def bad(text: str, why: str) -> None:
        problems.append(why)
        dropped.append({"text": text, "why": why})

    for section in SECTIONS:
        kept[section] = []
        for s in out.get(section) or []:
            if not isinstance(s, dict) or not isinstance(s.get("text"), str):
                continue
            text = " ".join(s["text"].split())
            direction_refs = DIRECTION_PLACEHOLDER.findall(text)
            used = PLACEHOLDER.findall(text)
            refs = {r for r in s.get("refs") or [] if isinstance(r, str)} | set(
                used + direction_refs
            )
            statement_ids = set(STATEMENT_PLACEHOLDER.findall(text)) | (refs & statements.keys())
            statement_ids.update(key for key, pair in change_pairs.items() if pair <= refs)
            # 추이 결과를 근거로 단 문장 (지역 · 성별 차이(gap)를 함께 단 문장은 원래 검사로)
            if not refs & (known - set(by_id) - statements.keys()):
                statement_ids.update(series_of[r] for r in refs if r in series_of)
            if statement_ids:
                if len(statement_ids) != 1 or not statement_ids <= statements.keys():
                    bad(text, "한 문장에는 확인된 시점 비교 {cN.statement} 하나만 쓰세요.")
                    continue
                (key,) = statement_ids
                # 시점 비교를 특정할 수 있으면 모델이 쓴 문장 전체를 계산 결과로 교체한다.
                if key not in used_statements:
                    kept[section].append(statements[key])
                    used_statements.add(key)
                continue
            if any(ref not in directions for ref in direction_refs):
                bad(text, "계산된 증감 방향이 없는 자리표시자를 썼습니다.")
                continue
            text = DIRECTION_PLACEHOLDER.sub(lambda match: directions[match[1]], text)
            if unknown := [u for u in used if u not in valued]:
                bad(text, f"없는 자리표시자를 썼습니다: {', '.join(sorted(set(unknown)))}")
                continue
            if stray := [n for n in NUMBER.findall(PLACEHOLDER.sub("", text)) if n not in allowed]:
                bad(text, f"숫자를 직접 썼습니다 ({', '.join(stray)}). 자리표시자를 쓰세요.")
                continue
            if MULTIPLE.search(PLACEHOLDER.sub("", text)):
                bad(text, f"배수 · 절반을 말로 썼습니다. 계산된 값만 자리표시자로 쓰세요: {text}")
                continue
            if why := _other_result(text, refs, by_id, cmp):
                bad(text, f"{why}: {text}")
                continue
            if any(w in text for w in CAUSAL):
                bad(text, f"원인이나 영향을 썼습니다: {text}")
                continue
            if hit := [w for w in SPECULATION if w in text]:
                bad(text, f"결과에 없는 추측 · 제언 · 정도 표현({', '.join(hit)}): {text}")
                continue
            if COMPARISON.search(PLACEHOLDER.sub("", text)) and not any(
                r.startswith("c") for r in refs
            ):
                bad(text, f"비교 · 증감은 derived(c*)를 refs 에 넣을 때만 씁니다: {text}")
                continue
            if wrong := _wrong_direction(text, refs, cmp):
                bad(text, f"{wrong} 방향이 계산과 반대입니다: {text}")
                continue
            if not cmp["trend_ok"] and any(w in text for w in TREND):
                bad(text, f"trend_ok 가 false 인데 추세 표현을 썼습니다: {text}")
                continue
            if any(w in text for w in STEADY) and not refs & steady:
                bad(text, f"steady 인 derived 없이 '꾸준히/계속'을 썼습니다: {text}")
                continue
            if refs & projected and not any(w in text for w in PROJECTION):
                bad(text, f"추계 결과를 쓰면서 '예상/전망/추계'가 없습니다: {text}")
                continue
            if not refs & projected and any(w in text for w in GUESS):
                bad(text, f"실제 통계를 예상 · 전망처럼 썼습니다 (실측값은 '~였습니다'): {text}")
                continue
            if not refs or not refs <= known:
                dropped.append({"text": text, "why": "근거(refs)가 없거나 모르는 id"})
                continue
            if any(pair <= refs for pair in blocked):
                dropped.append({"text": text, "why": "비교할 수 없는 두 결과를 한 문장에 씀"})
                continue
            kept[section].append({"text": text, "refs": sorted(refs)})
    if not problems and not kept["summary"]:
        problems.append("summary 가 비었습니다.")
    if missing := unvalued(kept, items):
        problems.append(
            f"값이 있는 결과는 {{rN.value}}로 한 번씩은 쓰세요. 빠진 것: {', '.join(missing)}"
        )
    return kept, problems, dropped


def _region_stem(name: str | None) -> str:
    return REGION_TAIL.sub("", (name or "").split()[-1] if name else "")


def _other_result(text: str, refs: set[str], by_id: dict, cmp: dict) -> str | None:
    """{rN.value}를 쓴 문장이 그 결과가 아닌 다른 결과의 연도 · 지역을 말하는가
    (r1이 '2025년 서울'인데 '2020년 부산 인구는 {r1.value}')"""
    used = {u for u in PLACEHOLDER.findall(text) if u in by_id}
    if not used:
        return None
    mine = [by_id[r]["figure"] for r in refs if r in by_id]
    mine_words = " ".join(
        [f.get("label") or "" for f in mine]
        + [str((f.get("conditions") or {}).get("period") or "") for f in mine]
        + [r.get("label") or "" for f in mine for r in f.get("rows") or []]
        + [d["meaning"] for d in cmp["derived"] if d["id"] in refs]
    )
    years = set(YEAR_ONLY.findall(mine_words))
    if wrong := [y for y in YEAR_WORD.findall(PLACEHOLDER.sub("", text)) if y not in years]:
        return f"근거 결과에 없는 연도({', '.join(wrong)})를 썼습니다"
    own = {_region_stem((f.get("conditions") or {}).get("region")) for f in mine}
    others = {
        _region_stem((it["figure"].get("conditions") or {}).get("region"))
        for i, it in by_id.items()
        if i not in refs
    }
    if wrong := sorted(s for s in others - own if len(s) >= 2 and s in text):
        return f"근거 결과가 아닌 다른 결과의 지역({', '.join(wrong)})을 썼습니다"
    return _misbound(text, by_id)


def _figure_years(figure: dict) -> set[str]:
    words = [figure.get("label") or "", str((figure.get("conditions") or {}).get("period") or "")]
    words += [r.get("label") or "" for r in figure.get("rows") or []]
    return set(YEAR_ONLY.findall(" ".join(words)))


# 값 바로 뒤 괄호에 쓴 말 ('{r1.value}(부산광역시)' · '{r1.value}명(2020년)'): 그 값의 지역 · 연도
AFTER_VALUE = re.compile(r"^\s*[가-힣%]{0,3}\s*\(([^()]*)\)")
# 비교 기준 표지: 이 말이 붙은 지역 · 연도는 견주는 기준이라 값의 것이 아니다
BASE_MARK = r"\s*(?:보다|대비|에\s*비해|에\s*비하면|[과와]\s*비교)"
BASE_REGION = re.compile(r"\S*?" + BASE_MARK)
# 연도는 시작점('2020년에서 · 2020년부터')도 기준이다
BASE_YEAR = re.compile(rf"(?:{BASE_MARK}|\s*(?:에서|부터))")
# 절 경계: 쉼표 · 쌍점, 서술어 뒤의 이음말 ('…였고 ' · '…많으며 ' · '…지만 ' · '…는데 ')
CLAUSE_END = re.compile(r"[,;·]|(?<=[가-힣])(?:고|며|지만|는데)\s+")
# 지역 뒤의 주어 · 서술 표지 ('서울특별시가' · '서울특별시는' · '서울특별시였'): 그 절의 값의 지역
SUBJECT_TAIL = re.compile(r"\S*?(?:이|가|은|는|였|이었|입니다|이다)(?=[\s,.]|$)")


def _misbound(text: str, by_id: dict) -> str | None:
    """값마다 그 값에 붙여 쓴 지역 · 연도가 그 결과의 것인가. 문장 전체의 지역 · 연도가 근거
    안에 있어도 두 결과의 값을 바꿔 붙이면 틀린 문장이다 ('서울 {r2.value}, 부산 {r1.value}' ·
    '{r1.value}(부산), {r2.value}(서울)' · '{r2.value}로 서울이 가장 많고').
    값마다 바로 뒤 괄호, 없으면 바로 앞(앞 값과 그 괄호 뒤부터)에 쓴 것을 본다. 값이 하나뿐인
    절은 값 뒤에 주어로 쓴 지역도 그 값의 것이다 ('부산광역시의 두 배' · '전국 평균보다'는 아님)"""
    stems = {
        i: _region_stem((it["figure"].get("conditions") or {}).get("region"))
        for i, it in by_id.items()
    }
    known = {s for s in stems.values() if len(s) >= 2}
    for clause in CLAUSE_END.split(text):
        alone = sum(1 for m in PLACEHOLDER.finditer(clause) if m.group(1) in by_id) == 1
        start = 0
        for m in PLACEHOLDER.finditer(clause):
            segment, rid = clause[start : m.start()], m.group(1)
            after = AFTER_VALUE.match(clause[m.end() :])
            start = m.end() + (after.end() if after else 0)
            if rid not in by_id:  # 비교 값(cN)은 두 결과에 걸친다
                continue
            own = after[1] if after and _regions_in(after[1], known) else ""
            near = own or segment
            where = "뒤에" if own else "앞에"
            if why := _bound_wrong(rid, _regions_in(near, known), near, by_id, stems, where):
                return why
            subjects = _regions_in(clause[start:], known, SUBJECT_TAIL) if alone else []
            if why := _bound_wrong(rid, subjects, "", by_id, stems, "뒤에"):
                return why
    return None


def _bound_wrong(rid, regions, years_text, by_id, stems, where) -> str | None:
    if wrong := [s for s in regions if s != stems[rid]]:
        return f"{{{rid}.value}} {where} 그 결과가 아닌 지역({wrong[-1]})을 썼습니다"
    years = _value_years(years_text)
    if wrong := [y for y in years if y not in _figure_years(by_id[rid]["figure"])]:
        return f"{{{rid}.value}} {where} 그 결과가 아닌 연도({wrong[-1]}년)를 썼습니다"
    return None


def _regions_in(text: str, stems: set[str], tail: re.Pattern | None = None) -> list[str]:
    """글에 쓴 결과 지역 (쓴 순서). 비교 기준('부산보다')은 빼고, tail 이 있으면 그 뒤말이
    붙은 것만"""
    found = sorted(
        (m.start(), stem)
        for stem in stems
        for m in re.finditer(re.escape(stem), text)
        if not BASE_REGION.match(text[m.end() :]) and (tail is None or tail.match(text[m.end() :]))
    )
    return [stem for _, stem in found]


def _value_years(segment: str) -> list[str]:
    """구간에서 값의 연도로 쓴 것. 비교 기준('2020년보다' · '2020년에서')은 빼고"""
    return [m[1] for m in YEAR_WORD.finditer(segment) if not BASE_YEAR.match(segment[m.end() :])]


def _wrong_direction(text: str, refs: set[str], cmp: dict) -> str | None:
    """추이 결과의 방향과 반대 말을 썼으면 그 id"""
    plain = PLACEHOLDER.sub("", text)
    up, down = bool(UP.search(plain)), bool(DOWN.search(plain))
    for d in cmp["derived"]:
        if d["id"] not in refs or d["kind"] != "series_change":
            continue
        if d["direction"] == "증가" and down and not up:
            return d["id"]
        if d["direction"] == "감소" and up and not down:
            return d["id"]
    return None


def unvalued(kept: dict[str, list[dict]], items: list[dict]) -> list[str]:
    """값이 있는데 어느 문장에도 그 값({rN.value})이 나오지 않은 결과"""
    shown = {u for sec in kept.values() for x in sec for u in PLACEHOLDER.findall(x["text"])}
    return [
        it["id"] for it in items if it["figure"].get("value") is not None and it["id"] not in shown
    ]


def fill(text: str, values: dict[str, str], units: dict[str, str] | None = None) -> str:
    """자리표시자를 값으로 바꾼다. 값에 단위가 들어 있으니 바로 뒤에 LLM이 다시 쓴 단위는 지운다"""
    for key, unit in (units or {}).items():
        if unit:
            pattern = r"(\{" + key + r"\.value\})\s*" + re.escape(unit)
            text = re.sub(pattern, r"\1", text)
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


@llm_calls.staged("report_write")
async def _ask(messages: list[dict]) -> dict | None:
    settings = get_settings()
    client = (
        search_llm.GemmaClient(retry_waits=()) if settings.report_llm == "gemma" else HcxClient()
    )
    result = await client.chat(
        MODEL,
        messages,
        thinking={"effort": "none"},
        maxCompletionTokens=MAX_TOKENS,
        temperature=0.2,
    )
    return llm_json.loads(result.content)[0]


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
    allowed = _allowed_numbers(title, purpose, items, cmp)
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
    sections, dropped, how, warnings = None, [], get_settings().report_llm, []
    for attempt in range(2):
        try:
            out = await _ask(messages)
        except Exception as e:  # HCX · Gemma 오류: 코드 문장으로 만든다
            logger.warning("보고서 문장 LLM 실패: %s", e)
            warnings.append("자동 분석 문장을 만들지 못해 코드로 생성한 문장을 실었습니다.")
            break
        kept, problems, dropped = check(out, items, cmp, allowed)
        if not problems or (attempt == 1 and kept["summary"]):
            # 두 번째에도 걸리면 걸린 문장만 빼고 쓴다 (요약이 하나도 안 남으면 대체 문장)
            sections = kept
            if bad_lines := [d for d in dropped if d["why"] in problems]:
                warnings.append(f"검증을 통과하지 못한 문장 {len(bad_lines)}개는 뺐습니다.")
            if missing := set(unvalued(kept, items)):  # 값이 빠진 결과는 코드 요약 문장으로 채운다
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
    statements = _change_statements(items, cmp)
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
    return {
        "title": title,
        "purpose": purpose,
        "generated_by": how,
        "summary": [{**s, "text": fill(s["text"], values, units)} for s in sections["summary"]],
        "analysis": [{**s, "text": fill(s["text"], values, units)} for s in sections["analysis"]],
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
