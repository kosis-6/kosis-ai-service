from __future__ import annotations

import json
import re
from importlib import import_module
from pathlib import Path

from app.core.stats_db import rows as _rows  # noqa: F401
from app.services.statistics import indicators
from app.services.statistics import population_latest as population_latest
from app.services.statistics.indicator import indicator_groups, indicator_result

POP_TABLE = "DT_1B04006"


POP_SOURCE = "국가데이터처 (구 통계청), 행정구역(시군구)별/1세별 주민등록인구 (DT_1B04006)"


POP_BASIS = "주민등록인구, 각 연도 12월 31일 기준"


AREA_SOURCE = "국토교통부 지적통계, 행정구역별·지목별 국토이용현황_시군구 (DT_MLTM_2300)"


AREA_TABLE = "DT_MLTM_2300"


AREA_ORG = "116"


AREA_BASIS = "지목 전체(계) 면적, 각 연도 12월 31일 기준"


HH_TABLE = "DT_1B040B3"


HH_SOURCE = "행정안전부, 행정구역(시군구)별 주민등록세대수 (DT_1B040B3)"


HH_BASIS = "주민등록 세대수, 각 연도 12월 31일 기준"


FOREIGN_TABLE = "DT_1B040A9C"


# 분자 · 분모가 주민등록인구 표가 아닌 지표의 그 값이 온 표 (답의 계산 근거 · figure.operands)
OPERAND_TABLES = {"households": HH_TABLE, "foreigners": FOREIGN_TABLE, "area": AREA_TABLE}


FOREIGN_ORG = "111"


FOREIGN_SOURCE = "법무부, 시군구별 및 국적(지역)별 등록외국인 현황 (DT_1B040A9C)"


FOREIGN_BASIS = "법무부 출입국·외국인정책 통계의 등록외국인"


FOREIGN_SEX = {"계": "0", "남": "1", "여": "2"}


PROJ_SOURCE = "국가데이터처 (구 통계청), 장래인구추계 시도편 주요 인구지표 (DT_1BPB002)"


PROJ_BASIS = "2022년 기준 장래인구추계, 각 연도 7월 1일 기준 (외국인 포함)"


PROJ_TABLE = "DT_1BPB002"


KOSIS_URL = "https://kosis.kr/statHtml/statHtml.do?orgId={org_id}&tblId={tbl_id}"


AGE_SHARE = "연령대 인구 비율"  # 연령 구간이 있어야 계산한다 (_get_indicator)


SEX_SHARES = ("여자 인구 비율", "남자 인구 비율")


# 질문의 말에서 코드가 정하는 지표. LLM에 이름을 보이면 다른 대상의 비율('1인 가구 중 여성
# 비율')이나 사람 수('남자 인구')도 이 이름으로 쓴다
SET_BY_CODE = {AGE_SHARE, *SEX_SHARES}


