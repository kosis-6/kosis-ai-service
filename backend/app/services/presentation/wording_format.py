"""통계값의 공통 표기, 지표 이름, 조회 시점을 문장으로 표시한다."""

import re

from app.services.presentation import wording
from app.services.statistics import indicators


def repr_q(word):
    return f"'{word}'"


def _val(v, unit, full=False):
    if v is None:
        return "자료 없음"
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if " " not in unit:
        return f"{v:,}{unit}"
    if full and "당 " in unit:
        base, tail = unit.rsplit("당 ", 1)
        base = re.sub(r"\d{4,}", lambda m: f"{int(m[0]):,}", base)
        return f"{base}당 {v:,}{tail}"
    return f"{v:,}"


def _tail(unit):
    return unit.rsplit("당 ", 1)[1] if " " in unit and "당 " in unit else unit


def _meaning(name, v):
    meaning = indicators.INDICATORS.get(name, {}).get("meaning")
    if not meaning or v is None:
        return ""
    return f" {meaning.format(value=_val(v, ''))}이라는 뜻입니다."


SEX_IN_NAME = re.compile(r"남편|아내|남자|여자|남성|여성")


def _subject(r):
    name = r.get("indicator", "")
    if SEX_IN_NAME.search(name):
        return name
    return wording.SEX_WORDS.get(r.get("sex"), "") + name


NEGATIVE_MEANING = {
    "자연증가 건수": "사망자가 출생아보다 {value}명 더 많았습니다.",
    "순이동": "전출이 전입보다 {value}명 더 많은 순유출입니다.",
}


def _when(r):
    return r.get("period_label") or r.get("as_of") or f"{r['year']}년"


def _num(v, unit):
    if v is None:
        return "자료 없음"
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return f"{v:,}{unit}" if len(unit) <= 2 else f"{v:,} ({unit})"


def _signed(v, unit):
    return f"{v:+,}{unit}"


def _row_value(row, unit):
    value = _num(row["value"], unit)
    return f"{value} · {row['stage']}" if row.get("stage") else value
