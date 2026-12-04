"""숫자 구간 축의 '구간 합'.

연령은 lookup._age_codes 가 "35세 이상 → 35-39 + 40-44 + …"처럼 구간 여러 개를 합친다. 체중 ·
결혼생활기간 · 동거기간처럼 단위가 있는 다른 구간 축도 "2.5kg 미만"
(1.5미만 + 1.5-1.9 + 2.0-2.4)처럼 합쳐야 한다. 여기서 칸 이름을 숫자 범위로 읽고, 질문의 범위가 덮는
칸들을 모아 준다.

정의어(catalog_notes.toml [[band_words]]): "고령산모 = 모의 연령 35세 이상", "저체중아 = 출생시 체중
2.5kg 미만"처럼 통계 표준 정의가 있는 말은 숫자 범위로 바꿔 같은 방식으로 잇는다."""

from __future__ import annotations

import math
import re
import tomllib
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from itertools import pairwise
from typing import TYPE_CHECKING

from app.services.statistics import lookup
from app.services.statistics.indicators import NOTES_PATH

if TYPE_CHECKING:
    from app.services.table_binding.dynamic_indicator import Dim

UNITS = {
    "㎏": "kg",
    "kg": "kg",
    "g": "g",
    "㎝": "cm",
    "cm": "cm",
    "년": "년",
    "개월": "개월",
    "주": "주",
}
NUM = r"(\d+(?:\.\d+)?)"
UNIT = r"(㎏|kg|g|㎝|cm|년|개월|주)"


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", re.sub(r"\s+", "", str(text))).lower()


@dataclass(frozen=True)
class Band:
    lo: float | None  # 포함
    hi: (
        float | None
    )  # 포함 (칸 "2.0 - 2.4㎏" 은 2.4, 질문 "2.5kg 미만" 은 2.5 미만을 뜻하므로 open_hi)
    unit: str
    open_hi: bool = False  # hi 를 포함하지 않음 (미만)
    open_lo: bool = False  # lo 를 포함하지 않음 (초과)


# 칸 이름 → 구간. "1.5㎏미만" · "1.5 - 1.9㎏" · "4.5㎏이상" · "20년이상" · "10~14년" · "0∼4년" ·
# "~23주"(23주까지) · "42주~"(42주부터)
LABEL_PATTERNS = [
    (
        re.compile(rf"^{NUM}{UNIT}?[-~∼]{NUM}{UNIT}$"),
        lambda m: Band(float(m[1]), float(m[3]), UNITS[m[4]]),
    ),
    (
        re.compile(rf"^{NUM}{UNIT}미만$"),
        lambda m: Band(None, float(m[1]), UNITS[m[2]], open_hi=True),
    ),
    (re.compile(rf"^{NUM}{UNIT}이하$"), lambda m: Band(None, float(m[1]), UNITS[m[2]])),
    (re.compile(rf"^{NUM}{UNIT}이상$"), lambda m: Band(float(m[1]), None, UNITS[m[2]])),
    (
        re.compile(rf"^{NUM}{UNIT}초과$"),
        lambda m: Band(float(m[1]), None, UNITS[m[2]], open_lo=True),
    ),
    (re.compile(rf"^[~∼]{NUM}{UNIT}$"), lambda m: Band(None, float(m[1]), UNITS[m[2]])),
    (re.compile(rf"^{NUM}{UNIT}[~∼]$"), lambda m: Band(float(m[1]), None, UNITS[m[2]])),
    (re.compile(rf"^{NUM}{UNIT}$"), lambda m: Band(float(m[1]), float(m[1]), UNITS[m[2]])),
]
# 질문의 범위. "2.5kg 미만" · "3kg 이상" · "2.5~3.9kg" · "20년 이상" · "4kg 초과"
ASK_PATTERNS = [
    (
        re.compile(rf"{NUM}\s*{UNIT}?\s*[-~∼]\s*{NUM}\s*{UNIT}"),
        lambda m: Band(float(m[1]), float(m[3]), UNITS[m[4]]),
    ),
    (
        re.compile(rf"{NUM}\s*{UNIT}\s*미만"),
        lambda m: Band(None, float(m[1]), UNITS[m[2]], open_hi=True),
    ),
    (re.compile(rf"{NUM}\s*{UNIT}\s*이하"), lambda m: Band(None, float(m[1]), UNITS[m[2]])),
    (
        re.compile(rf"{NUM}\s*{UNIT}\s*초과"),
        lambda m: Band(float(m[1]), None, UNITS[m[2]], open_lo=True),
    ),
    (
        re.compile(rf"{NUM}\s*{UNIT}\s*(?:이상|넘는|넘게)"),
        lambda m: Band(float(m[1]), None, UNITS[m[2]]),
    ),
    # 임신 주수의 'N주 전(에)' = N주 미만. 년 · 개월의 'N년 전'은 그만큼 앞선 때라 주에만 쓴다
    (
        re.compile(rf"{NUM}\s*(주)\s*이?전(?=에|의|[^가-힣]|$)"),
        lambda m: Band(None, float(m[1]), UNITS[m[2]], open_hi=True),
    ),
]


