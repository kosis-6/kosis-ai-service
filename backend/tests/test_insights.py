"""보고서 인사이트 후보 (services/insights): 코드가 계산한 숫자와 문장"""

from app.services import insights


def _lk(lid, label, unit, rows):
    return {
        "id": lid,
        "results": [
            {
                "label": label,
                "unit": unit,
                "cells": [
                    {"region": r, "period": p, "label": it, "value": v, "text": f"{v:,}{unit}"}
                    for r, p, it, v in rows
                ],
            }
        ],
        "sources": ["예시 표"],
    }


YEARS = ["2020", "2021", "2022", "2023", "2024"]


def _kinds(lookups):
    cands = insights.candidates(insights.facts_of(lookups))
    return {c["kind"]: c for c in cands}, cands


def test_indicator_name_keeps_words_ending_like_regions():
    assert insights.indicator_name("마포구 1인가구 수", {"마포구"}) == "1인가구 수"
    assert insights.indicator_name("고령인구 비율", {"마포구"}) == "고령인구 비율"
    assert insights.indicator_name("경상남도 김해시 등록외국인 수", {"김해시"}) == "등록외국인 수"


def test_change_steady_and_cagr():
    kinds, _ = _kinds(
        [
            _lk(
                "S1",
                "1인가구 수",
                "가구",
                [
                    ("마포구", y, "계", v)
                    for y, v in zip(YEARS, [70000, 73000, 77500, 80100, 82000], strict=True)
                ],
            )
        ]  # fmt: skip
    )
    ch = kinds["change"]
    assert ch["statement"] == (
        "마포구 1인가구 수는 2020년 70,000가구에서 2024년 82,000가구로 12,000가구(+17.1%) "
        "늘었습니다 (그사이 4개 구간 모두 같은 방향)."
    )
    assert ch["refs"] == ["S1#1", "S1#5"]
    assert "+4.0%" in kinds["cagr"]["statement"]
    assert "2022년(+4,500가구)" in kinds["biggest_step"]["statement"]


def test_divergence_between_indicators_same_region():
    kinds, cands = _kinds(
        [
            _lk(
                "S1",
                "1인가구 수",
                "가구",
                [("마포구", "2020", "계", 70000), ("마포구", "2024", "계", 82000)],
            ),
            _lk(
                "S2",
                "총인구",
                "명",
                [("마포구", "2020", "계", 372000), ("마포구", "2024", "계", 359000)],
            ),
        ]
    )
    d = kinds["divergence"]
    assert cands[0] is d  # 가장 인사이트다운 후보가 먼저
    assert "+17.1%" in d["statement"] and "-3.5%" in d["statement"]
    assert "반대 방향" in d["statement"]


def test_benchmark_rate_vs_national_and_rank_excludes_national():
    kinds, cands = _kinds(
        [
            _lk(
                "S3",
                "고령인구 비율",
                "%",
                [
                    ("전국", "2024", "계", 19.2),
                    ("마포구", "2024", "계", 16.1),
                    ("강남구", "2024", "계", 15.3),
                    ("노원구", "2024", "계", 21.0),
                ],
            )
        ]  # fmt: skip
    )
    bench = [c for c in cands if c["kind"] == "benchmark"]
    assert any("마포구는 16.1%로 전국(19.2%)보다 3.1%p 낮습니다" in c["statement"] for c in bench)
    assert "비교한 3개 지역 중" in kinds["rank"]["statement"]


def test_share_needs_total_item():
    kinds, _ = _kinds(
        [
            _lk(
                "S4",
                "마포구 연령별 1인가구",
                "가구",
                [
                    ("마포구", "2024", it, v)
                    for it, v in [("계", 82000), ("20대", 31000), ("30대", 22000)]
                ],
            )
        ]  # fmt: skip
    )
    assert "20대가 31,000가구로 전체(82,000가구)의 37.8%" in kinds["share"]["statement"]


def test_year_and_month_not_joined_into_one_series():
    _, cands = _kinds(
        [
            _lk(
                "S1",
                "주민등록인구",
                "명",
                [("김해시", "2025", "계", 533035), ("김해시", "2026.11", "계", 533221)],
            )
        ]
    )
    assert not [c for c in cands if c["kind"] == "change"]


def test_cells_without_region_field_use_where_and_text():
    lk = {
        "id": "S2",
        "results": [
            {"label": "경상남도 김해시 등록외국인 수", "unit": "명",
             "cells": [{"ref": "S2#1", "where": "김해시 2025", "text": "27,196명"}]},
            {"label": "경기도 시흥시 등록외국인 수", "unit": "명",
             "cells": [{"ref": "S2#2", "where": "시흥시 2025", "text": "42,178명"}]},
        ],
    }  # fmt: skip
    kinds, _ = _kinds([lk])
    assert kinds["gap"]["statement"] == (
        "2025년 등록외국인 수는 시흥시 42,178명, 김해시 27,196명으로 "
        "시흥시가 14,982명 많습니다 (1.55배)."
    )


