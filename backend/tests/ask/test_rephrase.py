"""일상 말 · 앞 대화에 기대는 말을 통계 질문으로 풀어 쓴 문장이 사용자의 말을 지켰는지 본다"""

import asyncio

import pytest

from app.services.ask import rephrase

pytestmark = pytest.mark.needs_data


@pytest.fixture(autouse=True)
def use_real(real_rephrase) -> None:
    pass


@pytest.mark.parametrize(
    ("question", "clear"),
    [
        ("2025년 서울 출생아 수 알려줘", True),
        ("최근 5년 부산 합계출산율 추이", True),
        ("시도별 고령인구 비율 순위", True),
        ("요즘 애 얼마나 태어나?", False),
        ("거기 고령화율은 왜 높아?", False),
        ("2020년 부산 남자는?", False),
    ],
)
def test_plain_question_is_not_sent_to_the_llm(question, clear):
    assert rephrase.plain(question) is clear


def test_only_conditions_and_bare_rate():
    assert rephrase.only_conditions("2020년 부산 남자는?")
    assert not rephrase.only_conditions("추이로 보여줘")
    assert not rephrase.only_conditions("출생아 수는?")
    assert rephrase.bare_rate("비율로 알려줘")
    assert not rephrase.bare_rate("고령인구 비율 알려줘")
    assert not rephrase.bare_rate("2020년에는?")


def settled(question, restated, talk=""):
    return rephrase.settle(question, restated, talk)


@pytest.mark.parametrize(
    ("question", "restated"),
    [
        ("요즘 애 얼마나 태어나?", "최근 출생아 수는?"),
        ("서울 사람 몇이야", "서울특별시의 총인구는?"),
        ("수도권에 노인 얼마나 살아?", "수도권의 65세 이상 인구는?"),
        ("경기도 인구는 전체의 몇 프로야?", "전국 총인구 대비 경기도 총인구 비율은?"),
        ("다문화 출생 얼마나 돼", "다문화 출생아 수는?"),
    ],
)
def test_restated_question_keeps_what_was_said(question, restated):
    assert settled(question, restated) == (restated, "")


@pytest.mark.parametrize(
    ("question", "restated", "why"),
    [
        ("2020년 서울 인구", "서울 총인구는?", "말한 연도"),
        ("부산 애 얼마나 태어나", "전국 출생아 수는?", "말한 지역"),
        ("애 얼마나 태어나", "서울 출생아 수는?", "없던 지역"),
        ("강남3구 성비", "강남구, 서초구, 송파구의 성비는?", "말한 묶음"),
        ("남자는 몇 살에 결혼해?", "평균 초혼연령은?", "말한 성별"),
        ("서울에 노인 비율", "서울 65세 이상 인구는?", "비율을 물었는데"),
        ("20대 인구", "총인구는?", "말한 연령"),
        ("합계로", "무엇을 묻는지 명확하지 않아요. 정보를 제공해 주세요.", "사용자에게 하는 말"),
        ("서울 다문화 가구 비중", "서울 다문화가구 국내출생 자녀 비율", "좁힘"),
        ("2025년 3월 부산에서 애 몇 명 태어났어?", "2025년 부산 출생아 수는?", "말한 월"),
        ("최근 5년 부산에서 애 몇 명 태어났어?", "최근 3년 부산 출생아 수는?", "상대 기간"),
        (
            "2025년 부산 출생아 수가 어느 정도였는지 알려줘",
            "2025년 부산 사망자 수는?",
            "말한 지표",
        ),
        ("2025년 부산에서 애 몇 명 태어났어?", "2025년 부산 출생아 비율은?", "개수를"),
    ],
)
def test_restated_question_that_changed_the_meaning_is_dropped(question, restated, why):
    text, note = settled(question, restated)
    assert text is None
    assert why in note


def test_made_up_year_is_erased():
    text, note = settled("서울 인구", "2023년 서울 총인구는?")
    assert text == "서울 총인구는?"
    assert "2023" in note


def test_year_of_the_talk_can_be_carried_over():
    said = "2020년 부산 총인구는?"
    assert settled("부산은?", said, "질문: 2020년 서울 인구") == (said, "")


def test_name_of_the_statistic_fills_an_unnamed_word():
    ask = "작년과 비교한 지표의 변화는?"
    assert rephrase._name_subject("작년이랑 비교하면?", ask, "총인구") == (
        "작년과 비교한 총인구의 변화는?"
    )
    named = "작년과 비교한 출생아 수의 변화는?"
    assert rephrase._name_subject("작년이랑 비교하면?", named, "총인구") == named


def read(monkeypatch, question, answer, **kw):
    async def ask(q, talk):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(rephrase, "_ask", ask)
    return asyncio.run(rephrase.read(question, **kw))


def test_read_returns_the_restated_question(monkeypatch):
    out = {"relation": "new", "question": "최근 출생아 수는?"}
    found = read(monkeypatch, "요즘 애 얼마나 태어나?", out)
    assert found == rephrase.Reading("최근 출생아 수는?", False)


@pytest.mark.parametrize(
    "answer",
    [
        RuntimeError("연결 실패"),
        {"relation": "other", "question": ""},
        {"relation": "new", "question": "서울 출생아 수는?"},  # 말하지 않은 지역
        {"relation": "new", "question": "요즘 애 얼마나 태어나?"},  # 바뀐 것이 없음
    ],
)
def test_read_falls_back_to_the_user_words(monkeypatch, answer):
    assert read(monkeypatch, "요즘 애 얼마나 태어나?", answer) is None


@pytest.mark.parametrize(
    ("question", "restated", "name"),
    [
        ("집에 몇 명이 살아? 평균 가구원 수", "세대당 인구는 얼마인가?", "평균 가구원 수"),
        ("집에 몇 명이 살아? 평균 가구원 수", "평균 가구원 수는?", None),
        ("요즘 애 얼마나 태어나?", "출생아 수는?", None),
    ],
)
def test_name_of_a_statistic_is_not_replaced(question, restated, name):
    assert rephrase.renamed(question, restated, {"평균가구원수"}) == name


@pytest.mark.parametrize(
    ("question", "asked"),
    [
        ("그때 노인 비율은?", "2050년 노인 비율은?"),
        ("그 해 출생아 수는?", "2050년 출생아 수는?"),
        ("그때그때 다른가?", "그때그때 다른가?"),
    ],
)
def test_that_time_is_the_year_of_the_last_answer(monkeypatch, question, asked):
    seen = []

    async def ask(text, talk):
        seen.append(text)
        return {"relation": "new", "question": text}

    monkeypatch.setattr(rephrase, "_ask", ask)
    reading = asyncio.run(rephrase.read(question, when=2050))
    assert seen == [asked]
    assert reading == (rephrase.Reading(asked, False) if asked != question else None)


def test_new_rewrite_does_not_inherit_previous_region(monkeypatch):
    assert (
        read(
            monkeypatch,
            "애 얼마나 태어났어?",
            {"relation": "new", "question": "부산 출생아 수는?"},
            talk="질문: 2025년 부산 사망자 수",
        )
        is None
    )