def parse_label(name: str) -> Band | None:
    text = _norm(name)
    for pattern, make in LABEL_PATTERNS:
        if m := pattern.match(text):
            return make(m)
    return None


def parse_ask(text: str) -> list[tuple[Band, str]]:
    """질문 글에서 단위 있는 범위를 모두 찾는다 → [(구간, 질문의 표현)]"""
    out = []
    norm = unicodedata.normalize("NFKC", text)
    for pattern, make in ASK_PATTERNS:
        for m in pattern.finditer(norm):
            if not any(m[0] in shown or shown in m[0] for _, shown in out):
                out.append((make(m), m[0].strip()))
    return out


def _within(band: Band, ask: Band) -> bool:
    if band.lo is None and ask.lo is not None:
        return False
    if band.hi is None and ask.hi is not None:
        return False
    if ask.lo is not None and band.lo is not None:
        if band.lo < ask.lo or (ask.open_lo and band.lo == ask.lo and not band.open_lo):
            return False
    if ask.hi is not None and band.hi is not None:
        if band.hi > ask.hi or (ask.open_hi and band.hi >= ask.hi and not band.open_hi):
            return False
    return True


def _straddles(band: Band, ask: Band) -> bool:
    """칸이 질문 범위의 경계를 걸침 (예: 2.5kg 미만을 물었는데 2.0-2.9㎏ 칸)"""
    lo = band.lo if band.lo is not None else float("-inf")
    hi = band.hi if band.hi is not None else float("inf")
    if ask.hi is not None and lo < ask.hi < hi:
        return True
    return ask.lo is not None and lo < ask.lo < hi


def _contains(outer: Band, inner: Band) -> bool:
    """outer 가 inner 를 통째로 품는가. 열린 끝('1년 미만'의 1년)은 품지 않는다: '1년 미만'은
    '1년' 칸을 품지 않는다"""
    lo_ok = outer.lo is None or (
        inner.lo is not None
        and (inner.lo > outer.lo or (inner.lo == outer.lo and (not outer.open_lo or inner.open_lo)))
    )
    hi_ok = outer.hi is None or (
        inner.hi is not None
        and (inner.hi < outer.hi or (inner.hi == outer.hi and (not outer.open_hi or inner.open_hi)))
    )
    return lo_ok and hi_ok and outer != inner


def _covers_complement(ask: Band, cells: list[tuple[Band, str]]) -> bool:
    # 표가 표시한 단위에서 연속인지 본다. '2.5~2.9kg' 다음 '3.0~3.4kg'는 이어진다.
    labels = [label for _, label in cells]
    labels.extend(f"{v:g}" for v in (ask.lo, ask.hi) if v is not None)
    places = max((len(f) for label in labels for f in re.findall(r"\.(\d+)", label)), default=0)
    step = Decimal(1).scaleb(-places)

    def bounds(b: Band) -> tuple[Decimal, Decimal | None]:
        lo = Decimal(str(b.lo or 0)) + (step if b.open_lo else 0)
        hi = None if b.hi is None else Decimal(str(b.hi)) - (step if b.open_hi else 0)
        return lo, hi

    runs = [bounds(b) for b, _ in cells]
    lo, hi = bounds(ask)
    return (
        runs[0][0] == lo
        and runs[-1][1] == hi
        and all(
            prev_hi is not None and prev_hi + step == next_lo
            for (_, prev_hi), (next_lo, _) in pairwise(runs)
        )
    )


