import pytest

from app.services.calculation.plans import plan_handoff, plan_maker

OFFICIAL = {"부산": "부산광역시", "대구": "대구광역시", "해운대구": "부산광역시 해운대구"}


@pytest.fixture(autouse=True)
def no_statistics_db(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve(name, year=None, sigungu=False):
        if name not in OFFICIAL:
            return {"status": "unknown_region"}
        return {"status": "ok", "display": OFFICIAL[name]}

    monkeypatch.setattr(plan_handoff.indicators, "resolve_region", resolve)


CENSUS = {"sex": "계", "asked": {"survey": "인구총조사"}}


def bound(**kw):
    s = {"op": "get", "indicator": 0, "regions": ["부산"], "years": ["2024"],
         "bind": {"route": "dict"}, "label": "출생아 수", "unit": "명",
         "table": "DT_1B8000H", "item": "T10"}  # fmt: skip
    return {**s, **kw}


def handoff(steps, parsed=None, answer=None):
    plan = {"steps": steps, **({"answer": {"step": answer}} if answer is not None else {})}
    result = plan_maker.finish(plan_maker.name_roles(plan))
    return plan_handoff.to_handoff(result, parsed or {"sex": "계"})


def test_team_example_older_share():
    older = bound(label="고령인구 비율", unit="%", table="DT_1IN1503", item="T00",
                  filters={"c2_id": "104"}, bind={"route": "dict_alt"},
                  ratio={"den_item": "T00", "den_filters": {"c2_id": "000"}, "scale": 100,
                         "num_label": "65세 이상 인구", "den_label": "전체 인구",
                         "part_unit": "명"})  # fmt: skip
    assert handoff([older], CENSUS) == {
        "status": "ok",
        "common": {"region": "부산광역시", "year": 2024, "survey": "인구총조사",
                   "unit": "명"},
        "steps": [
            {"id": "s0_num", "op": "lookup", "label": "65세 이상 인구",
             "table_id": "DT_1IN1503", "item_id": "T00", "filters": {"c2_id": "104"}},
            {"id": "s0_den", "op": "lookup", "label": "전체 인구",
             "table_id": "DT_1IN1503", "item_id": "T00", "filters": {"c2_id": "000"}},
            {"id": "s0", "op": "ratio", "label": "고령인구 비율", "numerator": "s0_num",
             "denominator": "s0_den", "scale": 100, "unit": "%"},
        ],
        "answer_step": "s0",
    }  # fmt: skip


def test_two_regions_stay_on_each_lookup_and_diff_names_base():
    steps = [bound(), bound(regions=["대구"]), {"op": "combine", "a": 0, "b": 1, "how": "diff"}]
    out = handoff(steps)
    assert out["common"] == {"year": 2024, "unit": "명"}
    assert [s.get("regions") for s in out["steps"][:2]] == [["부산광역시"], ["대구광역시"]]
    assert out["steps"][2] == {"id": "s2", "op": "diff", "a": "s0", "b": "s1", "base": "s1"}


def test_combine_ratio_uses_numerator_and_denominator_ids():
    steps = [bound(), bound(label="사망자 수", item="T20"),
             {"op": "combine", "a": 1, "b": 0, "how": "ratio", "scale": 100}]  # fmt: skip
    share = handoff(steps)["steps"][2]
    assert share == {"id": "s2", "op": "ratio", "numerator": "s1", "denominator": "s0",
                     "scale": 100}  # fmt: skip


def test_step_references_become_ids():
    steps = [
        bound(regions="all", years=["2024"]),
        {"op": "filter", "of": 0, "cond": {"above": {"from_step": 0}}},
        {"op": "rank", "of": 1, "top": 3},
        bound(regions={"from_step": 2}),
    ]
    out = handoff(steps)
    assert out["steps"][1]["of"] == "s0"
    assert out["steps"][1]["cond"] == {"above": {"from_step": "s0"}}
    assert out["steps"][1]["base"] == {"from_step": "s0"}
    assert out["steps"][2]["of"] == "s1"
    assert out["steps"][3]["regions"] == {"from_step": "s2"}


def test_age_codes_go_into_filters():
    s = bound(table="DT_1IN1503", item="T00", age_codes=["025", "030"], age_dim="c2")
    lookup = handoff([s])["steps"][0]
    assert lookup["filters"] == {"c2_id": ["025", "030"]}
    item_age = bound(table="DT_1B81A21", item=["T2", "T3"], age_codes=["T3"], age_dim="item")
    assert handoff([item_age])["steps"][0]["item_id"] == "T3"


def test_population_indicator_goes_as_population_step():
    older = {"op": "get", "indicator": 0, "regions": ["부산"], "years": ["latest"],
             "resolved_years": [2025], "label": "고령인구 비율", "unit": "%",
             "population": "고령인구 비율", "bind": {"route": "dict_population"}}  # fmt: skip
    out = handoff([older])
    assert out["common"] == {"region": "부산광역시", "year": 2025, "unit": "%"}
    assert out["steps"] == [
        {"id": "s0", "op": "population", "indicator": "고령인구 비율", "label": "고령인구 비율"}
    ]


def test_cannot_has_reason_only():
    missing = {"op": "get", "indicator": 0, "label": "유학생 수",
               "bind": {"route": "search_llm", "cannot": "period_unsupported"}}  # fmt: skip
    out = handoff([missing])
    assert out["status"] == "cannot" and out["reason"] == "period_unsupported"
    assert out["failed"][0]["id"] == "s0"
    assert "steps" not in out


def test_partial_keeps_usable_steps_and_failed():
    missing = {"op": "get", "indicator": 1, "label": "유학생 수",
               "bind": {"route": "search_llm", "cannot": "no_table"}}  # fmt: skip
    steps = [bound(), missing, {"op": "combine", "a": 1, "b": 0, "how": "ratio"}]
    out = handoff(steps)
    assert out["status"] == "partial"
    assert [s["id"] for s in out["steps"]] == ["s0"]
    assert "answer_step" not in out
    assert [(f["id"], f["reason"]) for f in out["failed"]] == [("s1", "no_table")]


def test_unknown_region_name_is_kept():
    assert plan_handoff.official("어딘가") == "어딘가"
    assert plan_handoff.official("해운대구") == "부산광역시 해운대구"


def test_resolved_years_replace_latest():
    out = handoff([bound(years=["latest"], resolved_years=[2024])])
    assert out["common"]["year"] == 2024
    many = handoff([bound(years=["2020~2022"], resolved_years=[2020, 2021, 2022])])
    assert many["common"]["year"] == [2020, 2021, 2022]


def test_population_step_carries_ages():
    band = {"op": "get", "indicator": 0, "regions": ["부산"], "years": ["2024"],
            "label": "80세 이상 인구 비율", "population": "연령대 인구 비율",
            "ages": [[80, None]], "bind": {"route": "dict_population"}}  # fmt: skip
    step = handoff([band])["steps"][0]
    assert (step["indicator"], step["ages"]) == ("연령대 인구 비율", [[80, None]])
