from __future__ import annotations

import copy
import re
from typing import Any

from app.services.calculation import plan_exec as pe
from app.services.language import agegroup

YEAR_EXPR = re.compile(r"^(?:(?:19|20)\d{2}|latest(?:-\d{1,2})?)$")
YEAR_RANGE = re.compile(
    r"^(?:(?:19|20)\d{2}~(?:19|20)\d{2}|latest(?:-\d{1,2})?~latest(?:-\d{1,2})?)$"
)
NULL_OR = lambda t: {"anyOf": [{"type": "null"}, t]}  # noqa: E731

STEP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": list(pe.OPS)},
        "indicator": NULL_OR({"type": "integer"}),
        "regions": NULL_OR(
            {
                "anyOf": [
                    {"type": "string", "enum": ["all"]},
                    {"type": "array", "items": {"type": "string"}},
                    {
                        "type": "object",
                        "properties": {"from_step": {"type": "integer"}},
                        "required": ["from_step"],
                    },
                ]
            }
        ),
        "years": NULL_OR({"type": "array", "items": {"type": "string"}, "maxItems": 2}),
        "sex": NULL_OR({"type": "string", "enum": ["남", "여", "계"]}),
        "of": NULL_OR({"type": "integer"}),
        "from": NULL_OR({"type": "string"}),
        "to": NULL_OR({"type": "string"}),
        "how": NULL_OR(
            {"type": "string", "enum": sorted({*pe.CHANGE_HOW, *pe.COMBINE_HOW, *pe.AGG_HOW})}
        ),
        "over": NULL_OR({"type": "string", "enum": list(pe.AGG_OVER)}),
        "a": NULL_OR({"type": "integer"}),
        "b": NULL_OR({"type": "integer"}),
        "scale": NULL_OR({"type": "number"}),
        "top": NULL_OR({"type": "integer"}),
        "top_pct": NULL_OR({"type": "number"}),
        "ascending": NULL_OR({"type": "boolean"}),
        "assumed": NULL_OR({"type": "boolean"}),
        "cond": NULL_OR(
            {
                "type": "object",
                "properties": {
                    k: {
                        "anyOf": [
                            {"type": "number"},
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {"from_step": {"type": "integer"}},
                                "required": ["from_step"],
                            },
                        ]
                    }
                    for k in pe.FILTER_KEYS
                },
            }
        ),
        "every": NULL_OR({"type": "boolean"}),
        "why": {"type": "string"},
    },
    "required": ["op", "why"],
}

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "step": {"type": "integer"},
        "with": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["step", "with"],
}


def schema(base: dict[str, Any]) -> dict[str, Any]:
    """계획 스키마에 steps와 answer를 더한다."""
    s = copy.deepcopy(base)
    s["properties"]["steps"] = {"type": "array", "items": STEP_SCHEMA, "maxItems": pe.MAX_STEPS}
    s["properties"]["answer"] = ANSWER_SCHEMA
    s["required"] = list(dict.fromkeys([*s.get("required", []), "steps", "answer"]))
    return s


_KEYS = {
    "get": ("indicator", "regions", "years", "sex"),
    "change": ("of", "from", "to", "how"),
    "combine": ("a", "b", "how", "scale"),
    "rank": ("of", "top", "top_pct", "ascending", "assumed"),
    "filter": ("of", "cond", "every"),
    "pick": ("of", "regions"),
    "aggregate": ("of", "how", "over"),
    "parent": ("of",),
}


def _clean(step: dict[str, Any]) -> dict[str, Any]:
    """연산에 쓰는 칸만 남기고 null 은 뺀다 (LLM 이 스키마 때문에 모든 칸을 채워 보낸다)."""
    op = step.get("op")
    out: dict[str, Any] = {"op": op}
    for k in _KEYS.get(op, ()):
        v = step.get(k)
        if v is None:
            continue
        if k == "cond" and isinstance(v, dict):
            v = {ck: cv for ck, cv in v.items() if cv is not None}
        out[k] = v
    if step.get("why"):
        out["why"] = str(step["why"])[:120]
    if op == "get" and "regions" not in out:
        out["regions"] = "all"
    if op == "change" and "how" not in out:
        out["how"] = "diff"
    if op == "aggregate" and "over" not in out:
        out["over"] = "regions"
    if op == "filter" and out.get("every") is False:
        out.pop("every")
    if op == "rank" and not out.get("assumed"):
        out.pop("assumed", None)
    if op == "combine" and "how" not in out:
        out["how"] = _combine_how(str(step.get("why") or ""))
    return out


