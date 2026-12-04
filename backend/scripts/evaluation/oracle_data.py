"""평가 정답의 통계 조회 함수와 공통 조건을 제공한다."""

from typing import Any

import pandas as pd

from app.core.stats_db import rows as db_rows

FACTS = pd.DataFrame(
    db_rows(
        "select tbl_id, year, item_nm, c1_nm, c2_nm, c3_nm, region_code, value, scenario from facts"
    )
)


POP = pd.DataFrame(
    db_rows(
        "select year, region_code, sex, age, is_open_age, age_label, population from population"
    )
)


REGIONS = pd.DataFrame(
    db_rows("select region_code, region_name, kind, sido_name, last_year from regions")
)


SIDO = REGIONS[REGIONS.kind == "시도"].set_index("region_code").region_name.to_dict()


SIDO.pop("12", None)


def facts(tbl: str, **eq: Any) -> pd.DataFrame:
    df = FACTS[FACTS.tbl_id == tbl]
    for col, want in eq.items():
        df = df[df[col].isin(want)] if isinstance(want, (list, tuple, set)) else df[df[col] == want]
    return df


def one(tbl: str, **eq: Any) -> float:
    df = facts(tbl, **eq).drop_duplicates(
        ["year", "item_nm", "c1_nm", "c2_nm", "c3_nm", "region_code"]
    )
    assert len(df) == 1, (tbl, eq, len(df))
    return float(df.value.iloc[0])


def by_region(tbl: str, codes: list[str], **eq: Any) -> dict[str, float]:
    df = facts(tbl, region_code=codes, **eq).drop_duplicates("region_code")
    return {name_of(c): float(v) for c, v in zip(df.region_code, df.value, strict=False)}


def series(tbl: str, **eq: Any) -> dict[int, float]:
    df = facts(tbl, **eq).drop_duplicates("year").sort_values("year")
    return {int(y): float(v) for y, v in zip(df.year, df.value, strict=False)}


def pop(year: int, code: str, sex: str = "계", ages: tuple[int, int | None] | None = None) -> float:
    df = POP[(POP.year == year) & (POP.region_code == code) & (POP.sex == sex)]
    if ages is None:
        return float(df[df.age_label == "계"].population.sum())
    lo, hi = ages
    df = df[df.age.notna()]
    df = df[(df.age >= lo) & ((df.age <= hi) if hi is not None else True)]
    return float(df.population.sum())


def name_of(code: str) -> str:
    row = REGIONS[REGIONS.region_code == code]
    if code == "00":
        return "전국"
    name = row.region_name.iloc[0]
    return name if len(code) == 2 else f"{row.sido_name.iloc[0]} {name}"


def code_of(name: str, sido: str | None = None) -> str:
    df = REGIONS[(REGIONS.region_name == name) & (REGIONS.kind.isin(["시도", "시군구"]))]
    if sido:
        df = df[df.sido_name == sido]
    assert len(df) == 1, (name, sido, len(df))
    return df.region_code.iloc[0]


def gu_codes(sido_code: str, year: int) -> list[str]:
    df = REGIONS[(REGIONS.kind == "시군구") & REGIONS.region_code.str.startswith(sido_code)]
    return df[df.last_year >= year].region_code.tolist()


def pct(a: float, b: float) -> float:
    return a / b * 100


SEJONG, SEOUL, BUSAN, DAEGU, INCHEON, GWANGJU, DAEJEON, ULSAN = (
    "36",
    "11",
    "26",
    "27",
    "28",
    "29",
    "30",
    "31",
)


GYEONGGI, CHUNGBUK, CHUNGNAM, JEONNAM, GANGWON, JEONBUK = "41", "43", "44", "46", "51", "52"


METRO5 = [BUSAN, DAEGU, INCHEON, GWANGJU, DAEJEON]


THIRD_PLUS = ["3아", "4아", "5아", "6아", "7아", "8아이상"]


BIRTH = "출생건수 (명)"


MARRIAGE = "혼인건수 (건)"