def test_unitless_count_name_reads_as_count():
    kinds, _ = _kinds(
        [
            _lk(
                "S1",
                "출생아 수",
                "",
                [("울산광역시", "2020", None, 6617), ("울산광역시", "2025", None, 5574)],
            )
        ]
    )
    assert "줄었습니다" in kinds["change"]["statement"]


def test_single_value_answer_still_gets_a_value_candidate():
    kinds, cands = _kinds(
        [_lk("S1", "서울특별시 총인구", "명", [("서울특별시", "2023", "계", 9386034)])]
    )
    assert [c["kind"] for c in cands] == ["value"]
    assert cands[0]["statement"] == "2023년 서울특별시 총인구는 9,386,034명입니다."


def test_empty_region_is_no_region_not_the_period():
    """지역 축이 없는 표: 엔진은 region='' · where='2021 계'.
    where 첫 말(연도)을 지역으로 쓰지 않는다"""
    lk = {
        "id": "S1",
        "results": [
            {
                "label": "합계출산율",
                "unit": "명",
                "cells": [
                    {"ref": f"S1#{i}", "where": f"{p} 계", "text": f"{v}명", "value": v,
                     "period": p, "region": "", "label": "계"}
                    for i, (p, v) in enumerate([("2021", 0.81), ("2022", 0.78), ("2023", 0.72)], 1)
                ],
            }
        ],
    }  # fmt: skip
    kinds, _ = _kinds([lk])
    assert kinds["change"]["statement"].startswith("합계출산율은 2021년 0.81명에서 2023년 0.72명")


def test_partial_section_has_no_lowest_rank():
    """엔진이 칸 일부만 보여 준 결과(more>0): '가장 적은 곳'을 말하지 않는다"""
    lk = _lk("S1", "시군구 인구", "명", [(f"지역{i}", "2024", "계", 1000 - i) for i in range(24)])
    lk["results"][0]["more"] = 200
    _, cands = _kinds([lk])
    assert not [c for c in cands if c["kind"] == "rank"]


def test_item_named_in_cross_series():
    _, cands = _kinds(
        [
            _lk("S1", "인구", "명", [("서울", "2020", "남자", 100), ("서울", "2024", "남자", 120)]),
            _lk("S2", "출생아 수", "명", [("서울", "2020", "계", 100), ("서울", "2024", "계", 80)]),
        ]
    )
    d = next(c for c in cands if c["kind"] == "divergence")
    assert "인구(남자) +20.0%" in d["statement"]


def test_money_average_is_not_shared_out_of_total():
    _, cands = _kinds(
        [
            _lk(
                "S1",
                "월평균 임금",
                "원",
                [
                    ("전국", "2024", it, v)
                    for it, v in [("계", 3000000), ("남자", 3600000), ("여자", 2400000)]
                ],
            )
        ]  # fmt: skip
    )
    assert not [c for c in cands if c["kind"] == "share"]


def test_forecast_and_test_results_are_not_facts():
    """예측값 · 검정 p값은 관측값이 아니라 인사이트 재료에서 뺀다 (12/07)"""
    from app.services import insights

    observed = {"label": "혼인 건수", "unit": "건",
                "cells": [{"ref": "S1#1", "where": "2025", "text": "240,326건", "value": 240326.0,
                           "period": 2025, "region": "", "label": ""}]}  # fmt: skip
    later = {**observed["cells"][0], "ref": "S1#2", "period": 2030, "value": 173052.0}
    method = {"kind": "forecast"}
    forecast = {**observed, "label": "혼인 건수 예측", "method": method, "cells": [later]}
    facts = insights.facts_of([{"id": "S1", "results": [observed, forecast]}])
    assert [f["period"] for f in facts] == ["2025"]


def test_town_kinds_are_not_regions_in_rank():
    """읍부 · 면부 · 동부는 지역이 아니다: 시도 비교 · 기준 대비에 섞지 않는다 (12/07)"""
    rows = [("전국", 35.5), ("서울", 39.3), ("면부", 39.4), ("부산", 36.0)]
    _, cands = _kinds([_lk("S1", "1인가구 비율", "%", [(r, "2023", "계", v) for r, v in rows])])
    assert cands and not [c for c in cands if "면부" in c["statement"]]
