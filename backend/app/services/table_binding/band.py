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
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from importlib import import_module
from itertools import pairwise
from typing import TYPE_CHECKING

from app.services.statistics import lookup
from app.services.table_binding.rules import band_constraints, band_patterns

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
        re.compile(
            rf"^{band_patterns.NUM}{band_patterns.UNIT}?[-~∼]{band_patterns.NUM}{band_patterns.UNIT}$"
        ),
        lambda m: Band(float(m[1]), float(m[3]), UNITS[m[4]]),
    ),
    (
        re.compile(rf"^{band_patterns.NUM}{band_patterns.UNIT}미만$"),
        lambda m: Band(None, float(m[1]), UNITS[m[2]], open_hi=True),
    ),
    (
        re.compile(rf"^{band_patterns.NUM}{band_patterns.UNIT}이하$"),
        lambda m: Band(None, float(m[1]), UNITS[m[2]]),
    ),
    (
        re.compile(rf"^{band_patterns.NUM}{band_patterns.UNIT}이상$"),
        lambda m: Band(float(m[1]), None, UNITS[m[2]]),
    ),
    (
        re.compile(rf"^{band_patterns.NUM}{band_patterns.UNIT}초과$"),
        lambda m: Band(float(m[1]), None, UNITS[m[2]], open_lo=True),
    ),
    (
        re.compile(rf"^[~∼]{band_patterns.NUM}{band_patterns.UNIT}$"),
        lambda m: Band(None, float(m[1]), UNITS[m[2]]),
    ),
    (
        re.compile(rf"^{band_patterns.NUM}{band_patterns.UNIT}[~∼]$"),
        lambda m: Band(float(m[1]), None, UNITS[m[2]]),
    ),
    (
        re.compile(rf"^{band_patterns.NUM}{band_patterns.UNIT}$"),
        lambda m: Band(float(m[1]), float(m[1]), UNITS[m[2]]),
    ),
]


# 질문의 범위. "2.5kg 미만" · "3kg 이상" · "2.5~3.9kg" · "20년 이상" · "4kg 초과"
ASK_PATTERNS = [
    (
        re.compile(
            rf"{band_patterns.NUM}\s*{band_patterns.UNIT}?\s*[-~∼]\s*{band_patterns.NUM}\s*{band_patterns.UNIT}"
        ),
        lambda m: Band(float(m[1]), float(m[3]), UNITS[m[4]]),
    ),
    (
        re.compile(rf"{band_patterns.NUM}\s*{band_patterns.UNIT}\s*미만"),
        lambda m: Band(None, float(m[1]), UNITS[m[2]], open_hi=True),
    ),
    (
        re.compile(rf"{band_patterns.NUM}\s*{band_patterns.UNIT}\s*이하"),
        lambda m: Band(None, float(m[1]), UNITS[m[2]]),
    ),
    (
        re.compile(rf"{band_patterns.NUM}\s*{band_patterns.UNIT}\s*초과"),
        lambda m: Band(float(m[1]), None, UNITS[m[2]], open_lo=True),
    ),
    (
        re.compile(rf"{band_patterns.NUM}\s*{band_patterns.UNIT}\s*(?:이상|넘는|넘게)"),
        lambda m: Band(float(m[1]), None, UNITS[m[2]]),
    ),
    # 임신 주수의 'N주 전(에)' = N주 미만. 년 · 개월의 'N년 전'은 그만큼 앞선 때라 주에만 쓴다
    (
        re.compile(rf"{band_patterns.NUM}\s*(주)\s*이?전(?=에|의|[^가-힣]|$)"),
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
    cells = band_constraints.axis_cells(dim, ask.unit)
    step = _step(dim, cells)
    spans = sorted(((c, *_ends(b, step)) for c, b in cells.items()), key=lambda s: s[1])
    return spans, step


def nearest_cover(dim: Dim, ask: Band, single: bool = False) -> tuple[list[str], str] | None:
    """질문 구간을 칸으로 정확히 덮을 수 없을 때 가장 가까운 이어진 칸 묶음 → (칸 코드, 이름).
    아래 · 위 경계 차이의 합이 가장 작은 묶음. 같으면 한쪽 끝만 말한 구간('1년 6개월 이내')은
    질문 구간을 다 품는 묶음, 양 끝을 말한 구간('30~35주')은 질문 구간 안쪽의 묶음(바깥 칸을 더하지
    않는다), 그다음 칸이 적은 묶음. single: 칸 하나만 (더할 수 없는 비율 · 평균 칸)"""
    if (moved := band_constraints.axis_ask(dim, ask)) is None:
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
    cells = band_constraints.axis_cells(dim, unit)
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
    if (moved := band_constraints.axis_ask(dim, ask)) is None:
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


_MOVED = {
    "Union": "app.services.table_binding.rules.band_constraints",
    "Word": "app.services.table_binding.rules.band_constraints",
    "asked_words": "app.services.table_binding.rules.band_constraints",
    "axis_ask": "app.services.table_binding.rules.band_constraints",
    "defined_axes": "app.services.table_binding.rules.band_constraints",
    "excludes_word": "app.services.table_binding.rules.band_constraints",
    "find": "app.services.table_binding.rules.band_constraints",
    "measure_asks": "app.services.table_binding.rules.band_constraints",
    "unplaced_asks": "app.services.table_binding.rules.band_constraints",
    "words": "app.services.table_binding.rules.band_constraints",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