def union_codes(
    dim: Dim, ask: Band, *, age: bool = False, complement: bool = False
) -> list[str] | None:
    """질문 범위가 덮는 칸 코드들. 칸이 경계를 걸치거나 덮는 칸이 없으면 None.
    겹치는 칸(동거기간 '20년이상'과 '20~24년')이 있으면 넓은 칸 하나를 우선한다"""
    bands: dict[str, Band] = {}
    for code, name in dim.codes.items():
        if code == dim.total():
            continue
        if age:
            parsed = lookup.parse_age(name)
            b = (
                Band(float(parsed[0]), None if parsed[1] is None else float(parsed[1]), "세")
                if parsed
                else None
            )
        else:
            b = parse_label(name)
        if b is not None and b.unit == ask.unit:
            bands[code] = b
    if not bands:
        return None
    # 다른 칸을 통째로 품는 넓은 칸("20년이상"이 "20∼24년"을 품음)은 경계 걸침 검사에서 뺀다
    aggregate = {
        c for c, b in bands.items() if any(_contains(b, o) for o in bands.values() if o != b)
    }
    if any(_straddles(b, ask) for c, b in bands.items() if c not in aggregate):
        return None
    inside = {c: b for c, b in bands.items() if _within(b, ask)}
    if not inside:
        return None
    exact = [
        c
        for c, b in inside.items()
        if b == ask or (not complement and b.lo == ask.lo and b.hi == ask.hi)
    ]
    if exact:
        return exact[:1]

    # 겹치는 칸 제거: 다른 선택 칸을 통째로 품는 넓은 칸이 있으면 좁은 칸들을 뺀다
    codes = [c for c, b in inside.items() if not any(_contains(o, b) for o in inside.values())]
    codes.sort(key=lambda c: inside[c].lo if inside[c].lo is not None else -1)
    if complement and not _covers_complement(ask, [(inside[c], dim.codes[c]) for c in codes]):
        return None
    if ask.hi is None and all(inside[c].hi is not None for c in codes):
        # 위가 열린 구간('35세 이상')은 맨 위 칸도 열려 있어야 다 덮는다: '45-49세'에서 끝나는
        # 칸들을 더하면 50세 이상을 뺀 값이 된다
        return None
    return codes


# ---------------------------------------------------------------- 가장 가까운 구간 (대안 답변)
# 'N년 M개월' · 'N년 반'은 한 수(N + M/12 년)로 합쳐 읽는다
COMPOUND = re.compile(r"(\d+)\s*년\s*(?:(\d+)\s*개월|반)")
# '1년 6개월 안에' · '3년 이내': 그 길이 미만
WITHIN = re.compile(rf"{NUM}\s*{UNIT}\s*(?:안에|안(?!팎)|이내|내에|내로)")
# '7년 6개월 만에': 한 점. 칸 단위보다 잘게 말한 길이만 조건으로 읽는다 ('9년 만에 증가'의
# '9년'은 때를 말한다)
POINT = re.compile(rf"{NUM}\s*{UNIT}\s*만에?")
SCALE = {("개월", "년"): 1 / 12, ("년", "개월"): 12.0, ("g", "kg"): 1 / 1000, ("kg", "g"): 1000.0}


