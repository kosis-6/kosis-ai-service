"""보고서 전체를 묶는 내용: 제목 · 개요 · 전체 요약 · 비교 그래프."""

from app.services.reporting import report_compare as rc
from app.services.reporting import report_overview as ro


def result(
    value, unit="명", *, ind="총인구", region="서울특별시", period="2025년", kind="value", **more
):
    figure = {
        "label": " ".join(x for x in (period, region, ind) if x),
        "indicator": ind,
        "value": value,
        "unit": unit,
        "kind": kind,
        "conditions": {"region": region, "period": period, "sex": None, "ages": None},
        "is_projection": False,
        "rows": [],
        "tbl_ids": ["T"],
        **more,
    }
    return {"figure": figure, "question": "q", "summary": None, "sources": [{"name": "자료"}]}


def trend(values, start=2020, **kw):
    rows = [{"label": f"{start + i}년", "value": v} for i, v in enumerate(values)]
    period = f"{rows[0]['label'][:-1]}~{rows[-1]['label']}"
    return result(values[-1], kind="series", period=period, rows=rows, **kw)


def items(*snaps):
    return rc.items_of([{"turn_id": i, "snapshot": s} for i, s in enumerate(snaps, 1)])


def text(its):
    return [line["text"] for line in ro.overview(its, rc.compare(its))]


def test_title_and_scope_come_from_the_results():
    its = items(result(100), result(0.8, "명", ind="합계출산율"))
    assert ro.title_of(its) == "서울특별시 총인구와 합계출산율 통계 보고서"
    scope = {row["name"]: row["value"] for row in ro.scope_of(its)}
    assert scope == {
        "대상 지역": "서울특별시",
        "기간": "2025년",
        "지표": "총인구, 합계출산율",
        "자료": "자료",
    }


def test_title_leaves_out_regions_when_both_are_many():
    regions = ("서울특별시", "부산광역시")
    its = items(
        *(result(1, ind=ind, region=r) for ind in ("가", "나", "다") for r in regions),
    )
    assert ro.title_of(its) == "가 · 나 · 다 통계 보고서"


def test_overview_says_the_change_of_a_trend():
    lines = text(items(trend([100, 110, 130])))
    assert any("늘었습니다" in line and "30.0%" in line for line in lines)


def test_overview_compares_the_places_that_were_asked_apart():
    its = items(result(300), result(100, region="부산광역시"), result(200, region="대구광역시"))
    (line,) = [x for x in text(its) if "가장" in x]
    assert "서울특별시(300명)" in line
    assert "부산광역시(100명)" in line


def test_every_sentence_points_at_its_results():
    its = items(result(300), result(100, region="부산광역시"), trend([100, 90]))
    ids = {it["id"] for it in its} | {d["id"] for d in rc.compare(its)["derived"]}
    lines = ro.overview(its, rc.compare(its))
    assert all(line["refs"] and set(line["refs"]) <= ids for line in lines)


def test_results_that_differ_in_one_condition_share_a_chart():
    (chart,) = ro.comparison_charts(items(result(300), result(100, region="부산광역시")))
    assert chart["type"] == "bar"
    assert [r["value"] for r in chart["rows"]] == [300, 100]


def test_trends_are_drawn_on_the_same_years():
    (chart,) = ro.comparison_charts(
        items(trend([1, 2, 3]), trend([5, 6], start=2021, region="부산광역시"))
    )
    assert chart["type"] == "line"
    assert [r["label"] for r in chart["rows"]] == ["2020", "2021", "2022"]
    assert [r["values"] for r in chart["rows"]] == [[1, None], [2, 5], [3, 6]]


def test_unlike_results_are_not_drawn_together():
    assert ro.comparison_charts(items(result(1), result(2, "%", ind="비율"))) == []
    both = items(result(1), result(2, region="부산광역시", period="2020년"))
    assert ro.comparison_charts(both) == []
