"""표시 방식 요청: 질문이 숫자를 어떻게 보여 달라고 했는지(소수 자리 · 만/천 명 단위) 읽어
답 첫머리에 그 방식으로 다시 적는다. 값은 계산된 결과(result)에서만 가져온다.

- 소수 N자리: 두 값을 나눠 계산한 값(operands 가 있음)은 원래 두 값으로 다시 계산해 N자리로
  적는다. KOSIS 공표 값은 공표된 자리보다 자세히 만들 수 없어 그렇다고 밝힌다 (지어내지 않음)
- 만 · 천 · 억 단위: 명 · 가구 · 건처럼 세는 값을 그 단위로 바꿔 함께 적는다
읽을 요청이 없거나 바꿀 값이 없으면 답을 건드리지 않는다"""

import re
from decimal import Decimal
from math import isfinite

from app.services import qa
from app.services.language.josa import josa

NUM_WORDS = {
    "한": 1,
    "첫": 1,
    "일": 1,
    "두": 2,
    "둘": 2,
    "이": 2,
    "세": 3,
    "셋": 3,
    "삼": 3,
    "네": 4,
    "넷": 4,
    "사": 4,
}
DECIMALS = re.compile(
    r"소수\s*(?:점)?\s*(?:아래\s*|이하\s*)?(\d|[한첫일두둘이세셋삼네넷사])\s*(?:째|번째)?\s*(?:자리|자릿수)"
)
SCALE = re.compile(r"(?<![\d십백천만억])((?:\d+\s*)?[십백천만억]+)\s*(?:명|가구|건|개|호)?\s*단위")
SCALES = {"천": 1_000, "만": 10_000, "백만": 1_000_000, "억": 100_000_000}
COUNT_UNITS = ("명", "가구", "건", "개", "호")
LEAD = "요청하신 표시로"
DISPLAY_WORDS = re.compile(
    r"(?:그럼|그러면|로|까지|만|다시|반올림|해서|계산해|바꿔|보여|알려|줘요?|주세요|[\s?.!])*$"
)


def requested(question: str) -> dict:
    """질문의 표시 요청: {"decimals": N} · {"scale": "만"}. 없으면 빈 dict"""
    out = {}
    if m := DECIMALS.search(question or ""):
        word = m[1]
        out["decimals"] = int(word) if word.isdigit() else NUM_WORDS[word]
    if (m := SCALE.search(question or "")) and m[1] in SCALES:
        out["scale"] = m[1]
    return out


def _published_places(v: float) -> int:
    return max(0, -Decimal(str(v)).normalize().as_tuple().exponent)


def _exact(r: dict) -> float | None:
    """두 값을 나눠 계산한 값이면 반올림 전 값 (나누기만: 다른 연산은 다시 계산하지 않는다)"""
    ops = r.get("operands") or []
    if len(ops) != 2 or any(not _number(o.get("value")) for o in ops):
        return None
    op = r.get("op")
    division = (
        op == "÷"
        if op
        else r.get("kind") == "ratio" or "scale" in r or "÷" in (r.get("formula") or "")
    )
    if not division or not ops[1]["value"]:
        return None
    scale = r.get("scale") or (100 if r.get("kind") == "ratio" else 1)
    exact = ops[0]["value"] / ops[1]["value"] * scale
    digits = _published_places(r["value"])
    if isfinite(exact) and abs(exact - r["value"]) <= (0.5 * 10**-digits):
        return exact
    return None


def _where(r: dict) -> str:
    when = r.get("as_of") or r.get("period_label") or (f"{r['year']}년" if r.get("year") else "")
    return f"{when} {r.get('region') or ''}".strip()


def _number(value: object) -> bool:
    return type(value) in (int, float) and isfinite(value)


def _decimal_lines(leaves: list[dict], n: int) -> list[str]:
    lines, published = [], []
    for r in leaves:
        v, unit = r.get("value"), r.get("unit") or ""
        if not _number(v):
            continue
        name = r.get("indicator") or ""
        exact = r.get("exact")
        if exact is not None:
            lines.append(f"{_where(r)} {name} {exact:,.{n}f}{unit}")
        elif _published_places(v) >= n:
            lines.append(f"{_where(r)} {name} {round(v, n):,.{n}f}{unit}")
        else:
            published.append((r, v, unit))
    out = []
    if lines:
        out.append(f"{LEAD} (소수 {n}자리): " + ", ".join(x.strip() for x in lines) + ".")
    for r, v, unit in published[:3]:
        places = _published_places(v)
        shown = f"소수 {places}자리" if places else "정수"
        out.append(
            f"{_where(r)} {josa(r.get('indicator') or '값', '은는')} KOSIS 공표 값이 "
            f"{qa._val(v, unit)}({shown})까지라, 소수 {n}자리는 만들 수 없어 "
            "공표 값 그대로 답합니다."
        )
    return out


def _scale_lines(leaves: list[dict], word: str) -> list[str]:
    base = SCALES[word]
    lines = []
    for r in leaves:
        v, unit = r.get("value"), r.get("unit") or ""
        if not _number(v) or unit not in COUNT_UNITS:
            continue
        lines.append(f"{_where(r)} {r.get('indicator') or ''} 약 {v / base:,.1f}{word} {unit}")
    if not lines:
        return []
    return [f"{LEAD} ({word} 단위): " + ", ".join(x.strip() for x in lines) + "."]


def only_request(question: str) -> bool:
    return bool(requested(question)) and bool(
        DISPLAY_WORDS.fullmatch(
            SCALE.sub(
                lambda match: " " if match[1] in SCALES else match[0], DECIMALS.sub(" ", question)
            )
        )
    )


def rows(result: dict) -> list[dict]:
    """현재 응답과 다음 표시 요청에서 재사용할 수치와 표기 정보."""
    if result.get("status") != "ok":
        return []
    fields = ("indicator", "region", "year", "as_of", "period_label", "unit", "kind")
    out = []
    for leaf in qa._leaves(result):
        many = leaf.get("values") or leaf.get("ranking") or leaf.get("series")
        context = {key: leaf[key] for key in fields if key in leaf}
        for row in many or [leaf]:
            if _number(value := row.get("value")):
                shown = dict(context, value=value)
                if row is not leaf and any(
                    row.get(key) for key in ("year", "as_of", "period_label")
                ):
                    for key in ("year", "as_of", "period_label"):
                        shown.pop(key, None)
                shown.update({key: row[key] for key in fields if key in row})
                if (exact := _exact(row)) is not None:
                    shown["exact"] = exact
                out.append(shown)
    return out


def format_answer(leaves: list[dict], question: str, answer: str) -> str | None:
    want = requested(question)
    lines = []
    if "decimals" in want:
        lines += _decimal_lines(leaves, want["decimals"])
    if "scale" in want:
        lines += _scale_lines(leaves, want["scale"])
    return "\n".join([*lines, "", answer]).strip() if lines else None


def apply(res: dict, question: str) -> bool:
    if res.get("status") != "ok" or not requested(question):
        return False
    before = res.get("answer") or ""
    if answer := format_answer(rows(res.get("result") or {}), question, before):
        res["answer"] = answer
        res["display_base"] = before
        return True
    return False