def measure_asks(text: str) -> list[tuple[Band, str]]:
    """질문 글의 단위 있는 조건 → [(구간, 질문의 표현)]. 범위('3.2kg 이상' · '30~35주')에 더해
    '1년 6개월 안에'(그 길이 미만)와 '7년 6개월 만에'(한 점)도 읽는다"""
    norm = unicodedata.normalize("NFKC", text)
    said: dict[str, str] = {}

    def merge(m: re.Match) -> str:
        value = f"{int(m[1]) + (int(m[2]) if m[2] else 6) / 12:g}년"
        said[value] = m[0].strip()
        return value

    merged = COMPOUND.sub(merge, norm)

    def shown(text: str) -> str:
        for value, words in said.items():
            text = text.replace(value, words)
        return text.strip()

    ranges = parse_ask(merged)
    found = [s for _, s in ranges]
    out = [(b, shown(s)) for b, s in ranges]
    for m in WITHIN.finditer(merged):
        if not any(m[0] in f or f in m[0] for f in found):
            found.append(m[0])
            value = float(m[1])
            out.append((Band(None, value, UNITS[m[2]], open_hi=True), f"{shown(m[1] + m[2])} 이내"))
    for m in POINT.finditer(merged):
        value = float(m[1])
        if value.is_integer() or any(m[0] in f or f in m[0] for f in found):
            continue
        found.append(m[0])
        out.append((Band(value, value, UNITS[m[2]]), shown(m[1] + m[2])))
    return out


def in_unit(ask: Band, unit: str) -> Band | None:
    """같은 길이를 다른 단위로 ('18개월' → 1.5년). 바꿀 수 없는 단위면 None"""
    if ask.unit == unit:
        return ask
    if (k := SCALE.get((ask.unit, unit))) is None:
        return None

    def scaled(v: float | None) -> float | None:
        return None if v is None else round(v * k, 6)

    return Band(scaled(ask.lo), scaled(ask.hi), unit, ask.open_hi, ask.open_lo)


def axis_cells(dim: Dim, unit: str) -> dict[str, Band]:
    """그 단위의 구간 칸. 합계 칸과 다른 칸을 통째로 품는 넓은 칸('20년이상')은 뺀다"""
    bands = {
        c: b
        for c, n in dim.codes.items()
        if c != dim.total() and (b := parse_label(n)) is not None and b.unit == unit
    }
    return {c: b for c, b in bands.items() if not any(_contains(b, o) for o in bands.values())}


def axis_ask(dim: Dim, ask: Band) -> Band | None:
    """이 분류가 질문 조건의 구간 축이면(그 단위의 칸이 둘 이상) 그 칸 단위로 바꾼 조건"""
    units = {b.unit for n in dim.codes.values() if (b := parse_label(n)) is not None}
    for unit in units:
        if (moved := in_unit(ask, unit)) is not None and len(axis_cells(dim, unit)) >= 2:
            return moved
    return None


def _step(dim: Dim, cells: dict[str, Band]) -> float:
    labels = [dim.codes[c] for c in cells]
    places = max((len(f) for label in labels for f in re.findall(r"\.(\d+)", label)), default=0)
    return 10.0**-places


def _ends(b: Band, step: float) -> tuple[float, float]:
    """칸 이름의 구간 → 반열린 구간 [a, z). '3.0 - 3.4㎏'은 [3.0, 3.5), '7년'은 [7, 8)"""
    a = -math.inf if b.lo is None else b.lo + (step if b.open_lo else 0)
    z = math.inf if b.hi is None else b.hi + (0 if b.open_hi else step)
    return round(a, 6), round(z, 6)


def _ask_ends(ask: Band, step: float, first: float, last: float) -> tuple[float, float, bool]:
    """질문 조건 → (a, z, 한 점인가). 끝이 열린 조건('3kg 이상')은 표의 맨 끝까지. 칸 단위보다
    잘게 말한 한 점('7년 6개월')은 길이 없는 점"""
    whole = ask.lo is not None and math.isclose(ask.lo / step, round(ask.lo / step))
    if ask.lo is not None and ask.lo == ask.hi and not whole:
        return ask.lo, ask.lo, True
    a = first if ask.lo is None else ask.lo + (step if ask.open_lo else 0)
    z = last if ask.hi is None else ask.hi + (0 if ask.open_hi else step)
    return round(a, 6), round(z, 6), False


def _gap(x: float, y: float) -> float:
    if x == y:
        return 0.0
    return math.inf if math.isinf(x) or math.isinf(y) else abs(x - y)