INDICATORS = {
    "총인구": {
        "unit": "명",
        "kind": "count",
        "formula": "주민등록 총인구",
        "calc": lambda c: c["total"],
        "projection_c3": "10",
    },
    "고령인구 비율": {
        "unit": "%",
        "kind": "ratio",
        "formula": "65세 이상 인구 ÷ 총인구 × 100",
        "calc": lambda c: indicator_result._div(c["old"], c["total"]),
        "projection_c3": "33",
        "operands": [("old", "65세 이상 인구", "명"), ("total", "총인구", "명")],
    },
    "유소년인구 비율": {
        "unit": "%",
        "kind": "ratio",
        "formula": "0~14세 인구 ÷ 총인구 × 100",
        "calc": lambda c: indicator_result._div(c["young"], c["total"]),
        "projection_c3": "31",
        "operands": [("young", "0~14세 인구", "명"), ("total", "총인구", "명")],
    },
    "노령화지수": {
        "unit": "유소년인구 100명당 명",
        "kind": "index",
        "formula": "65세 이상 인구 ÷ 0~14세 인구 × 100",
        "calc": lambda c: indicator_result._div(c["old"], c["young"]),
        "projection_c3": "50",
        "meaning": "유소년인구(0~14세) 100명당 65세 이상 인구가 {value}명",
        # '노인이 아이의 몇 배' 꼴로 물어도 답이 되게 배수(값 ÷ 100)를 함께 적는다
        "times": "65세 이상 인구가 0~14세 인구의 약 {value}배입니다.",
    },
    "생산연령인구 비율": {
        "unit": "%",
        "kind": "ratio",
        "formula": "15~64세 인구 ÷ 총인구 × 100",
        "calc": lambda c: indicator_result._div(c["working"], c["total"]),
        "operands": [("working", "15~64세 인구", "명"), ("total", "총인구", "명")],
    },
    "노년부양비": {
        "unit": "생산연령인구 100명당 명",
        "kind": "index",
        "formula": "65세 이상 인구 ÷ 15~64세 인구 × 100",
        "calc": lambda c: indicator_result._div(c["old"], c["working"]),
        "meaning": "생산연령인구(15~64세) 100명당 65세 이상 인구가 {value}명",
    },
    "노인 1명당 생산연령인구": {
        "unit": "명",
        "kind": "value",
        "diff_unit": "명",
        "formula": "15~64세 인구 ÷ 65세 이상 인구",
        "calc": lambda c: c["working"] / c["old"] if c.get("old") else None,
        "meaning": "65세 이상 인구 1명당 생산연령인구(15~64세)가 {value}명"
        " (실제 부양자 수가 아닌 연령별 인구 기준)",
    },
    "유소년부양비": {
        "unit": "생산연령인구 100명당 명",
        "kind": "index",
        "formula": "0~14세 인구 ÷ 15~64세 인구 × 100",
        "calc": lambda c: indicator_result._div(c["young"], c["working"]),
        "meaning": "생산연령인구(15~64세) 100명당 0~14세 인구가 {value}명",
    },
    "총부양비": {
        "unit": "생산연령인구 100명당 명",
        "kind": "index",
        "formula": "(0~14세 인구 + 65세 이상 인구) ÷ 15~64세 인구 × 100",
        "calc": lambda c: indicator_result._div((c["young"] or 0) + (c["old"] or 0), c["working"]),
        "meaning": "생산연령인구(15~64세) 100명당 부양할 인구(0~14세 + 65세 이상)가 {value}명",
    },
    "성비": {
        "unit": "여자 100명당 남자 수",
        "kind": "index",
        "formula": "남자 인구 ÷ 여자 인구 × 100",
        "calc": lambda c: indicator_result._div(c.get("male"), c.get("female")),
        "sexes": True,
        "meaning": "여자 100명당 남자가 {value}명",
    },
    "여자 인구 비율": {
        "unit": "%",
        "kind": "ratio",
        "formula": "여자 인구 ÷ 총인구 × 100",
        "calc": lambda c: indicator_result._div(c.get("female"), c.get("both")),
        "sexes": True,
        "operands": [("female", "여자 인구", "명"), ("both", "총인구", "명")],
    },
    "남자 인구 비율": {
        "unit": "%",
        "kind": "ratio",
        "formula": "남자 인구 ÷ 총인구 × 100",
        "calc": lambda c: indicator_result._div(c.get("male"), c.get("both")),
        "sexes": True,
        "operands": [("male", "남자 인구", "명"), ("both", "총인구", "명")],
    },
    "중위연령": {
        "unit": "세",
        "kind": "value",
        "diff_unit": "세",
        "digits": 1,
        "formula": "인구를 나이순으로 세웠을 때 가운데 사람의 나이 (1세별 인구로 보간)",
        "calc": lambda c: c.get("median_age"),
        "median": True,
        "meaning": "인구의 절반이 {value}세 미만",
    },
    "세대당 인구": {
        "unit": "명",
        "kind": "value",
        "diff_unit": "명",
        "formula": "주민등록 총인구 ÷ 주민등록 세대수",
        "rate": True,
        "calc": lambda c: c["total"] / c["households"] if c.get("households") else None,
        "households": True,
        "meaning": "한 세대에 평균 {value}명",
        "operands": [("total", "주민등록인구", "명"), ("households", "주민등록 세대수", "세대")],
    },
    "등록외국인 비율": {
        "unit": "%",
        "kind": "ratio",
        "formula": "등록외국인 수 ÷ 주민등록 총인구 × 100",
        "calc": lambda c: indicator_result._div(c.get("foreigners"), c["total"]),
        "foreigners": True,
        "operands": [("foreigners", "등록외국인", "명"), ("total", "주민등록인구", "명")],
    },
    "인구밀도": {
        "unit": "명/㎢",
        "kind": "value",
        "diff_unit": "명/㎢",
        "digits": 1,
        "rate": True,
        "formula": "주민등록 총인구 ÷ 행정구역 면적(㎢)",
        "calc": lambda c: c["total"] / c["area"] if c.get("area") else None,
        "area": True,
        "meaning": "1㎢(가로세로 1km 넓이)마다 평균 {value}명",
        "operands": [("total", "주민등록인구", "명"), ("area", "면적", "㎢")],
    },
}


DIFF_UNIT = {"count": "명", "ratio": "%p", "index": "포인트"}


NOTES_PATH = Path(__file__).resolve().parents[3] / "config" / "catalog_notes.toml"