def _split_conds(raw: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[int]]:
    """combine과 rank 안에 적힌 cond를 뒤따르는 filter 단계로 뺀다.

    combine.cond로 적힌 조건은 실행할 때 버려진다. 단계를 끼운 만큼 뒤 단계가 가리키는 번호도 민다.

    Returns:
        단계 목록과, 원래 단계 번호마다의 새 번호 목록.
    """
    out: list[dict[str, Any]] = []
    shift: list[int] = []
    for s in raw:
        s = dict(s)
        cond = s.pop("cond", None) if s.get("op") in ("combine", "rank") else None
        for k in ("of", "a", "b"):
            if isinstance(s.get(k), int) and 0 <= s[k] < len(shift):
                s[k] = shift[s[k]]
        regs = s.get("regions")
        if isinstance(regs, dict) and isinstance(regs.get("from_step"), int):
            if 0 <= regs["from_step"] < len(shift):
                s["regions"] = {"from_step": shift[regs["from_step"]]}
        if s.get("op") == "filter" and isinstance(s.get("cond"), dict):
            s["cond"] = {
                k: {"from_step": shift[v["from_step"]]}
                if isinstance(v, dict)
                and isinstance(v.get("from_step"), int)
                and 0 <= v["from_step"] < len(shift)
                else v
                for k, v in s["cond"].items()
            }
        shift.append(len(out))
        out.append(s)
        if isinstance(cond, dict) and (cond := {k: v for k, v in cond.items() if v is not None}):
            flt = {"op": "filter", "of": len(out) - 1, "cond": cond, "why": "조건 (계획의 cond)"}
            out.append(flt)
            shift[-1] = len(out) - 1
    return out, shift


STATED_HOW = {
    "ratio": re.compile(r"비율|비중|대비|나눈|나누|÷|몇\s*배|퍼센트|%"),
    "sum": re.compile(r"합계|합친|합치|더한|더하|총합"),
    "diff": re.compile(r"차이|뺀|빼면|빼서|차감|격차"),
}


def stated_how(question: str) -> str | None:
    """질문이 직접 말한 두 값의 연산 (차이 · 비율 · 합).

    말하지 않았거나 둘 이상이면 None. 지표 이름 속의 말('합계출산율'의 합계, '고령인구 비율'의
    비율)은 연산이 아니라 뺀다.
    """
    from app.services.statistics import indicators

    text = re.sub(r"\s+", "", question)
    for start, end, _ in sorted(indicators.find_in_text(question) or [], reverse=True):
        text = text[:start] + " " + text[end:]
    said = [how for how, pat in STATED_HOW.items() if pat.search(text)]
    return said[0] if len(said) == 1 else None


def ground_combine(question: str, steps: list[dict[str, Any]]) -> list[str]:
    """질문이 연산을 직접 말했으면 하나뿐인 combine을 그 연산으로 맞춘다.

    계획기가 how를 비우면 이유 글로 연산을 추정하는데, 그 글이 질문과 다를 수 있다.

    Returns:
        고친 내용 목록.
    """
    combines = [(i, s) for i, s in enumerate(steps) if s.get("op") == "combine"]
    if len(combines) != 1 or not (how := stated_how(question)):
        return []
    index, step = combines[0]
    if "보다" in question and any(s.get("op") == "filter" and s.get("of") == index for s in steps):
        return []
    if step.get("how") == how:
        return []
    old_how, old_scale = step.get("how"), float(step.get("scale") or 1)
    fixed = [f"combine.how {old_how} → {how} (질문이 말한 연산)"]
    step["how"] = how
    if how != "ratio":
        step.pop("scale", None)
    before = _neutral(old_how, old_scale)
    after = _neutral(how, float(step.get("scale") or 1))
    for s in steps:
        cond = s.get("cond") or {}
        if s.get("op") != "filter" or s.get("of") != index or len(cond) != 1:
            continue
        ((key, value),) = cond.items()
        if key in ("gt", "ge", "lt", "le") and value == before and before != after:
            s["cond"] = {key: after}
            fixed.append(f"filter {key} {before} → {after} (연산의 기준점)")
    return fixed