def _spans(dim: Dim, ask: Band):
    cells = axis_cells(dim, ask.unit)
    step = _step(dim, cells)
    spans = sorted(((c, *_ends(b, step)) for c, b in cells.items()), key=lambda s: s[1])
    return spans, step


def nearest_cover(dim: Dim, ask: Band, single: bool = False) -> tuple[list[str], str] | None:
    """질문 구간을 칸으로 정확히 덮을 수 없을 때 가장 가까운 이어진 칸 묶음 → (칸 코드, 이름).
    아래 · 위 경계 차이의 합이 가장 작은 묶음. 같으면 한쪽 끝만 말한 구간('1년 6개월 이내')은
    질문 구간을 다 품는 묶음, 양 끝을 말한 구간('30~35주')은 질문 구간 안쪽의 묶음(바깥 칸을 더하지
    않는다), 그다음 칸이 적은 묶음. single: 칸 하나만 (더할 수 없는 비율 · 평균 칸)"""
    if (moved := axis_ask(dim, ask)) is None:
        return None
    spans, step = _spans(dim, moved)
    if not spans:
        return None
    lo, hi, point = _ask_ends(moved, step, spans[0][1], spans[-1][2])
    closed = moved.lo is not None and moved.hi is not None and not point
    best: tuple | None = None
    for i in range(len(spans)):
        for j in range(i, len(spans)):
            if j > i and (single or spans[j][1] != spans[j - 1][2]):
                break
            a, z = spans[i][1], spans[j][2]
            if (point and not a <= lo < z) or (not point and min(z, hi) <= max(a, lo)):
                continue
            covers = a <= lo and z >= hi
            inside = a >= lo and z <= hi
            prefer = not inside if closed else not covers
            key = (_gap(a, lo) + _gap(z, hi), prefer, j - i)
            if best is None or key < best[0]:
                best = (key, i, j)
    if best is None or math.isinf(best[0][0]):
        return None
    codes = [spans[k][0] for k in range(best[1], best[2] + 1)]
    return codes, cover_label(dim, codes, moved.unit)


def cover_label(dim: Dim, codes: list[str], unit: str) -> str:
    """칸 묶음의 이름: 칸 하나면 그 칸 이름, 여럿이면 '3.0kg 이상' · '2년 미만' · '28~35주'"""
    cells = axis_cells(dim, unit)
    step = _step(dim, cells)
    places = max(0, -round(math.log10(step)))
    ordered = sorted((c for c in codes if c in cells), key=lambda c: _ends(cells[c], step)[0])
    if len(ordered) != len(codes) or not ordered:
        return " · ".join(dim.codes[c].strip() for c in codes)
    if len(ordered) == 1:
        return dim.codes[ordered[0]].strip()
    a, z = _ends(cells[ordered[0]], step)[0], _ends(cells[ordered[-1]], step)[1]
    if math.isinf(z):
        return f"{a:.{places}f}{unit} 이상"
    if math.isinf(a):
        return f"{z:.{places}f}{unit} 미만"
    return f"{a:.{places}f}~{z - step:.{places}f}{unit}"


@dataclass(frozen=True)
class Fit:
    exact: bool  # 고른 칸 묶음이 물은 구간과 같다
    overlaps: bool  # 물은 구간과 겹친다 (한 점이면 그 점을 담는다)
    gap: float  # 아래 · 위 경계 차이의 합 (nearest_cover 와 같은 잣대)


def cover_fit(dim: Dim, ask: Band, codes: list[str]) -> Fit | None:
    """고른 칸들이 질문 구간과 얼마나 맞는가. 이 분류가 그 구간 축이 아니면 None.
    칸 이름은 표의 자릿수만큼의 구간이다: '1년' 칸은 [1, 2)라 '1년 6개월 미만'과 같지 않다"""
    if (moved := axis_ask(dim, ask)) is None:
        return None
    spans, step = _spans(dim, moved)
    bands = [parse_label(dim.codes[c]) for c in codes if c in dim.codes]
    if not spans or not bands or any(b is None or b.unit != moved.unit for b in bands):
        return Fit(False, False, math.inf)
    ends = sorted(_ends(b, step) for b in bands if b is not None)
    if any(z != a for (_, z), (a, _) in pairwise(ends)):
        return Fit(False, False, math.inf)  # 이어지지 않는 칸들
    a, z = ends[0][0], ends[-1][1]
    lo, hi, point = _ask_ends(moved, step, spans[0][1], spans[-1][2])
    hit = (a <= lo < z) if point else min(z, hi) > max(a, lo)
    return Fit(not point and (a, z) == (lo, hi), hit, _gap(a, lo) + _gap(z, hi))


