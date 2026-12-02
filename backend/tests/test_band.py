"""숫자 구간 축의 구간 합 (band): 칸 이름 · 질문 범위 읽기, 칸 합치기, 정의어 (DB · LLM 없음)."""

from app.services import band
from app.services.dynamic_indicator import Dim

WEIGHT = Dim(
    4,
    "출생시 체중별",
    {
        "00": "계",
        "10": "1.5㎏미만",
        "20": "1.5 - 1.9㎏",
        "30": "2.0 - 2.4㎏",
        "40": "2.5 - 2.9㎏",
        "50": "3.0 - 3.4㎏",
        "60": "3.5 - 3.9㎏",
        "70": "4.0 - 4.4㎏",
        "80": "4.5㎏이상",
        "99": "미상",
    },
)
COHABIT = Dim(
    2,
    "동거기간별",
    {
        "00": "계",
        "01": "0∼4년",
        "02": "5∼9년",
        "03": "10∼14년",
        "04": "15∼19년",
        "05": "20년이상",
        "06": "20∼24년",
        "07": "25∼29년",
        "08": "30년이상",
        "99": "미상",
    },
)
MOTHER = Dim(
    3,
    "모의 연령(5세계급)별",
    {
        "00": "계",
        "16": "15세미만",
        "20": "15 - 19세",
        "35": "30 - 34세",
        "40": "35 - 39세",
        "45": "40 - 44세",
        "50": "45 - 49세",
        "56": "50세이상",
        "95": "연령미상",
    },
)


def test_labels_become_bands() -> None:
    assert band.parse_label("1.5㎏미만") == band.Band(None, 1.5, "kg", open_hi=True)
    assert band.parse_label("2.0 - 2.4㎏") == band.Band(2.0, 2.4, "kg")
    assert band.parse_label("4.5㎏ 이상") == band.Band(4.5, None, "kg")
    assert band.parse_label("20년이상") == band.Band(20, None, "년")
    assert band.parse_label("0∼4년") == band.Band(0, 4, "년")
    assert band.parse_label("미상") is None and band.parse_label("계") is None


def test_question_ranges_are_read() -> None:
    assert band.parse_ask("2.5kg 미만 아기")[0] == (
        band.Band(None, 2.5, "kg", open_hi=True),
        "2.5kg 미만",
    )
    assert band.parse_ask("4kg 이상")[0][0] == band.Band(4, None, "kg")
    assert band.parse_ask("2.5~3.9kg")[0][0] == band.Band(2.5, 3.9, "kg")
    assert band.parse_ask("20년 넘게 같이 산")[0][0] == band.Band(20, None, "년")


def test_union_sums_the_cells_a_range_covers() -> None:
    assert band.union_codes(WEIGHT, band.Band(None, 2.5, "kg", open_hi=True)) == ["10", "20", "30"]
    assert band.union_codes(WEIGHT, band.Band(4, None, "kg")) == ["70", "80"]
    assert band.union_codes(WEIGHT, band.Band(2.5, 3.9, "kg")) == ["40", "50", "60"]
    # 2.7kg 미만: 2.5-2.9 칸이 경계를 걸침 → 못 냄
    assert band.union_codes(WEIGHT, band.Band(None, 2.7, "kg", open_hi=True)) is None
    # 단위가 다르면 못 냄
    assert band.union_codes(WEIGHT, band.Band(None, 2.5, "g", open_hi=True)) is None


def test_overlapping_cells_prefer_the_wide_one() -> None:
    assert band.union_codes(COHABIT, band.Band(20, None, "년")) == ["05"]
    assert band.union_codes(COHABIT, band.Band(25, None, "년")) == ["07", "08"]
    assert band.union_codes(COHABIT, band.Band(None, 9, "년")) == ["01", "02"]


def test_mother_age_definition_word(monkeypatch) -> None:
    monkeypatch.setattr(
        band,
        "words",
        lambda: (
            band.Word("고령산모", "모의 연령", "35세 이상"),
            band.Word("저체중아", "체중", "2.5kg 미만"),
        ),
    )
    found = band.find(["고령산모 비중"], [MOTHER, WEIGHT], None)
    assert found == [band.Union(3, ("40", "45", "50", "56"), "고령산모(35세 이상)", defined=True)]
    found = band.find(["저체중아 출산 비중"], [MOTHER, WEIGHT], None)
    assert found == [band.Union(4, ("10", "20", "30"), "저체중아(2.5kg 미만)", defined=True)]
    # 사람 연령(35세 이상 인구)은 여기서 잇지 않는다 (lookup._age_codes 의 몫)
    assert band.find(["35세 이상 인구"], [MOTHER, WEIGHT], None) == []
    # 정의어가 없는 표에서는 아무것도 잇지 않는다
    assert band.find(["고령산모 비중"], [WEIGHT], None) == []