def _neutral(how: str | None, scale: float) -> float | None:
    """두 값이 같을 때 연산의 값: 차이 0, 비율 1 (×100이면 100)."""
    if how in (None, "diff"):
        return 0
    return scale if how == "ratio" else None


CHANGE_SAID = {
    "rate": re.compile(r"(?:증가|감소|증감|변화|변동|성장|상승|하락)\s*[율률]"),
    "diff": re.compile(
        r"(?:증가|감소|증감|변화|변동|상승|하락)\s*(?:폭|량|분)|몇\s*(?:명|건|가구)\s*(?:늘|줄)"
    ),
}


def ground_change(question: str, steps: list[dict[str, Any]], spans: list[str]) -> list[str]:
    """질문이 변화를 율로 물었으면 change를 rate로, 폭이나 양이면 diff로 맞춘다.

    지표 이름에 든 말('자연증가율')은 변화 요청으로 읽지 않는다. 구절이 변화 말까지 품었으면('인구
    증가율') 측정('인구')만 빼고 읽는다.

    Returns:
        고친 내용 목록.
    """
    text = question
    for span in sorted((s for s in spans if s), key=len, reverse=True):
        measure = next(
            (m for t in CHANGE_TAIL.values() if (m := _measure_of(span, t, question))), span
        )
        text = text.replace(measure, " ")
    said = [how for how, pat in CHANGE_SAID.items() if pat.search(text)]
    if len(said) != 1:
        return []
    fixed = []
    for step in steps:
        if step.get("op") == "change" and step.get("how", "diff") != said[0]:
            fixed.append(f"change.how {step.get('how')} → {said[0]} (질문이 말한 변화)")
            step["how"] = said[0]
    return fixed


MORE_THAN = re.compile(r"보다\s*(?:값이\s+)?(?:더\s*)?(?:(많|높|크)|(적|낮|작))")
TENS = "|".join(sorted(agegroup.NATIVE_TENS, key=len, reverse=True))
UNITS = "|".join(sorted(agegroup.NATIVE_UNITS, key=len, reverse=True))
NUMBER_LITERAL = r"(?<![\d,.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
NUMBER_WORD = rf"{NUMBER_LITERAL}|(?:{TENS})\s*(?:{UNITS})?|(?:{UNITS})"
TIMES_BEFORE = re.compile(
    rf"(?:(?:{NUMBER_WORD})\s*(?:배|곱절|곱)|곱절|{NUMBER_LITERAL}\s*(?:%|퍼센트)|절반|(?<![가-힣])반)\s*$"
)