def cover_gap(dim: Dim, ask: Band, codes: list[str]) -> float:
    fit = cover_fit(dim, ask, codes)
    return math.inf if fit is None else fit.gap


# ---------------------------------------------------------------- 정의어 (toml [[band_words]])
@dataclass(frozen=True)
class Word:
    word: str
    dim: str  # 분류 이름에 들어 있어야 하는 말 ("모의 연령" · "체중")
    range: str  # "35세 이상" · "2.5kg 미만"
    note: str = ""


@lru_cache
def words() -> tuple[Word, ...]:
    with open(NOTES_PATH, "rb") as f:
        raw = tomllib.load(f).get("band_words") or []
    return tuple(Word(w["word"], w["dim"], w["range"], w.get("note", "")) for w in raw)


@dataclass(frozen=True)
class Union:
    dim_no: int
    codes: tuple[str, ...]
    label: str  # 답에 쓰는 말 ("저체중아(2.5kg 미만)")
    defined: bool = False  # 정의어에서 온 구간 ('고령산모'): 질문이 그 조건을 이름으로 말했다


def asked_words(texts: list[str]) -> list[Word]:
    """질문 글에 나온 정의어 ('고령산모' · '저체중아')"""
    norm = _norm(" ".join(t for t in texts if t))
    return [w for w in words() if _norm(w.word) in norm]


def excludes_word(text: str, word: str) -> bool:
    """정의어 바로 뒤에 붙은 제외 표현 ('저체중아를 제외한', '저체중아가 아닌')."""
    tail = r"(?:\([^()]*\))?(?:은|는|이|가|을|를)?(?:제외|빼고|뺀|아닌)"
    return bool(re.search(re.escape(_norm(word)) + tail, _norm(text)))


def _excluded_band(ask: Band) -> tuple[Band, str] | None:
    if ask.lo is None and ask.hi is not None:
        label = f"{ask.hi:g}{ask.unit} {'이상' if ask.open_hi else '초과'}"
        return Band(ask.hi, None, ask.unit, open_lo=not ask.open_hi), label
    if ask.hi is None and ask.lo is not None:
        label = f"{ask.lo:g}{ask.unit} {'이하' if ask.open_lo else '미만'}"
        return Band(None, ask.lo, ask.unit, open_hi=not ask.open_lo), label
    return None


def _intersection(a: Band, b: Band) -> Band | None:
    lower = [v for v in (a.lo, b.lo) if v is not None]
    upper = [v for v in (a.hi, b.hi) if v is not None]
    lo, hi = max(lower, default=None), min(upper, default=None)
    open_lo = any(v.lo == lo and v.open_lo for v in (a, b))
    open_hi = any(v.hi == hi and v.open_hi for v in (a, b))
    if lo is not None and hi is not None and (lo > hi or (lo == hi and (open_lo or open_hi))):
        return None
    return Band(lo, hi, a.unit, open_hi=open_hi, open_lo=open_lo)


def unplaced_asks(text: str, dims: list[Dim], region_dim: int | None) -> list[str]:
    """질문의 열린 구간('3kg 이상' · '5년 미만') 가운데 표에 그 단위의 축이 아예 없는 것.
    그런 표는 그 조건을 칸으로 만들 수 없어, 계산하면 조건을 버린 값(전체 출생아 수)이 된다.
    사람 나이('세')는 연령 축이 따로 맡고, 양쪽이 닫힌 범위('2016~2025년')는 연도일 수 있어 보지
    않는다"""
    units = {
        b.unit
        for d in dims
        if d.no != region_dim
        for name in d.codes.values()
        if (b := parse_label(name)) is not None
    }
    return [
        shown
        for ask, shown in parse_ask(text)
        if ask.unit != "세" and (ask.lo is None or ask.hi is None) and ask.unit not in units
    ]


