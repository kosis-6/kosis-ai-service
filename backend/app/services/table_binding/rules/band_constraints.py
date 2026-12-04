"""표의 구간 축에서 조건과 제외 범위를 찾는다."""

from __future__ import annotations

import re
import tomllib
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from app.services.statistics import lookup
from app.services.statistics.indicators import NOTES_PATH
from app.services.table_binding import band
from app.services.table_binding.rules import band_patterns

if TYPE_CHECKING:
    from app.services.table_binding.dynamic_indicator import Dim


def measure_asks(text: str) -> list[tuple[band.Band, str]]:
    """질문 글의 단위 있는 조건 → [(구간, 질문의 표현)]. 범위('3.2kg 이상' · '30~35주')에 더해
    '1년 6개월 안에'(그 길이 미만)와 '7년 6개월 만에'(한 점)도 읽는다"""
    norm = unicodedata.normalize("NFKC", text)
    said: dict[str, str] = {}

    def merge(m: re.Match) -> str:
        value = f"{int(m[1]) + (int(m[2]) if m[2] else 6) / 12:g}년"
        said[value] = m[0].strip()
        return value

    merged = band_patterns.COMPOUND.sub(merge, norm)

    def shown(text: str) -> str:
        for value, words in said.items():
            text = text.replace(value, words)
        return text.strip()

    ranges = band.parse_ask(merged)
    found = [s for _, s in ranges]
    out = [(b, shown(s)) for b, s in ranges]
    for m in band_patterns.WITHIN.finditer(merged):
        if not any(m[0] in f or f in m[0] for f in found):
            found.append(m[0])
            value = float(m[1])
            out.append(
                (
                    band.Band(None, value, band.UNITS[m[2]], open_hi=True),
                    f"{shown(m[1] + m[2])} 이내",
                )
            )
    for m in band_patterns.POINT.finditer(merged):
        value = float(m[1])
        if value.is_integer() or any(m[0] in f or f in m[0] for f in found):
            continue
        found.append(m[0])
        out.append((band.Band(value, value, band.UNITS[m[2]]), shown(m[1] + m[2])))
    return out


def in_unit(ask: band.Band, unit: str) -> band.Band | None:
    """같은 길이를 다른 단위로 ('18개월' → 1.5년). 바꿀 수 없는 단위면 None"""
    if ask.unit == unit:
        return ask
    if (k := band_patterns.SCALE.get((ask.unit, unit))) is None:
        return None

    def scaled(v: float | None) -> float | None:
        return None if v is None else round(v * k, 6)

    return band.Band(scaled(ask.lo), scaled(ask.hi), unit, ask.open_hi, ask.open_lo)


def axis_cells(dim: Dim, unit: str) -> dict[str, band.Band]:
    """그 단위의 구간 칸. 합계 칸과 다른 칸을 통째로 품는 넓은 칸('20년이상')은 뺀다"""
    bands = {
        c: b
        for c, n in dim.codes.items()
        if c != dim.total() and (b := band.parse_label(n)) is not None and b.unit == unit
    }
    return {c: b for c, b in bands.items() if not any(band._contains(b, o) for o in bands.values())}


def axis_ask(dim: Dim, ask: band.Band) -> band.Band | None:
    """이 분류가 질문 조건의 구간 축이면(그 단위의 칸이 둘 이상) 그 칸 단위로 바꾼 조건"""
    units = {b.unit for n in dim.codes.values() if (b := band.parse_label(n)) is not None}
    for unit in units:
        if (moved := in_unit(ask, unit)) is not None and len(axis_cells(dim, unit)) >= 2:
            return moved
    return None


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
    norm = band._norm(" ".join(t for t in texts if t))
    return [w for w in band.words() if band._norm(w.word) in norm]


def excludes_word(text: str, word: str) -> bool:
    """정의어 바로 뒤에 붙은 제외 표현 ('저체중아를 제외한', '저체중아가 아닌')."""
    tail = r"(?:\([^()]*\))?(?:은|는|이|가|을|를)?(?:제외|빼고|뺀|아닌)"
    return bool(re.search(re.escape(band._norm(word)) + tail, band._norm(text)))


def _excluded_band(ask: band.Band) -> tuple[band.Band, str] | None:
    if ask.lo is None and ask.hi is not None:
        label = f"{ask.hi:g}{ask.unit} {'이상' if ask.open_hi else '초과'}"
        return band.Band(ask.hi, None, ask.unit, open_lo=not ask.open_hi), label
    if ask.hi is None and ask.lo is not None:
        label = f"{ask.lo:g}{ask.unit} {'이하' if ask.open_lo else '미만'}"
        return band.Band(None, ask.lo, ask.unit, open_hi=not ask.open_lo), label
    return None


def _intersection(a: band.Band, b: band.Band) -> band.Band | None:
    lower = [v for v in (a.lo, b.lo) if v is not None]
    upper = [v for v in (a.hi, b.hi) if v is not None]
    lo, hi = max(lower, default=None), min(upper, default=None)
    open_lo = any(v.lo == lo and v.open_lo for v in (a, b))
    open_hi = any(v.hi == hi and v.open_hi for v in (a, b))
    if lo is not None and hi is not None and (lo > hi or (lo == hi and (open_lo or open_hi))):
        return None
    return band.Band(lo, hi, a.unit, open_hi=open_hi, open_lo=open_lo)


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
        if (b := band.parse_label(name)) is not None
    }
    return [
        shown
        for ask, shown in band.parse_ask(text)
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
    return any(band._norm(w) in band._norm(n) for w in dim_word.split("|") for n in names)


def find(texts: list[str], dims: list[Dim], region_dim: int | None, title: str = "") -> list[Union]:
    """질문 글(또는 조건 말)에서 단위 있는 범위 · 정의어를 찾아 각 축의 구간 합으로 잇는다"""
    out: list[Union] = []
    seen: set[int] = set()
    joined = " ".join(t for t in texts if t)
    defined = asked_words(texts)
    excluded_words = {w for w in defined if excludes_word(joined, w.word)}
    excluded_asks: list[tuple[band.Band, str, str | None]] = []
    included_asks: list[tuple[band.Band, str, str | None]] = []
    for w in defined:
        ranges = band.parse_ask(w.range)
        if "세" in w.range and (parsed := lookup.parse_age(w.range)):
            lo, hi = parsed
            ranges.append((band.Band(float(lo), None if hi is None else float(hi), "세"), w.range))
        for b, shown in ranges:
            if w in excluded_words:
                if excluded := _excluded_band(b):
                    complement, label = excluded
                    excluded_asks.append((complement, f"{w.word} 제외({label})", w.dim))
            else:
                included_asks.append((b, f"{w.word}({shown})", w.dim))
    # 제외 표현의 괄호 속 정의는 포함 조건이 아니다.
    explicit: list[tuple[band.Band, str, str | None]] = [
        (b, shown, None)
        for b, shown in band.parse_ask(joined)
        if not any(band._norm(shown) == band._norm(w.range) for w in excluded_words)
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
            codes = (
                band.union_codes(d, narrowed, age=age, complement=excluded) if narrowed else None
            )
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