def ground_comparison(question: str, steps: list[dict[str, Any]], spans: list[str]) -> list[str]:
    """'A가 B보다 많은 지역'을 묻는 계획을 A와 B의 차이가 0보다 큰 조건으로 맞춘다.

    계획기는 비율(%)을 만들고 '1 초과'로 거르는 식으로 단위가 맞지 않는 조건을 쓰기도 한다. B는
    질문에서 '보다' 바로 앞의 지표다. '100명 더 많은'처럼 차이의 크기를 말했으면 0과 비교하는
    조건으로 바꾸지 않는다.

    Returns:
        고친 내용 목록. 고치지 않았으면 빈 목록.
    """
    m = MORE_THAN.search(question)
    combines = [i for i, s in enumerate(steps) if s.get("op") == "combine"]
    if not m or len(combines) != 1 or len(spans) != 2:
        return []
    said = question[: m.start()]
    times = TIMES_BEFORE.search(said)
    if (times or MULTIPLE_MARK.search(said)) and (
        times is None or (multiple := _multiple(times[0])) is None
    ):
        return []
    c = combines[0]
    filters = [s for s in steps if s.get("op") == "filter" and s.get("of") == c]
    cond = (filters[0].get("cond") or {}) if len(filters) == 1 else {}
    if not set(cond) <= {"gt", "ge", "lt", "le"} or not cond:
        return []
    before = re.sub(r"\s+", "", said[: times.start()] if times else said)
    names = [re.sub(r"\s+", "", span) for span in spans]
    starts = [before.rfind(name) for name in names]
    if not all(names) or min(starts) < 0:
        return []
    b = max(range(2), key=lambda i: (starts[i] + len(names[i]), len(names[i])))
    step = steps[c]
    operands = {_operand_indicator(steps, step[key]): step[key] for key in ("a", "b")}
    if set(operands) != {0, 1}:
        return []
    step.update(a=operands[1 - b], b=operands[b])
    step.pop("scale", None)
    if times:
        step.update(how="diff", rhs_factor=multiple)
        filters[0]["cond"] = {"gt": 0} if m[1] else {"lt": 0}
        more = "많음" if m[1] else "적음"
        said_ratio = f"'{spans[b]}'의 {times[0].strip()}"
        return [f"'{spans[1 - b]}'이 {said_ratio}보다 {more} → 배수를 곱해 견줌"]
    step["how"] = "diff"
    filters[0]["cond"] = {"gt": 0} if m[1] else {"lt": 0}
    return [f"'{spans[1 - b]}'이 '{spans[b]}'보다 {'많음' if m[1] else '적음'} → 차이로 거름"]


def _operand_indicator(steps: list[dict[str, Any]], index: int) -> int | None:
    """단일 지표를 가공하는 단계를 따라가 비교 피연산자의 지표를 찾는다."""
    while 0 <= index < len(steps):
        step = steps[index]
        if step["op"] == "get":
            return step.get("indicator")
        source = step.get("of")
        if not isinstance(source, int) or not 0 <= source < index:
            break
        index = source
    return None


def _number(word: str) -> float | None:
    """'2.5', '스물다섯', '두' 같은 말을 수로 바꾼다."""
    if re.fullmatch(NUMBER_LITERAL, word):
        return float(word.replace(",", ""))
    m = re.fullmatch(rf"({TENS})?\s*({UNITS})?", word.strip())
    if not m:
        return None
    n = agegroup.NATIVE_TENS.get(m[1] or "", 0) + agegroup.NATIVE_UNITS.get(m[2] or "", 0)
    return float(n) or None


MULTIPLE_MARK = re.compile(r"(?:배|곱절|곱|%|퍼센트|절반)\s*$")


def _multiple(said: str) -> float | None:
    """'2배', '세 곱절', '절반', '120%' 같은 말을 비율의 기준값으로 바꾼다."""
    said = said.strip()
    if m := re.match(rf"({NUMBER_WORD})\s*(?:배|곱절|곱)", said):
        return _number(m[1])
    if m := re.fullmatch(rf"({NUMBER_LITERAL})\s*(?:%|퍼센트)", said):
        return float(m[1].replace(",", "")) / 100
    return {"곱절": 2.0, "절반": 0.5, "반": 0.5}.get(said)


CHANGE_TAIL = {
    "rate": re.compile(r"\s*(?:증가|감소|증감|변화|변동|성장|상승|하락)\s*[율률]$"),
    "diff": re.compile(r"\s*(?:증가|감소|증감|변화|변동)\s*(?:량|폭|분)?$"),
}