def defined_axes(texts: list[str]) -> list[str]:
    """글에 나온 정의어가 가리키는 축 이름 ('고령산모' → '모의 연령', '황혼이혼' → '결혼생활기간' ·
    '동거기간'): 그 조건으로 나뉜 표를 찾는 말"""
    return list(dict.fromkeys(a for w in asked_words(texts) for a in w.dim.split("|")))


def _axis_of(d: Dim, dim_word: str, title: str) -> bool:
    """정의어가 가리킨 축인가. dim 은 '|'로 이름 여럿 ('결혼생활기간|동거기간': 같은 축을 표마다
    다르게 부른다). 항목(0번) 칸이 그 축의 구간이면 축 이름이 '항목'이라 표 이름으로 본다
    ('모의 연령별(5세간격) 출생' 표의 항목 '35-39세(명)')"""
    names = [d.name, title] if d.no == 0 and title else [d.name]
    return any(_norm(w) in _norm(n) for w in dim_word.split("|") for n in names)


def find(texts: list[str], dims: list[Dim], region_dim: int | None, title: str = "") -> list[Union]:
    """질문 글(또는 조건 말)에서 단위 있는 범위 · 정의어를 찾아 각 축의 구간 합으로 잇는다"""
    out: list[Union] = []
    seen: set[int] = set()
    joined = " ".join(t for t in texts if t)
    defined = asked_words(texts)
    excluded_words = {w for w in defined if excludes_word(joined, w.word)}
    excluded_asks: list[tuple[Band, str, str | None]] = []
    included_asks: list[tuple[Band, str, str | None]] = []
    for w in defined:
        ranges = parse_ask(w.range)
        if "세" in w.range and (parsed := lookup.parse_age(w.range)):
            lo, hi = parsed
            ranges.append((Band(float(lo), None if hi is None else float(hi), "세"), w.range))
        for b, shown in ranges:
            if w in excluded_words:
                if excluded := _excluded_band(b):
                    complement, label = excluded
                    excluded_asks.append((complement, f"{w.word} 제외({label})", w.dim))
            else:
                included_asks.append((b, f"{w.word}({shown})", w.dim))
    # 제외 표현의 괄호 속 정의는 포함 조건이 아니다.
    explicit: list[tuple[Band, str, str | None]] = [
        (b, shown, None)
        for b, shown in parse_ask(joined)
        if not any(_norm(shown) == _norm(w.range) for w in excluded_words)
    ]
    for ask, shown, dim_word in [*excluded_asks, *explicit, *included_asks]:
        for d in dims:
            if d.no == region_dim or (d.no in seen and not dim_word):
                continue
            if dim_word and not _axis_of(d, dim_word, title):
                continue
            age = ask.unit == "세"
            if age and not (dim_word and d.is_age()):
                continue  # 사람 연령은 lookup._age_codes 가 맡는다. 정의어가 가리킨 연령 축만
            excluded = (ask, shown, dim_word) in excluded_asks
            narrowed, label = ask, shown
            if excluded:
                for bound, literal, _ in explicit:
                    if bound.unit == ask.unit:
                        narrowed = _intersection(narrowed, bound)
                        if narrowed is None:
                            break
                        label = f"{label} · {literal}"
            codes = union_codes(d, narrowed, age=age, complement=excluded) if narrowed else None
            if codes and d.no in seen:
                # 글자로 말한 구간과 같은 칸이면 정의어 이름을 붙인다 ('37주 전에 태어난 조산아'):
                # 정의어 조건이 칸에 이어졌는지 이름으로 확인한다. 칸이 다르면 글자 구간을 둔다
                i = next(i for i, u in enumerate(out) if u.dim_no == d.no)
                if not out[i].defined and set(out[i].codes) == set(codes):
                    out[i] = Union(d.no, out[i].codes, label, defined=True)
                break
            if codes:
                out.append(Union(d.no, tuple(codes), label, defined=dim_word is not None))
                seen.add(d.no)
                break
    return out
