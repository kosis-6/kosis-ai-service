"""표시 방식 요청: 질문이 숫자를 어떻게 보여 달라고 했는지(소수 자리 · 만/천 명 단위) 읽어
답 첫머리에 그 방식으로 다시 적는다. 값은 계산된 결과(result)에서만 가져온다.

- 소수 N자리: 두 값을 나눠 계산한 값(operands 가 있음)은 원래 두 값으로 다시 계산해 N자리로
  적는다. KOSIS 공표 값은 공표된 자리보다 자세히 만들 수 없어 그렇다고 밝힌다 (지어내지 않음)
- 만 · 천 · 억 단위: 명 · 가구 · 건처럼 세는 값을 그 단위로 바꿔 함께 적는다
읽을 요청이 없거나 바꿀 값이 없으면 답을 건드리지 않는다"""

import re

from app.services import qa
from app.services.josa import josa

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
SCALE = re.compile(r"(만|천|억|백만)\s*(?:명|가구|건|개)?\s*단위")
SCALES = {"천": 1_000, "만": 10_000, "백만": 1_000_000, "억": 100_000_000}
COUNT_UNITS = ("명", "가구", "건", "개", "호")
LEAD = "요청하신 표시로"


def requested(question: str) -> dict:
    """질문의 표시 요청: {"decimals": N} · {"scale": "만"}. 없으면 빈 dict"""
    out = {}
    if m := DECIMALS.search(question or ""):
        word = m[1]
        out["decimals"] = int(word) if word.isdigit() else NUM_WORDS[word]
    if m := SCALE.search(question or ""):
        out["scale"] = m[1]
    return out


def _published_places(v: float) -> int:
    text = f"{v}"
    return len(text.split(".")[1].rstrip("0")) if "." in text else 0


def _exact(r: dict) -> float | None:
    """두 값을 나눠 계산한 값이면 반올림 전 값 (나누기만: 다른 연산은 다시 계산하지 않는다)"""
    ops = r.get("operands") or []
    if len(ops) != 2 or any(not isinstance(o.get("value"), (int, float)) for o in ops):
        return None
    if (r.get("op") or "÷") != "÷" or not ops[1]["value"]:
        return None
    scale = r.get("scale") or (100 if r.get("kind") == "ratio" else 1)
    return ops[0]["value"] / ops[1]["value"] * scale


def _where(r: dict) -> str:
    when = f"{r['year']}년 " if r.get("year") else ""
    return f"{when}{r.get('region') or ''}".strip()


def _decimal_lines(leaves: list[dict], n: int) -> list[str]:
    lines, published = [], []
    for r in leaves:
        v, unit = r.get("value"), r.get("unit") or ""
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            continue
        name = r.get("indicator") or ""
        exact = _exact(r)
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
        shown = f"{places}자리" if places else "정수"
        out.append(
            f"{_where(r)} {josa(r.get('indicator') or '값', '은는')} KOSIS 공표 값이 "
            f"{qa._val(v, unit)}(소수 {shown})까지라, 소수 {n}자리는 만들 수 없어 "
            "공표 값 그대로 답합니다."
        )
    return out


def _scale_lines(leaves: list[dict], word: str) -> list[str]:
    base = SCALES[word]
    lines = []
    for r in leaves:
        v, unit = r.get("value"), r.get("unit") or ""
        if not isinstance(v, (int, float)) or isinstance(v, bool) or unit not in COUNT_UNITS:
            continue
        lines.append(f"{_where(r)} {r.get('indicator') or ''} 약 {v / base:,.1f}{word} {unit}")
    if not lines:
        return []
    return [f"{LEAD} ({word} 단위): " + ", ".join(x.strip() for x in lines) + "."]


def apply(res: dict, question: str) -> bool:
    """답에 표시 요청을 반영한다. 바꿨으면 True"""
    want = requested(question)
    result = res.get("result") or {}
    if not want or res.get("status") != "ok" or result.get("status") != "ok":
        return False
    leaves = []
    for r in qa._leaves(result):
        # 여러 지역 비교 · 순위는 지역별 값이 values 에 있다: 지역마다 하나씩 본다
        many = r.get("values") or []
        if many and all(isinstance(v, dict) for v in many):
            leaves += [{**r, **v, "operands": v.get("operands")} for v in many]
        else:
            leaves.append(r)
    lines = []
    if "decimals" in want:
        lines += _decimal_lines(leaves, want["decimals"])
    if "scale" in want:
        lines += _scale_lines(leaves, want["scale"])
    if not lines:
        return False
    res["answer"] = "\n".join([*lines, "", res.get("answer") or ""]).strip()
    res["display"] = want
    return True