AMBIGUOUS_NAMES = {
    "충청도": ["충청북도", "충청남도"],
    "충청": ["충청북도", "충청남도"],
    "경상도": ["경상북도", "경상남도"],
    "전라도": ["전북특별자치도", "전라남도"],
}


ROMANIZED_REGIONS = {
    "seoul": "서울",
    "busan": "부산",
    "daegu": "대구",
    "incheon": "인천",
    "gwangju": "광주",
    "daejeon": "대전",
    "ulsan": "울산",
    "sejong": "세종",
    "gyeonggi": "경기",
    "gangwon": "강원",
    "jeju": "제주",
}


ROMANIZED_REGION = re.compile(
    rf"(?<![a-z0-9])(?:{'|'.join(ROMANIZED_REGIONS)})(?:-do)?(?![a-z0-9])", re.IGNORECASE
)


def _norm(text):
    return re.sub(r"\s+", "", str(text))


# 두 도를 줄여 나란히 부른 말 ('충청남도와 북도' · '경상남북도' · '전남북' · '충남·북')
JOIN_WORD = r"\s*(?:와|과|이랑|랑|하고|및|이나|나|대|vs|,|·|/)\s*"


SHORT_SIDES = re.compile(
    rf"(?P<full>충청|전라|경상)\s*(?P<a>[남북])도(?P<join>{JOIN_WORD})(?P<b>[남북])도"
    rf"|(?P<both>충청|전라|경상)\s*(?P<pair>남북|북남)도"
    rf"|(?<![가-힣])(?P<short>[충전경])(?P<pair2>남북|북남)(?:도(?![가-힣]))?"
    rf"|(?<![가-힣])(?P<abbr>[충전경])(?P<a2>[남북])(?P<join2>{JOIN_WORD})(?P<b2>[남북])"
    r"(?:도(?=(?:의|은|는|가|를|에서|에)?(?:\s|$|[,?.])))?"
    r"(?=(?:의|은|는|이|가|을|를|에서|에)?(?:\s|$|[,?.]))"
)


PROVINCES = {"충": "충청", "전": "전라", "경": "경상"}


# 도 이름 없이 부른 '충청' · '충청 인구' ('충청남도' · '충청권' · '충청 지역'은 아니다)
BARE_CHUNGCHEONG = re.compile(
    r"(?<![가-힣])충청(?=(?:의|은|는|이|가|에서|에)?(?:\s+(?!지역|권)|$|[?.]))"
)


def spell_out_regions(text: str) -> str:
    """줄여 부른 도 이름을 다 적는다: 뒤 도가 앞 도와 같은 '충청'인 것을 글자만으로는 알 수 없다"""

    def full(m: re.Match) -> str:
        name = m["full"] or m["both"] or PROVINCES[m["short"] or m["abbr"]]
        if pair := m["pair"] or m["pair2"]:
            return f"{name}{pair[0]}도와 {name}{pair[1]}도"
        a, join, b = m["a"] or m["a2"], m["join"] or m["join2"], m["b"] or m["b2"]
        join = re.sub("과|이(?=[랑나])", lambda j: "와" if j[0] == "과" else "", join)
        return f"{name}{a}도{join}{name}{b}도"

    return BARE_CHUNGCHEONG.sub("충청도", SHORT_SIDES.sub(full, text))


def localize_region_names(text: str) -> str:
    return ROMANIZED_REGION.sub(lambda m: ROMANIZED_REGIONS[m[0].lower().removesuffix("-do")], text)


