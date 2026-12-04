import asyncio
from datetime import date

import pytest

from app.services import qa
from app.services.ask import ask_session
from app.services.ask import conditions as ask_conditions
from app.services.calculation import cross_indicator as x
from app.services.statistics import indicators, lookup


@pytest.fixture
def seoul_region(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve_region(name, year=None, sigungu=False):
        if name == "서울":
            return {"status": "ok", "display": name, "kind": "시도", "region_code": "11"}
        return {"status": "unknown_region", "region": name}

    monkeypatch.setattr(indicators, "_region_names", lambda: ("서울",))
    monkeypatch.setattr(indicators, "resolve_region", resolve_region)


@pytest.mark.parametrize(
    ("question", "indicator", "base"),
    [
        ("여자 아기 100명 태어날 때 남자 아기는 몇 명 태어나?", "출생성비", 100),
        ("여아 50명 출생할 때 남아는 몇 명이야?", "출생성비", 50),
        ("태어난 아기 성비 알려줘", "출생성비", None),
        ("남자 아기 200명 태어날 때 여자 아기는 몇 명?", "남아 100명당 여아 수", 200),
        ("여자아이는 남자아이 1,000명당 몇 명이야?", "남아 100명당 여아 수", 1000),
        ("남아 백 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 100),
        ("남아 한 명을 기준으로 여아는 몇 명이야?", "남아 100명당 여아 수", 1),
    ],
)
def test_birth_sex_ratio_words(
    seoul_region, question: str, indicator: str, base: int | None
) -> None:
    parsed = qa.correct(
        f"2025년 서울 {question}",
        {"type": "value", "indicator": "출생아 수", "regions": ["서울"], "sex": "남"},
    )
    assert parsed["indicator"] == indicator
    assert parsed.get("birth_ratio_base") == base
    assert parsed["grounded"] is True
    assert parsed["sex"] == "계" and not parsed.get("split_sex")


@pytest.mark.parametrize(
    ("question", "indicator", "base"),
    [
        ("남아 이백 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 200),
        ("남아가 이천 명 태어나면 여아는 몇 명?", "남아 100명당 여아 수", 2000),
        ("남아이십명당 여아는 몇 명이야?", "남아 100명당 여아 수", 20),
        ("여아 이백오십 명당 남아는 몇 명이야?", "출생성비", 250),
        ("남아 천오백 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 1500),
        ("여아 이만 명당 남아는 몇 명이야?", "출생성비", 20000),
        ("남아 스물다섯 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 25),
        ("여아 열한 명당 남아는 몇 명이야?", "출생성비", 11),
        ("남아 1만 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 10000),
        ("여자아이가 2천 명 태어날 때 남자아이는?", "출생성비", 2000),
        ("남아 1억 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 10**8),
        ("남아 일억 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 10**8),
        ("남아 1억 5천만 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 150_000_000),
        ("여아 삼억오천만 명당 남아는 몇 명이야?", "출생성비", 350_000_000),
        ("남아 1조 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 10**12),
        ("여아 이조 오천억 명당 남아는 몇 명이야?", "출생성비", 2_500_000_000_000),
        # 숫자 + 단위를 이어 쓴 수 (11/26 리뷰: '2천 5백'을 기준 인원으로 못 읽음)
        ("남아 2천 5백 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 2500),
        ("남아 2천5백 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 2500),
        ("여아 2천 오백 명당 남아는 몇 명이야?", "출생성비", 2500),
        ("남아 1만 2천 명당 여아는 몇 명이야?", "남아 100명당 여아 수", 12000),
        ("여아 3백 명당 남아는 몇 명이야?", "출생성비", 300),
    ],
)
def test_birth_sex_ratio_reads_korean_numbers(question: str, indicator: str, base: int) -> None:
    assert qa.birth_sex_ratio_reference(question) == (indicator, base)


@pytest.mark.parametrize(("text", "count"), [("0천", 0), ("0만", 0), ("천", 1000), ("만", 10000)])
def test_zero_before_a_unit_is_zero_not_one(text: str, count: int) -> None:
    """'0천'을 1,000명으로 읽었다 (11/26 리뷰). 앞 수가 없을 때만 1이다.
    0명 기준은 계산 단계가 '기준 인원은 1명 이상이어야 합니다'로 거절한다"""
    assert qa.birth_ratio_count(text) == count


@pytest.mark.parametrize(
    ("reply", "base"),
    [
        ("그럼 이백 명 기준으로는?", 200),
        ("스물다섯 명당은?", 25),
        ("1만 명 기준으로는?", 10000),
        ("그럼 1억 명 기준으로는?", 10**8),
        ("삼조 명당은?", 3 * 10**12),
        ("그럼 2천 5백 명 기준으로는?", 2500),
    ],
)
def test_birth_ratio_count_reply_reads_korean_numbers(reply: str, base: int) -> None:
    count = ask_session.BIRTH_RATIO_COUNT_REPLY.fullmatch(reply)
    assert count and qa.birth_ratio_count(count["count"]) == base


@pytest.mark.parametrize(
    "question",
    [
        "남녀 성비 알려줘",
        "거제시는 여자 100명당 남자 몇 명이야?",
        "작년에 아기 몇 명 태어났어?",
        "서울에서 남자 아기 100명이 태어났어?",
        "남아 100명당 미숙아는 몇 명이야?",
    ],
)
def test_population_sex_ratio_is_not_birth(question: str) -> None:
    assert qa.birth_sex_ratio_reference(question) is None
    assert not qa.BIRTH_SEX_RATIO_WORDS.search(question)


@pytest.fixture
def birth_counts(monkeypatch: pytest.MonkeyPatch, seoul_region) -> None:
    counts = {"T2": 23453, "T3": 22063}

    def prepare(spec, names, y0, y1, sex, ages):
        regions = [{"display": names[0], "region_code": "11"}]
        return regions, spec["sources"][0], [], "", []

    def sum_counts(src, codes, y0, y1, item_field, filters, age_codes):
        return {(y0, codes[0]): counts[src[item_field]]}

    monkeypatch.setattr(indicators, "_data_years", lambda: (1993, 2025))
    monkeypatch.setattr(indicators, "kosis_url", lambda table: f"https://kosis.kr/{table}")
    monkeypatch.setattr(lookup, "refresh_if_reloaded", lambda: None)
    monkeypatch.setattr(lookup, "_prepare", prepare)
    monkeypatch.setattr(lookup, "_sum", sum_counts)
    monkeypatch.setattr(
        lookup,
        "_table",
        lambda table: {
            "tbl_nm": "시군구/성/출산순위별 출생",
            "org_nm": "국가데이터처",
            "basis": "",
        },
    )


@pytest.mark.parametrize(
    ("question", "expected", "calculation"),
    [
        (
            "여아 100명당 남아는 몇 명?",
            106.30,
            "남아 출생아 수 23,453명 ÷ 여아 출생아 수 22,063명 × 100",
        ),
        (
            "남아 100명당 여아는 몇 명?",
            94.07,
            "여아 출생아 수 22,063명 ÷ 남아 출생아 수 23,453명 × 100",
        ),
        (
            "여아 50명당 남아는 몇 명?",
            53.15,
            "남아 출생아 수 23,453명 ÷ 여아 출생아 수 22,063명 × 50",
        ),
        (
            "남아 1,000명당 여아는 몇 명?",
            940.73,
            "여아 출생아 수 22,063명 ÷ 남아 출생아 수 23,453명 × 1,000",
        ),
    ],
)
def test_birth_sex_ratio_calculation(birth_counts, question, expected, calculation) -> None:
    parsed = qa.correct(
        f"2025년 서울 {question}",
        {"type": "value", "indicator": "출생성비", "regions": ["서울"], "year": 2025, "sex": "계"},
    )
    result = qa.compute(parsed)

    assert result["status"] == "ok" and result["value"] == expected
    assert str(expected) in qa.summary(result)
    assert calculation in qa.render(result)
    if (base := parsed["birth_ratio_base"]) != 100:
        assert f"{base:,}명당" in qa.summary(result)


def test_birth_sex_ratio_reverse_followup(birth_counts, monkeypatch: pytest.MonkeyPatch) -> None:
    async def unexpected_extract(*args, **kwargs):
        pytest.fail("출생성비를 뒤집는 후속 질문에서 LLM을 호출했습니다")

    monkeypatch.setattr(ask_session, "extract", unexpected_extract)
    state = {
        "conditions": {
            "type": "value",
            "indicator": "출생성비",
            "regions": ["서울"],
            "year": 2025,
            "sex": "계",
            "birth_ratio_base": 50,
        },
        "sources": {"indicator": "user", "regions": "user", "period": "user"},
        "last": {"status": "ok", "answer": "여아 50명당 53.15명입니다."},
    }
    response, sources, _ = asyncio.run(ask_session._turn(state, "그럼 반대로는?"))

    assert response["request_type"] == ask_session.CHANGE
    assert response["parsed"]["indicator"] == "남아 100명당 여아 수"
    assert response["result"]["year"] == 2025 and response["result"]["region"] == "서울"
    assert response["result"]["value"] == 47.04
    assert "남아 50명당 여아 수" in response["answer"]

    state = ask_session.next_state(state, "그럼 반대로는?", response, sources)
    changed, sources, _ = asyncio.run(ask_session._turn(state, "그럼 1,000명 기준으로는?"))
    assert changed["result"]["value"] == 940.73
    assert {"name": "지표", "value": "남아 1,000명당 여아 수", "source": "user"} in (
        ask_conditions.applied(changed["parsed"], sources)
    )


@pytest.mark.parametrize("base", [0, -50])
def test_birth_sex_ratio_rejects_nonpositive_base(birth_counts, base: int) -> None:
    parsed = qa.correct(
        f"2025년 서울 남아 {base}명당 여아는 몇 명?",
        {"type": "value", "indicator": "출생성비", "regions": ["서울"], "year": 2025},
    )
    result = qa.compute(parsed)
    assert result["status"] == "band_mismatch"
    assert result["reason"] == "기준 인원은 1명 이상이어야 합니다."


@pytest.mark.parametrize(
    ("question", "hit"),
    [
        ("작년에 혼인 신고 안 한 부모한테서 태어난 아기 비율 얼마야?", True),
        ("혼외 출생아 몇 명이야?", True),
        ("결혼 안 한 부모에게서 태어난 아이 수", True),
        ("혼인 신고 안 한 커플 몇 쌍이야?", False),
        ("작년에 아기 몇 명 태어났어?", False),
    ],
)
def test_out_of_wedlock_birth_words(question: str, hit: bool) -> None:
    found = bool(qa.OUT_OF_WEDLOCK.search(question) and qa.BIRTH_WORDS.search(question))
    assert found is hit


@pytest.mark.parametrize(
    ("question", "past"),
    [
        ("외국인 작년에 얼마나 늘었어?", True),
        ("2025년 외국인 몇 명이야?", True),
        ("2024년 외국인 몇 명이야?", False),
        ("외국인은 몇 명인가요?", False),
        ("외국인 제일 많이 사는 데 세 곳 어디야?", False),
        ("재작년 외국인 몇 명이야?", False),
    ],
)
def test_bare_foreigner_rule_uses_years_said_in_question(monkeypatch, question, past) -> None:
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"end_year": 2024})
    assert qa._past_foreign_residents(question, date(2026, 11, 25)) is past


@pytest.mark.parametrize(
    "question",
    [
        "화성시 사는 사람 등록된 외국인까지 다 합치면 몇 명이야?",
        "화성시 인구랑 등록된 외국인까지 합치면 몇 명이야?",
    ],
)
def test_people_plus_registered_foreigners_is_a_sum(question: str) -> None:
    c = x.detect(question)
    assert c is not None and (c.num, c.den, c.form) == ("총인구", "등록외국인 수", "sum")


def test_people_alone_is_not_a_sum() -> None:
    assert x.detect("화성시 사는 사람 몇 명이야?") is None


def test_birth_count_uses_sex_breakdown_for_lookup_and_trend(monkeypatch) -> None:
    spec = indicators.spec("출생아 수")
    monkeypatch.setattr(lookup, "_years", lambda _: (2015, 2025))

    total, _ = lookup._pick(spec, "시도", 2024, 2024, "계")
    male, _ = lookup._pick(spec, "시도", 2024, 2024, "남")
    assert total["table"] == "DT_1B8000H"
    assert (male["table"], male["item_id"]) == ("DT_1B81A03", "T2")
    [(female, start, end)] = lookup._spans(spec, "시도", 2021, 2025, "여")
    assert (female["table"], female["item_id"], start, end) == ("DT_1B81A03", "T3", 2021, 2025)


@pytest.fixture
def data_years(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(indicators, "_data_years", lambda: (2008, 2025))


RATE_TODAY = date(2026, 11, 30)


@pytest.mark.parametrize(
    ("question", "reading", "kind", "cross"),
    [
        (
            "2025년 서울 주민 1천 명당 등록외국인 몇 명꼴이야?",
            "등록외국인 비율",
            "value",
            ("등록외국인 수", "총인구", 1000),
        ),
        (
            "서울 인구에서 결혼이민자가 차지하는 비중은?",
            "결혼이민자 비율",
            "composition",
            ("결혼이민자 수", "총인구", 100),
        ),
        (
            "최근 5년간 등록외국인 가운데 결혼이민자가 차지하는 비율 변화는?",
            "등록외국인 중 결혼이민자 비율",
            "trend",
            ("결혼이민자 수", "등록외국인 수", 100),
        ),
    ],
)
def test_rate_reading_is_not_turned_into_count(
    seoul_region, data_years, question, reading, kind, cross
) -> None:
    # 비율 · N명당을 물었는데 질문 글자에 보이는 건수 지표(등록외국인 수 · 결혼이민자 수)로
    # 바꾸면 건수로 답한다. 두 지표를 나눈 값으로 잇는다
    parsed = qa.correct(
        question,
        {"type": kind, "indicator": reading, "regions": [], "sex": "계", "year": 2025},
        RATE_TODAY,
    )
    got = parsed.get("cross") or {}
    assert (got.get("num"), got.get("den"), got.get("scale")) == cross
    assert parsed["type"] in ("value", "trend") and parsed["grounded"] is True


def test_per_base_with_count_reading_goes_to_tables(seoul_region, data_years) -> None:
    # 기준 N명당 값을 물었는데 건수 지표로 읽었고 두 지표 나누기로도 잇지 못하면 사전 답(건수)을
    # 두지 않는다
    parsed = qa.correct(
        "2025년 서울 인구 100명당 몇 명이 이사했어?",
        {"type": "value", "indicator": "이동자 수", "regions": ["서울"], "sex": "계"},
        RATE_TODAY,
    )
    assert parsed["indicator"] == "이동자 수" and not parsed.get("cross")
    assert parsed["grounded"] is False
    assert parsed["ungrounded_by"] == "기준 N명당 값을 물었는데 건수 지표"


@pytest.mark.parametrize("reading", ["노년부양비", "총인구"])
def test_dependency_ratio_by_age_groups_and_base(seoul_region, data_years, reading) -> None:
    # '일하는 연령 100명이 부양하는 노인 수' = 노년부양비. '노인'(연령)과 '몇 명' 때문에 연령 구간
    # 인구 수(총인구)로 바꾸지 않는다. 미래 연도의 값을 물은 것이라 예측 거절도 아니다
    parsed = qa.correct(
        "2052년 서울 일하는 연령 100명이 부양하는 노인 수 몇 명으로 예상돼?",
        {"type": "value", "indicator": reading, "regions": ["서울"], "sex": "계", "year": 2052},
        RATE_TODAY,
    )
    assert parsed["indicator"] == "노년부양비"
    assert parsed["grounded"] is True
    assert not parsed.get("prediction")


@pytest.mark.parametrize("hcx_year", [2025, 2027, None])
def test_direction_guess_is_prediction_whatever_year_was_read(
    seoul_region, data_years, hcx_year
) -> None:
    # 늘지 · 줄지를 짐작해 달라는 말은 미래 연도를 말해도 판단을 묻는다. 질문 이해가 연도를
    # 어떻게 적었는지('내년'을 2027로 · 마지막 해로)에 따라 갈리지 않는다
    parsed = qa.correct(
        "내년에 출생아 늘어날 것 같아?",
        {"type": "value", "indicator": "출생아 수", "regions": [], "sex": "계", "year": hcx_year},
        RATE_TODAY,
    )
    assert parsed.get("prediction") is True


def test_future_value_question_is_not_prediction(seoul_region, data_years) -> None:
    parsed = qa.correct(
        "2040년 서울 고령인구 비율은 얼마로 예상돼?",
        {"type": "value", "indicator": "고령인구 비율", "regions": ["서울"], "sex": "계"},
        RATE_TODAY,
    )
    assert not parsed.get("prediction")


def test_prediction_guide_names_projection_and_monthly_views() -> None:
    text = qa.figures._prediction_views("출생아 수")
    assert "장래인구추계의 출생아 수로 답합니다" in text and "최근 달별 출생아 수도" in text
    plain = qa.figures._prediction_views("다문화 출생아 수")
    assert "장래인구추계가 있는 지표는 추계값으로 답합니다" in plain


def test_projection_cell_comes_from_dictionary_alt_sources() -> None:
    # 코드 정의(INDICATORS)에 추계 칸이 없던 지표도 사전의 장래인구추계 출처로 추계값을 낸다
    assert indicators.projection_code("총인구", indicators.INDICATORS["총인구"]) == "10"
    assert indicators.projection_code("노년부양비", indicators.INDICATORS["노년부양비"]) == "42"
    assert indicators.projection_code("성비", indicators.INDICATORS["성비"]) == "13"
    assert indicators.projection_code("세대당 인구", indicators.INDICATORS["세대당 인구"]) is None


def test_future_dependency_ratio_suggests_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(indicators, "_data_years", lambda: (2008, 2025))
    monkeypatch.setattr(indicators, "_monthly", lambda *a: False)
    proj = {"status": "ok", "region": "서울특별시", "year": 2052, "value": 67.2}
    monkeypatch.setattr(indicators, "projection", lambda name, code, year: proj)
    monkeypatch.setattr(
        indicators, "_base", lambda name, ind, status, **kw: {"status": status, **kw}
    )
    monkeypatch.setattr(indicators, "_out_of_range_reason", lambda lo, hi, ind=None: "기간 밖")
    reg = {"kind": "시도", "region_code": "11", "region_name": "서울특별시"}
    out = indicators._check("노년부양비", indicators.INDICATORS["노년부양비"], reg, 2052, 2052)
    assert out["status"] == "out_of_range" and out["suggestion"] is proj


@pytest.mark.parametrize("reading", ["성비", "총인구"])
def test_sex_ratio_by_base_group(seoul_region, data_years, reading) -> None:
    # '여성 100명에 남성 몇 명꼴' = 성비 (여자 100명당 남자). 남녀 인구 수로 바꾸지 않는다
    parsed = qa.correct(
        "서울 여성 100명에 남성 몇 명꼴이야?",
        {"type": "value", "indicator": reading, "regions": ["서울"], "sex": "계"},
        RATE_TODAY,
    )
    assert parsed["indicator"] == "성비" and parsed["grounded"] is True


def test_changed_amount_is_a_change_over_the_word_year(
    seoul_region, data_years, monkeypatch
) -> None:
    # '지난해 외국인 몇 명이나 늘었어?': 그해의 전년 대비 변화. 외국인주민 통계에 없는 해라
    # '외국인 몇 명'을 외국인주민 수로 바꾸지 않고 질문 이해의 읽기를 둔다
    from app.services.qa import parsing

    monkeypatch.setattr(parsing, "_past_foreign_residents", lambda question, today: True)
    parsed = qa.correct(
        "지난해 외국인 몇 명이나 늘었어?",
        {"type": "value", "indicator": "등록외국인 수", "regions": [], "sex": "계"},
        RATE_TODAY,
    )
    assert parsed["indicator"] == "등록외국인 수" and parsed["type"] == "trend"
    assert (parsed["start_year"], parsed["end_year"]) == (2024, 2025)


def test_changed_without_period_is_recent_trend(seoul_region, data_years) -> None:
    parsed = qa.correct(
        "외국인 요새 많아졌어?",
        {"type": "value", "indicator": "외국인주민 수", "regions": [], "sex": "계", "year": 2025},
        RATE_TODAY,
    )
    assert parsed["type"] == "trend" and parsed.get("year") is None


def test_rank_words_win_over_a_trend_reading(seoul_region, data_years) -> None:
    # 질문 이해가 추이로 읽었어도 '제일 많이 … 시도 3곳'은 시도 순위다
    parsed = qa.correct(
        "작년에 이사 온 사람에서 떠난 사람 빼면 제일 많이 남는 시도 3곳",
        {"type": "trend", "indicator": "순이동", "regions": [], "sex": "계", "year": 2025},
        RATE_TODAY,
    )
    assert (parsed["type"], parsed["level"], parsed["top"], parsed["year"]) == (
        "rank",
        "시도",
        3,
        2025,
    )


def test_which_larger_leads_with_the_bigger_value(seoul_region, data_years) -> None:
    parsed = qa.correct(
        "작년에 출생아랑 사망자 중 어느 쪽이 더 많았어?",
        {"type": "value", "indicator": "자연증가 건수", "regions": [], "sex": "계"},
        RATE_TODAY,
    )
    assert parsed["asked"]["which_larger"] is True
    row = {"status": "ok", "unit": "명", "year": 2025, "region": "전국"}
    parts = [
        {**row, "indicator": "출생아 수", "value": 254341},
        {**row, "indicator": "사망자 수", "value": 362968},
    ]
    out = qa.figures._with_larger(qa.figures._combine(parts, by="indicator"), parsed)
    assert out["lead"] == "사망자 수가 출생아 수보다 108,627명 많습니다 (1.43배)."
    assert qa.summary(out).startswith(out["lead"])


def test_married_women_average_is_not_tfr(seoul_region, data_years) -> None:
    # 기혼 여성의 평균 출생아 수는 모든 여성 기준의 합계출산율이 아니다 (사전 not_in)
    parsed = qa.correct(
        "2010년 기혼 여성 한 명당 평균 몇 명 출산했어?",
        {"type": "value", "indicator": "합계출산율", "regions": [], "sex": "여", "year": 2010},
        RATE_TODAY,
    )
    assert parsed["indicator"] != "합계출산율" and parsed.get("unsupported") is True


def test_dictionary_misses_sex_split_or_base() -> None:
    from app.services.qa import service

    sexes = {"type": "compare", "indicator": "조사망률", "split_sex": True}
    assert service._dictionary_misses("남녀 중 사망률 어느 쪽이 높아?", sexes)
    base = {"type": "value", "indicator": "조사망률"}
    assert "100,000명당" in service._dictionary_misses("인구 10만 명당 사망자 수", base)
    assert service._dictionary_misses("남녀 중 사망률 어느 쪽이 높아?", sexes) == service.SEX_MISS
    assert service._dictionary_misses("인구 1,000명당 사망자 수", base) is None
    births = {"type": "value", "indicator": "출생아 수", "split_sex": True}
    assert service._dictionary_misses("남녀 출생아 수", births) is None  # 성별 표가 있음


def test_span_from_accepts_since() -> None:
    from app.services.language import timeref

    refs = timeref.find("1992년 이후 10년간 인천 남동구 인구 얼마나 증가했어?")
    assert [(r["kind"], r["anchor"], r["n"]) for r in refs] == [("span_from", 1992, 10)]


def test_most_remaining_is_descending_even_if_read_ascending(seoul_region, data_years) -> None:
    # 질문 이해가 낮은 순으로 읽어도 '제일 많이 남는'은 큰 순이다
    parsed = qa.correct(
        "작년에 이사 온 사람에서 떠난 사람 빼면 제일 많이 남는 시도 3곳",
        {"type": "rank", "indicator": "순이동", "regions": [], "sex": "계", "ascending": True},
        RATE_TODAY,
    )
    assert parsed["ascending"] is False


def test_tables_first_answer_of_another_indicator_is_not_used() -> None:
    from app.services.ask import ask_session

    people = {"status": "ok", "result": {"indicator": "인구 수", "value": 299863}}
    assert ask_session._other_dictionary_indicator("출생아 수", people) == "총인구"
    births = {"status": "ok", "result": {"indicator": "출생아 수", "value": 14377}}
    assert ask_session._other_dictionary_indicator("출생아 수", births) is None
    cell = {"status": "ok", "result": {"indicator": "출생(계)", "value": 14377}}
    assert ask_session._other_dictionary_indicator("출생아 수", cell) is None


def test_origin_only_movement_ranks_destinations(seoul_region, data_years) -> None:
    # '서울에서 전출한 사람들이 가장 많이 옮겨 간 시도': 전출지만 정하고 전입지를 줄 세운다
    # (시도별 전출자 수 순위가 아니다)
    parsed = qa.correct(
        "지난해 서울에서 전출한 사람들이 가장 많이 옮겨 간 시도 세 군데",
        {"type": "rank", "indicator": "순이동", "regions": ["서울"], "sex": "계"},
        RATE_TODAY,
    )
    assert parsed["movement_route"] == ["서울", None]
    assert (parsed["indicator"], parsed["type"], parsed["level"], parsed["top"]) == (
        "이동자 수",
        "rank",
        "시도",
        3,
    )


def test_movement_rank_reads_each_destination(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.qa import figures
    from app.services.table_binding import dynamic_indicator

    seoul = {"status": "ok", "kind": "시도", "region_code": "11", "display": "서울특별시"}
    monkeypatch.setattr(indicators, "resolve_region", lambda name, year=None: seoul)
    codes = {"00": "전국", "11": "서울특별시", "41": "경기도", "28": "인천광역시"}
    dims = [
        dynamic_indicator.Dim(0, "항목", {"T70": "이동자수"}),
        dynamic_indicator.Dim(1, "전출지별", codes),
        dynamic_indicator.Dim(2, "전입지별", codes),
    ]
    monkeypatch.setattr(dynamic_indicator, "schema", lambda tbl: (dims, 1, "시도"))
    moved = {"41": 276867, "28": 46570}

    def value(sp, region, year, sex):
        code = sp["sources"][0]["filters"]["c2_id"]
        return {"status": "ok", "value": moved[code], "year": 2025, "unit": "명", "tbl_id": "T"}

    monkeypatch.setattr(lookup, "value", value)
    q = {"movement_route": ["서울", None], "year": 2025, "top": 1, "asked": {}}
    out = figures._compute_movement(q, "rank", "계", None)
    assert out["ranking"] == [{"region": "경기도", "value": 276867, "rank": 1}]
    assert out["total_regions"] == 2 and out["indicator"] == "서울특별시에서 옮겨 간 이동자 수"