def test_definition_word_axis_by_title_or_other_names(monkeypatch) -> None:
    """정의어의 축은 표마다 이름이 달라 '|'로 여럿 둔다 ('결혼생활기간|동거기간'). 항목 축에 연령
    칸이 있는 표('35-39세(명)')는 축 이름이 '항목'이라 표 이름으로 본다"""
    monkeypatch.setattr(
        band,
        "words",
        lambda: (
            band.Word("고령산모", "모의 연령", "35세 이상"),
            band.Word("황혼이혼", "결혼생활기간|동거기간", "20년 이상"),
        ),
    )
    found = band.find(["황혼이혼 건수"], [COHABIT], None)
    assert found == [band.Union(2, ("05",), "황혼이혼(20년 이상)", defined=True)]
    items = Dim(
        0,
        "항목",
        {"T1": "출생아수(명)", "T5": "30-34세(명)", "T6": "35-39세(명)", "T7": "40-44세(명)",
         "T8": "45-49세(명)"},
    )  # fmt: skip
    title = "시군구/ 모의 평균 출산연령, 모의 연령별(5세간격) 출생"
    assert band.find(["고령산모 출생아 수"], [items], None) == []
    # 맨 위 칸이 '45-49세'에서 끝나면 35세 이상을 다 덮지 못한다 (50세 이상이 빠진다)
    assert band.find(["고령산모 출생아 수"], [items], None, title) == []
    items.codes["T9"] = "50세이상(명)"
    assert band.find(["고령산모 출생아 수"], [items], None, title) == [
        band.Union(0, ("T6", "T7", "T8", "T9"), "고령산모(35세 이상)", defined=True)
    ]
    # 숫자 범위는 정의어가 아니다
    assert band.find(["동거 20년 이상 이혼"], [COHABIT], None)[0].defined is False


def test_open_ended_cell_labels() -> None:
    """'~23주'는 23주까지, '42주~'는 42주부터"""
    assert band.parse_label("~23주") == band.Band(None, 23.0, "주")
    assert band.parse_label("42주~") == band.Band(42.0, None, "주")


def test_open_end_does_not_hold_the_boundary_cell() -> None:
    """'1년 미만' 칸은 '1년' 칸을 품지 않는다: '5년 미만'은 1년 미만 · 1년 · 2년 · 3년 · 4년"""
    years = Dim(2, "동거기간별", {"00": "계", "10": "1년 미만", "11": "1년", "12": "2년",
                                 "13": "3년", "14": "4년", "15": "5년"})  # fmt: skip
    ask = band.parse_ask("5년 미만")[0][0]
    assert band.union_codes(years, ask) == ["10", "11", "12", "13", "14"]


GESTATION = Dim(
    0,
    "항목",
    {"T00": "총계", "T11": "~23주", "T12": "24~27주", "T13": "28~31주", "T14": "32~35주",
     "T25": "36주", "T30": "37주", "T35": "38주", "T60": "43주~", "T90": "미상"},
)  # fmt: skip
GESTATION_TITLE = "시도/임신기간별 출생"


def test_weeks_before_means_under() -> None:
    """임신 'N주 전에 태어난'은 N주 미만이다. 'N년 전'은 그만큼 앞선 때라 구간이 아니다"""
    ask = band.parse_ask("임신 37주 전에 태어난 아기")[0][0]
    assert ask == band.Band(None, 37, "주", open_hi=True)
    assert band.union_codes(GESTATION, ask) == ["T11", "T12", "T13", "T14", "T25"]
    assert band.parse_ask("37주 이전 출생")[0][0] == ask
    assert band.parse_ask("5년 전 살던 곳") == []
    assert band.parse_ask("37주 전체 출생") == []


def test_definition_word_names_the_same_literal_range(monkeypatch) -> None:
    """'37주 전에 태어난 조산아': 글자 구간과 정의어가 같은 칸이면 정의어 이름으로 둔다 (정의어
    조건이 칸에 이어졌는지 이름으로 확인한다). 칸이 다르면 글자로 말한 구간을 그대로 둔다"""
    monkeypatch.setattr(band, "words", lambda: (band.Word("조산아", "임신기간", "37주 미만"),))
    found = band.find(["임신 37주 전에 태어난 조산아 비율"], [GESTATION], None, GESTATION_TITLE)
    cells = ("T11", "T12", "T13", "T14", "T25")
    assert found == [band.Union(0, cells, "조산아(37주 미만)", defined=True)]
    found = band.find(["36주 전에 태어난 조산아"], [GESTATION], None, GESTATION_TITLE)
    assert found == [band.Union(0, ("T11", "T12", "T13", "T14"), "36주 전")]


def test_defined_words_point_to_their_axes() -> None:
    assert band.defined_axes(["2024년 서울 고령산모 비율"]) == ["모의 연령"]
    assert band.defined_axes(["황혼이혼 건수"]) == ["결혼생활기간", "동거기간"]
    assert band.defined_axes(["2024년 서울 고령인구 비율"]) == []


def test_open_range_without_an_axis_in_its_unit_is_unplaced() -> None:
    """'3kg 이상'인데 표에 kg 축이 없으면 그 조건을 칸으로 만들 수 없다. 사람 나이('세')와 양쪽이
    닫힌 범위('2016~2025년', 연도일 수 있음)는 보지 않는다"""
    items = Dim(0, "항목", {"T1": "출생아수(명)", "T2": "합계출산율"})
    weight = Dim(
        2, "출생시 체중별", {"0": "계", "1": "2.5㎏미만", "2": "2.5 - 2.9㎏", "3": "3.0㎏이상"}
    )
    assert band.unplaced_asks("2024년 3kg 이상 출생아 수", [items], None) == ["3kg 이상"]
    assert band.unplaced_asks("2024년 3kg 이상 출생아 수", [items, weight], None) == []
    assert band.unplaced_asks("65세 이상 인구", [items], None) == []
    assert band.unplaced_asks("2016~2025년 출생아 수", [items], None) == []