_MOVED = {
    "AGE_BANDS": "app.services.statistics.indicator.indicator_groups",
    "ALT_NOTES": "app.services.statistics.indicator.indicator_catalog",
    "FOUNDED": "app.services.statistics.indicator.indicator_periods",
    "MERGED": "app.services.statistics.indicator.indicator_regions",
    "NATIONAL_WORDS": "app.services.statistics.indicator.indicator_regions",
    "RegionSet": "app.services.statistics.indicator.indicator_regions",
    "_alias_map": "app.services.statistics.indicator.indicator_catalog",
    "_all_sido": "app.services.statistics.indicator.indicator_regions",
    "_base": "app.services.statistics.indicator.indicator_result",
    "_catalog_rows": "app.services.statistics.indicator.indicator_result",
    "_change_notes": "app.services.statistics.indicator.indicator_result",
    "_check": "app.services.statistics.indicator.indicator_result",
    "_components": "app.services.statistics.indicator.indicator_components",
    "_data_years": "app.services.statistics.indicator.indicator_result",
    "_diff_unit": "app.services.statistics.indicator.indicator_result",
    "_display": "app.services.statistics.indicator.indicator_result",
    "_exclusions": "app.services.statistics.indicator.indicator_catalog",
    "_get_indicator": "app.services.statistics.indicator.indicator_catalog",
    "_mark_monthly": "app.services.statistics.indicator.indicator_periods",
    "_month_values": "app.services.statistics.indicator.indicator_periods",
    "_monthly": "app.services.statistics.indicator.indicator_periods",
    "_not_yet": "app.services.statistics.indicator.indicator_periods",
    "_operand": "app.services.statistics.indicator.indicator_result",
    "_out_of_range_reason": "app.services.statistics.indicator.indicator_result",
    "_prepare": "app.services.statistics.indicator.indicator_result",
    "_region_names": "app.services.statistics.indicator.indicator_regions",
    "_survey_of": "app.services.statistics.indicator.indicator_catalog",
    "_with_projection_compare": "app.services.statistics.indicator.indicator_series",
    "_years_of": "app.services.statistics.indicator.indicator_components",
    "age_bands": "app.services.statistics.indicator.indicator_groups",
    "age_label": "app.services.statistics.indicator.indicator_catalog",
    "alt_spec": "app.services.statistics.indicator.indicator_catalog",
    "alt_surveys": "app.services.statistics.indicator.indicator_catalog",
    "canonical_name": "app.services.statistics.indicator.indicator_catalog",
    "compare": "app.services.statistics.indicator.indicator_series",
    "composition": "app.services.statistics.indicator.indicator_groups",
    "districts": "app.services.statistics.indicator.indicator_groups",
    "excluded_phrase": "app.services.statistics.indicator.indicator_catalog",
    "find_in_text": "app.services.statistics.indicator.indicator_catalog",
    "find_regions": "app.services.statistics.indicator.indicator_regions",
    "founded_year": "app.services.statistics.indicator.indicator_periods",
    "in_year": "app.services.statistics.indicator.indicator_regions",
    "kosis_url": "app.services.statistics.indicator.indicator_catalog",
    "latest_year": "app.services.statistics.indicator.indicator_periods",
    "member_names": "app.services.statistics.indicator.indicator_regions",
    "not_yet_founded": "app.services.statistics.indicator.indicator_periods",
    "population_spec": "app.services.statistics.indicator.indicator_catalog",
    "projection": "app.services.statistics.indicator.indicator_groups",
    "projection_code": "app.services.statistics.indicator.indicator_groups",
    "rank": "app.services.statistics.indicator.indicator_groups",
    "rank_level": "app.services.statistics.indicator.indicator_groups",
    "rank_where": "app.services.statistics.indicator.indicator_groups",
    "region_mentions": "app.services.statistics.indicator.indicator_regions",
    "resolve_region": "app.services.statistics.indicator.indicator_regions",
    "sido_level": "app.services.statistics.indicator.indicator_groups",
    "source_surveys": "app.services.statistics.indicator.indicator_catalog",
    "spec": "app.services.statistics.indicator.indicator_catalog",
    "spec_tables": "app.services.statistics.indicator.indicator_catalog",
    "specs": "app.services.statistics.indicator.indicator_catalog",
    "times_text": "app.services.statistics.indicator.indicator_result",
    "trend": "app.services.statistics.indicator.indicator_series",
    "value": "app.services.statistics.indicator.indicator_series",
    "without_national": "app.services.statistics.indicator.indicator_regions",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    demos = [
        (
            "2025년 서울과 부산 중 고령인구 비율이 높은 지역은?",
            lambda: indicators.compare("고령인구 비율", ["서울", "부산"], 2025),
        ),
        (
            "최근 5년간 부산 고령화율 변화는?",
            lambda: indicators.trend("고령화율", "부산", 2020, 2025),
        ),
        (
            "2025년 고령인구 비율이 가장 높은 시도 3곳은?",
            lambda: indicator_groups.rank("고령인구 비율", 2025, top=3),
        ),
        ("2015~2025년 대구 인구 증감률은?", lambda: indicators.trend("총인구", "대구", 2015, 2025)),
        (
            "2030년 서울 고령인구 비율은? (수록 기간 밖)",
            lambda: indicators.value("고령인구 비율", "서울", 2030),
        ),
        ("2025년 전남광주 인구는? (출범 전)", lambda: indicators.value("인구", "전남광주", 2025)),
        ("중구 인구는? (같은 이름 여럿)", lambda: indicators.value("인구", "중구", 2025)),
        ("서울 중구 노령화지수는?", lambda: indicators.value("노령화지수", "서울 중구", 2025)),
    ]
    for question, fn in demos:
        print(f"\n### {question}")
        print(json.dumps(fn(), ensure_ascii=False, indent=2))
