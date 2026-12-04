"""코드가 뜻을 정한 이어 묻기 · 판정을 넘기는 규칙"""

import pytest

from app.services.ask import ask_session as s
from app.services.ask import periods
from app.services.calculation import multi_indicator
from app.services.language import timeref
from app.services.qa.patterns import REGION_GROUPS

VALUE = {"type": "value", "indicator": "출생아 수", "regions": ["전국"], "year": 2025}
GROUP = {
    "type": "value",
    "indicator": "총인구",
    "regions": list(REGION_GROUPS["수도권"]),
    "group": "수도권",
    "aggregate": "sum",
}


@pytest.mark.parametrize(
    ("question", "start"),
    [
        ("10년 전이랑 비교해줘", 2015),
        ("5년 전과 비교하면?", 2020),
        ("10년 전보다 얼마나 늘었어?", 2015),
        ("10년 전에는?", None),  # 그 해의 값
        ("10년 전이랑 서울 비교해줘", None),  # 다른 조건이 있다
        ("최근 5년 추이", None),
    ],
)
def test_comparing_with_years_before(question, start):
    want = start and {"type": "trend", "start_year": start, "end_year": 2025}
    assert periods.years_before_changes(question, VALUE) == want


def test_group_is_taken_apart_and_put_together():
    apart = s.members_apart("각각 보여줘", GROUP)
    assert apart["type"] == "compare"
    assert not {"group", "aggregate"} & set(apart)
    again = s.members_together("합계로 보여줘", apart)
    assert (again["group"], again["aggregate"], again["type"]) == ("수도권", "sum", "value")


def test_group_words_with_another_request_are_left_to_the_reader():
    assert s.members_apart("각각 출생아 수는?", GROUP) is None
    assert s.members_apart("각각 보여줘", VALUE) is None
    apart = s.members_apart("각각 보여줘", GROUP)
    assert s.members_together("서울만 합계로", apart) is None
    assert s.members_together("합계출산율은?", apart) is None


def test_regions_without_a_group_name_are_joined_by_their_names():
    two = {"type": "compare", "indicator": "출생아 수", "regions": ["서울특별시", "부산광역시"]}
    assert s.members_together("합계는?", two)["group"] == "서울특별시 + 부산광역시"
    trend = s.members_together("합쳐서", {**two, "type": "trend"})
    assert trend["groups"] == [{"label": "서울특별시 + 부산광역시", "members": two["regions"]}]


@pytest.mark.parametrize(
    ("reply", "every"),
    [("둘 다 비교해서", True), ("합계로", True), ("각각 보여줘", True), ("첫 번째", False)],
)
def test_choosing_every_candidate(reply, every):
    assert s.picks_all(reply) is every


@pytest.mark.parametrize(
    ("question", "wanted"),
    [
        ("인구총조사 통계표 찾아줘", True),
        ("서울 인구 알려줘", False),
        ("이 값의 출처 통계표는?", False),
    ],
)
def test_asking_for_the_tables_themselves(question, wanted):
    assert s.wants_table_list(question) is wanted


def answered(result, text="답"):
    return {"status": "ok", "answer": text, "result": {"status": "ok", **result}}


def test_top_place_in_the_first_sentence_is_the_asked_form():
    ranking = [{"region": "경상북도", "value": 28}, {"region": "세종특별자치시", "value": 13}]
    res = answered({"ranking": ranking}, "고령인구 비율이 가장 높은 시도는 경상북도입니다.\n…")
    wrong = {"reason": "형태가 다름"}
    assert s._told_top(res, "제일 높은 곳은 어디야?", wrong)
    assert not s._told_top(res, "시도별 순위 알려줘", wrong)
    assert not s._told_top(res, "제일 높은 곳은 어디야?", {"reason": "대상이 다름"})


def test_latest_data_answers_a_question_without_a_period(monkeypatch):
    monkeypatch.setattr(timeref, "data_end", lambda today=None: 2025)
    wrong = {"reason": "기간이 다름"}
    res = answered({"value": 1, "year": 2025})
    assert s._told_latest(res, "서울 인구 알려줘", wrong)
    assert not s._told_latest(res, "최근 5년 서울 인구", wrong)
    assert not s._told_latest(res, "2020년 서울 인구", wrong)
    assert not s._told_latest(answered({"value": 1, "year": 2020}), "서울 인구 알려줘", wrong)


def test_measures_that_differ_only_in_sex_are_one_statistic():
    targets = [{"span": "남자 기대수명"}, {"span": "여자 기대수명"}]
    assert multi_indicator.same_but_sex("기대수명의 남녀 차이는?", targets)
    assert not multi_indicator.same_but_sex("기대수명의 차이는?", targets)
    other = [{"span": "남자 기대수명"}, {"span": "여자 사망률"}]
    assert not multi_indicator.same_but_sex("남녀 기대수명과 사망률", other)


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("question", "regions"),
    [
        ("송파구랑 비교하면 어디가 많아?", ["송파구"]),
        ("부산이랑 비교해줘", ["부산"]),
        ("송파구 출생아 수랑 비교하면?", None),  # 다른 통계
        ("2020년 송파구랑 비교하면?", None),  # 다른 시점
        ("송파구는?", None),  # 견주는 말이 없다
    ],
)
def test_comparing_the_last_answer_with_another_region(real_rephrase, question, regions):
    last = {"type": "trend", "indicator": "총인구", "regions": ["강남구"]}
    changes = s.versus_changes(question, last)
    assert (changes and changes["regions"]) == (regions and {"op": "add", "value": regions})
    if changes:
        assert changes["type"] == "compare"