def change_bases(question: str, steps: list[dict[str, Any]], spans: list[str]) -> dict[int, str]:
    """change가 변화를 구하는 지표에서 변화 전 측정 이름을 찾는다.

    변화는 change가 계산하므로 get은 변화 말을 뗀 측정('인구 증가율'이면 '인구')을 가져와야 한다. 한
    낱말인 '자연증가율'은 떼지 않는다. 띄어 쓴 말이거나 뗀 나머지가 사전 지표일 때만 뗀다.

    Returns:
        지표 번호를 키로, 측정 이름을 값으로 갖는 dict.
    """
    out: dict[int, str] = {}
    for s in steps:
        tail = CHANGE_TAIL.get(s.get("how", "diff")) if s.get("op") == "change" else None
        src = s.get("of")
        if tail is None or not (isinstance(src, int) and 0 <= src < len(steps)):
            continue
        i = steps[src].get("indicator")
        if steps[src].get("op") != "get" or not (isinstance(i, int) and 0 <= i < len(spans)):
            continue
        if base := _measure_of(spans[i], tail, question):
            out[i] = base
    return out


def _measure_of(span: str, tail: re.Pattern, question: str) -> str | None:
    """지표 구절에서 변화 말을 뗀 측정을 구한다('인구 증가율'이면 '인구').

    Returns:
        측정 이름. 뗄 수 없으면 None.
    """
    from app.agent.plan import dict_name

    if not (m := tail.search(span or "")):
        return None
    base = span[: m.start()].strip()
    if base and base in question and (m[0][0].isspace() or dict_name(base)):
        return base
    return None


def _combine_how(why: str) -> str:
    """계획기가 combine.how 를 비웠을 때 이유 글로 추정 (비율 · 합 · 큰 쪽 · 차이)."""
    if re.search(r"비율|비중|상쇄율|÷|나누|대비|배", why):
        return "ratio"
    if re.search(r"합계|합치|더하|합$|합\s|\+", why):
        return "sum"
    if re.search(r"큰\s*쪽|많은\s*쪽|어느\s*쪽|비교", why):
        return "which_larger"
    return "diff"


def normalize(
    raw: Any, n_indicators: int, answer: Any = None
) -> tuple[list[dict[str, Any]] | None, list[str]]:
    """LLM이 낸 steps를 정리하고 틀린 점을 찾는다.

    Returns:
        정리한 steps와 틀린 점 목록. 틀린 점이 있으면 steps는 None.
    """
    if not isinstance(raw, list):
        return None, ["steps 가 목록이 아님"]
    steps, shift = _split_conds([s for s in raw if isinstance(s, dict)])
    if isinstance(answer, dict) and len(shift) < len(steps):
        if isinstance(answer.get("step"), int) and 0 <= answer["step"] < len(shift):
            answer["step"] = shift[answer["step"]]
        answer["with"] = [shift[w] if isinstance(w, int) and 0 <= w < len(shift) else w
                          for w in answer.get("with") or []]  # fmt: skip
    steps = [_clean(s) for s in steps]
    problems = pe.validate(steps, n_indicators)
    for i, s in enumerate(steps):
        if s["op"] == "get":
            bad = [
                y
                for y in s.get("years") or []
                if not (YEAR_EXPR.match(str(y)) or YEAR_RANGE.match(str(y)))
            ]
            if bad:
                problems.append(
                    f"step {i}: 연도는 숫자 연도 · latest · latest-N · 구간(A~B) 만 ({bad})"
                )
        if s["op"] == "change":
            for k in ("from", "to"):
                if k in s and not YEAR_EXPR.match(str(s[k])):
                    problems.append(f"step {i}: {k} 는 숫자 연도 또는 latest · latest-N 만")
        if s["op"] == "filter" and isinstance(s.get("cond"), dict) and s["cond"]:
            key, val = next(iter(s["cond"].items()))
            if key in ("above", "below") and not isinstance(val, str | dict):
                problems.append(f"step {i}: {key} 의 값은 비교 기준 지역 이름 또는 from_step")
            if key not in ("above", "below") and not isinstance(val, int | float):
                problems.append(f"step {i}: {key} 의 값은 숫자")
    if isinstance(answer, dict):
        k = answer.get("step")
        if not (isinstance(k, int) and 0 <= k < len(steps)):
            problems.append(f"answer.step {k!r} 가 없음")
        for w in answer.get("with") or []:
            if not (isinstance(w, int) and 0 <= w < len(steps)):
                problems.append(f"answer.with {w!r} 가 없음")
    return (None, problems) if problems else (steps, [])
