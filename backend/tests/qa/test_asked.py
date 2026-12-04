"""질문 분해(services/qa/asked.py)와 대상마다 보는 사전 게이트(dict_binding.shadow_each)"""

import asyncio

import pytest

from app.services import qa
from app.services.qa import asked
from app.services.statistics import indicators
from app.services.table_binding import dict_binding


@pytest.fixture(autouse=True)
def region_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """사전 이름이 없는 대상은 구절에서 지역 말을 떼어 보는데, 지역 목록은 DB(region_aliases)에
    있다. CI는 빈 DB로 돌아서 테스트에 나오는 지역만 둔다"""
    names = ["서울특별시", "부산광역시", "서울", "부산"]
    monkeypatch.setattr(indicators, "_region_names", lambda: names)


PLAN = {
    "shared": {"region": "서울", "year": 2020},
    "indicators": [
        {"span": "출생아 수", "search": "시도별 출생아 수", "dict": "출생아 수", "scope": "in"},
        {"span": "1인 가구 수", "search": "시도별 1인 가구", "dict": "1인 가구 수", "scope": "in"},
        {"span": "난임 시술 건수", "search": "난임 시술 건수", "scope": "out"},
    ],
    "combine": {"op": "none"},
}


def test_targets_come_from_the_plan_including_out_of_scope():
    got = asked.targets(PLAN, {"indicators": ["출생아 수"]})
    assert [(t["name"], t["scope"]) for t in got][:2] == [
        ("출생아 수", "in"),
        ("1인 가구 수", "in"),
    ]
    assert got[2]["scope"] == "out" and got[2]["span"] == "난임 시술 건수"


def test_without_a_plan_the_understood_indicators_are_the_targets():
    got = asked.targets(None, {"indicators": ["출생아 수", "1인 가구 수"]})
    assert [t["name"] for t in got] == ["출생아 수", "1인 가구 수"]
    assert asked.targets(None, {"indicator": "총인구"})[0]["name"] == "총인구"


def test_match_parts_to_targets_and_report_the_ones_left():
    targets = asked.targets(PLAN, {})[:2]
    pairs, left = asked.match([{"indicator": "1인 가구 수"}], targets)
    assert pairs[0][1]["name"] == "1인 가구 수"
    assert [t["name"] for t in left] == ["출생아 수"]
    # 포함만으로는 잇지 않는다 ('다문화 출생아 수' ≠ '출생아 수')
    pairs, _ = asked.match([{"indicator": "다문화 출생아 수"}], targets)
    assert pairs[0][1] is None


def test_gate_checks_each_indicator_against_its_own_table(monkeypatch):
    """질문 전체를 첫 표(출생아 수)에 견주면 '1인 가구'가 그 표의 칸으로 읽혀 넘겼다 (11/29)"""
    seen = []

    async def fake_plan(question, call=True):
        return PLAN

    async def fake_shadow(question, parsed, result):
        seen.append((question, parsed["indicator"], result["tbl_id"]))
        return {"decision": dict_binding.KEEP, "reasons": [], "understanding": {"topic": "t"}}

    monkeypatch.setattr(asked, "plan", fake_plan)
    monkeypatch.setattr(dict_binding, "shadow", fake_shadow)
    # 대상의 말에 공통 조건을 붙이는 qa.measure_question 이 지역 이름을 통계 DB(region_aliases)에서
    # 찾는다. 통계 테이블이 없는 CI 에서 실패했다: 다른 테스트처럼 지역 찾기를 바꿔 둔다
    monkeypatch.setattr(indicators, "find_regions", lambda t: ["서울"] if "서울" in t else [])
    monkeypatch.setattr(qa.measures, "_resolve_short_region", lambda word: None)
    result = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수", "tbl_id": "DT_BIRTH"},
            {"status": "ok", "indicator": "1인 가구 수", "tbl_id": "DT_HOME"},
        ],
    }
    q = "2020년 서울 출생아 수랑 1인 가구 수 알려줘"
    rec = asyncio.run(
        dict_binding.shadow_each(q, {"indicators": ["출생아 수", "1인 가구 수"]}, result)
    )
    assert rec["decision"] == dict_binding.KEEP and rec["plan"]
    assert [(i, t) for _, i, t in seen] == [("출생아 수", "DT_BIRTH"), ("1인 가구 수", "DT_HOME")]
    assert seen[1][0] == "2020년 서울 1인 가구 수 알려줘"  # 그 대상의 말 + 공통 조건
    assert rec["out_of_scope"] == ["난임 시술 건수"] and rec["missing"] == []


def test_gate_hands_off_naming_the_indicator_that_failed(monkeypatch):
    async def no_plan(question, call=True):
        return None

    async def fake_shadow(question, parsed, result):
        bad = parsed["indicator"] == "1인 가구 수"
        return {
            "decision": dict_binding.HAND_OFF if bad else dict_binding.KEEP,
            "reasons": ["item '70세 이상': 맞는 칸 없음"] if bad else [],
        }

    monkeypatch.setattr(asked, "plan", no_plan)
    monkeypatch.setattr(dict_binding, "shadow", fake_shadow)
    result = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수", "tbl_id": "A"},
            {"status": "ok", "indicator": "1인 가구 수", "tbl_id": "B"},
        ],
    }
    rec = asyncio.run(
        dict_binding.shadow_each("q", {"indicators": ["출생아 수", "1인 가구 수"]}, result)
    )
    assert rec["decision"] == dict_binding.HAND_OFF and not rec["plan"]
    assert rec["reasons"] == ["1인 가구 수: item '70세 이상': 맞는 칸 없음"]


def _plan_with(*inds, op="none"):
    return {"shared": {}, "indicators": list(inds), "combine": {"op": op}}


def _fixed(p):
    async def fake(question, call=True):
        return p

    return fake


BIRTH = {"span": "출생아 수", "search": "시도별 출생아 수", "dict": "출생아 수", "scope": "in"}
HOME = {"span": "1인 가구 수", "search": "시도별 1인 가구", "dict": "1인 가구 수", "scope": "in"}
INCOME = {"span": "월평균 가구 소득", "search": "가구 소득", "scope": "out"}


def test_gap_finds_out_of_scope_targets_the_answer_left_out(monkeypatch):
    """'1인 가구 수랑 월평균 가구 소득': 소득을 말없이 빼고 담을 수 있는 답이 됐다 (11/29)"""
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(HOME, INCOME)))
    result = {"status": "ok", "indicator": "1인 가구 수", "value": 1}
    need = asyncio.run(asked.gap("q", {}, result))
    assert need == {"missing": [], "out": ["월평균 가구 소득"], "targets": 2}


def test_gap_counts_from_the_plan(monkeypatch):
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(BIRTH, HOME)))
    one = {"status": "ok", "indicator": "출생아 수", "value": 1}
    assert asyncio.run(asked.gap("q", {}, one))["missing"] == ["1인 가구 수"]
    both = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수"},
            {"status": "ok", "indicator": "1인가구"},
        ],
    }
    # 이름이 조금 달라도('1인가구') 사전 별칭으로 같은 지표면 빠진 것이 없다
    assert asyncio.run(asked.gap("q", {}, both))["missing"] == []


def test_gap_counts_a_sex_split_answer_as_its_indicator(monkeypatch):
    """'2025년 서울 남녀 인구': 사전이 총인구를 남 · 여로 나눠 답했다. 맨 위에 지표 이름이 없고
    구절에 성별 말이 붙었다고 빠졌다고 보면 다른 표의 엉뚱한 값을 덧붙인다"""
    sexes = {"span": "남녀 인구", "search": "서울시 성별 인구", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(sexes)))
    split = {
        "status": "ok",
        "split": [
            {"status": "ok", "indicator": "총인구", "sex": "남", "value": 4481099},
            {"status": "ok", "indicator": "총인구", "sex": "여", "value": 4818449},
        ],
    }
    assert asyncio.run(asked.gap("q", {}, split))["missing"] == []
    assert asked._without_conditions("2025년 서울 남녀 인구") == "인구"
    assert asked._without_conditions("여성 취업자 수") == "취업자 수"
    mixed = {
        "status": "ok",
        "split": [
            {"status": "ok", "indicator": "총인구"},
            {"status": "ok", "indicator": "출생아 수"},
        ],
    }
    assert asked.answered(mixed) == []  # 지표가 여럿이면 나눈 것만으로 어느 지표인지 정하지 않는다
    male = {"span": "남자 인구", "search": "서울 남자 인구", "scope": "in"}
    female = {"span": "여자 인구", "search": "서울 여자 인구", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(male, female)))
    assert asyncio.run(asked.gap("q", {}, split))["missing"] == []
    # 계획이 조건만 다른 구절을 이어 대상 하나로 적어도 그 지표다
    both = {"span": "남자 인구와 여자 인구", "search": "서울 성별 인구", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(both)))
    assert asyncio.run(asked.gap("q", {}, split))["missing"] == []
    assert asked._without_conditions("출생아 수와 사망자 수") == "출생아 수와 사망자 수"


def test_gap_counts_regions_answered_together(monkeypatch):
    """'2025년 서울 인구와 부산 인구': 사전이 두 지역을 비교 하나로 답했다. 값 하나가 대상 하나만
    채운다고 보면 '부산 인구'가 빠졌다고 다른 표 값을 덧붙인다"""
    seoul = {"span": "서울 인구", "search": "서울 인구", "scope": "in"}
    busan = {"span": "부산 인구", "search": "부산 인구", "scope": "in"}
    birth = {"span": "부산 출생아 수", "search": "부산 출생아 수", "scope": "in"}
    compare = {
        "status": "ok",
        "indicator": "총인구",
        "ranking": [{"region": "서울특별시", "value": 1}, {"region": "부산광역시", "value": 2}],
    }
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(seoul, busan)))
    assert asyncio.run(asked.gap("q", {}, compare))["missing"] == []
    # 두 지역 비교 답은 지역 값을 values 에 담는다
    two = {"status": "ok", "indicator": "총인구", "values": compare["ranking"]}
    assert asyncio.run(asked.gap("q", {}, two))["missing"] == []
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(seoul, birth)))
    assert asyncio.run(asked.gap("q", {}, compare))["missing"] == ["부산 출생아 수"]


def test_gap_counts_each_pair_as_an_answered_target(monkeypatch):
    """'2020년 서울 인구와 2025년 부산 인구': 묶음마다 나눈 답은 묶음 하나가 물은 대상 하나다.
    맨 위에 지표 이름이 없다고 둘 다 빠졌다고 보면 같은 값을 통계표로 다시 계산해 덧붙인다"""
    # 실제 계획처럼 dict 가 없고 구절에 연도 · 지역이 붙어 있다 (조건은 override · search 에)
    seoul = {"span": "2020년 서울 인구", "search": "서울시 인구 현황", "scope": "in"}
    busan = {"span": "2025년 부산 인구", "search": "부산시 인구 현황", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(seoul, busan)))
    pairs = {
        "status": "ok",
        "split_by": "pair",
        "split": [
            {"status": "ok", "indicator": "총인구", "region": "서울특별시", "year": 2020},
            {"status": "ok", "indicator": "총인구", "region": "부산광역시", "year": 2025},
        ],
    }
    assert asyncio.run(asked.gap("q", {}, pairs))["missing"] == []


def test_gap_counts_each_sex_of_a_split_answer_as_an_answered_target(monkeypatch):
    """'미혼 인구 남녀 중 어느 쪽이 많아': 계획은 남자 · 여자를 대상 둘로 세고, 답은 한 지표를
    남 · 여로 나눠 맨 위에 지표 이름이 없다. 둘 다 빠졌다고 보면 다른 표 값을 덧붙인다"""
    # 실제 계획처럼 dict 가 없고 성별은 override 에, 구절에는 성별 말이 붙어 있다
    men = {"span": "미혼 인구 남자", "scope": "in", "override": {"sex": "남"}}
    women = {"span": "미혼 인구 여자", "scope": "in", "override": {"sex": "여"}}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(men, women, op="compare")))
    assert asked.targets(_plan_with(men, women), {})[0]["name"] == "미혼 인구"
    by_sex = {
        "status": "ok",
        "split": [
            {"status": "ok", "indicator": "미혼 인구", "sex": "남", "value": 5949126},
            {"status": "ok", "indicator": "미혼 인구", "sex": "여", "value": 4308275},
        ],
    }
    assert asyncio.run(asked.gap("q", {}, by_sex))["missing"] == []


def test_gap_does_not_count_a_bare_condition_as_another_indicator(monkeypatch):
    """'시도별 남녀 비교해줘'의 '남녀'를 빠진 지표로 보면 엉뚱한 표 값을 덧붙인다"""
    both = {"span": "남녀", "search": "시도별 남녀", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(both, op="compare")))
    by_sex = {
        "status": "ok",
        "split": [
            {"status": "ok", "indicator": "총인구", "sex": sex, "ranking": [{"region": "서울"}]}
            for sex in ("남", "여")
        ],
    }
    parsed = {"term": "총인구", "indicator": "총인구"}
    assert asyncio.run(asked.gap("q", parsed, by_sex))["missing"] == []


def test_gap_one_target_one_answer_is_the_same_target(monkeypatch):
    """'수성구에 이십대 얼마나 살아?': 물은 대상 '이십대' 하나를 사전이 '20대 인구'로 답했다.
    이름이 달라도 빠졌다고 보지 않는다. 전에는 표에서 연앙인구를 또 계산해 첫 줄에 놓았다 (12/01)"""
    twenties = {"span": "이십대", "search": "시군구 연령별 인구", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(twenties)))
    one = {"status": "ok", "indicator": "20대 인구", "value": 40718}
    need = asyncio.run(asked.gap("q", {}, one))
    assert need["missing"] == [] and need["same_one"] == "이십대"
    # 둘 다 사전 지표이고 서로 다르면 같은 대상이 아니다: 지금처럼 빠진 대상으로 둔다
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(HOME)))
    other = {"status": "ok", "indicator": "출생아 수", "value": 1}
    need = asyncio.run(asked.gap("q", {}, other))
    assert need["missing"] == ["1인 가구 수"] and "same_one" not in need
    # 구절에 답에 없는 말이 있으면 다른 대상이다: '쌍태아 출생아 수'를 '출생아 수'로 답함
    twins = {"span": "쌍태아 출생아 수", "search": "다태아 출생", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(twins)))
    births = {"status": "ok", "indicator": "출생아 수", "value": 1}
    need = asyncio.run(asked.gap("q", {}, births))
    assert need["missing"] == ["쌍태아 출생아 수"] and "same_one" not in need


def test_same_target():
    assert asked.same_target("이십대", "20대 인구")
    assert asked.same_target("외국인", "외국인주민 수")
    assert asked.same_target("노인", "65세 이상 인구")
    assert not asked.same_target("쌍태아 출생아 수", "출생아 수")
    assert not asked.same_target("이십대 여성", "20대 인구")
    assert not asked.same_target("삼십대", "20대 인구")
    # 'X별'은 나눠 보는 방식이다: 연령대로 나눈 '인구 구성' 답이 '연령대별 인구 구성'을 담았다
    assert asked.same_target("연령대별 인구 구성", "인구 구성")
    assert asked.same_target("시도별 출생아 수", "출생아 수")


def test_gap_checks_the_indicator_not_the_count(monkeypatch):
    """'출생아 수 · 1인 가구 수'를 물었는데 '출생아 수 · 사망자 수'로 답했으면, 답한 수가 같아도
    1인 가구 수는 빠졌다 (전에는 답한 수만 보고 빠진 것이 없다고 했다)"""
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(BIRTH, HOME)))
    other = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수"},
            {"status": "ok", "indicator": "사망자 수"},
        ],
    }
    need = asyncio.run(asked.gap("q", {}, other))
    assert need["missing"] == ["1인 가구 수"] and need["extra"] == ["사망자 수"]


def test_gap_reads_the_target_through_the_understood_term(monkeypatch):
    """'2025년 서울 남자 인구': 계획의 구절('남자 인구')은 사전 이름이 아니지만 질문 이해가 같은
    구절을 총인구(성별 남)로 읽었다. 빠졌다고 보면 표를 다시 찾아 다른 지표를 덧붙인다"""
    male = {"span": "남자 인구", "search": "시군구별 성별 인구", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(male)))
    parsed = {"indicator": "총인구", "term": "남자 인구", "sex": "남"}
    result = {"status": "ok", "indicator": "총인구", "sex": "남", "value": 4481099}
    assert asyncio.run(asked.gap("q", parsed, result))["missing"] == []
    # 성별 말을 떼면 구절이 사전 이름이 된다 (질문 이해가 다른 구절을 읽었어도)
    other = {**parsed, "term": "인구"}
    assert asyncio.run(asked.gap("q", other, result))["missing"] == []
    # 성별 말을 떼도 다른 지표면 빠진 것이다
    marriage = {"span": "남자 혼인 건수", "search": "성별 혼인 건수", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(marriage)))
    assert asyncio.run(asked.gap("q", other, result))["missing"] == ["남자 혼인 건수"]


def test_gap_leaves_other_combines_and_no_plan_to_the_current_path(monkeypatch):
    one = {"status": "ok", "indicator": "출생아 수", "value": 1}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(BIRTH, HOME, op="ratio")))
    assert asyncio.run(asked.gap("q", {}, one)) is None
    monkeypatch.setattr(asked, "plan", _fixed(None))
    assert asyncio.run(asked.gap("q", {}, one)) is None


def test_also_asked_word_is_matched_to_an_out_of_scope_target():
    assert asked.said("난임 시술", ["난임 시술 건수"]) == "난임 시술 건수"
    assert asked.said("사망자 수", ["난임 시술 건수"]) is None
    assert asked.out_note(["난임 시술 건수"]) == (
        "'난임 시술 건수'는 인구 통계 제공 범위 밖이라 답에 넣지 않았습니다."
    )


def test_judge_sees_and_passes_the_disclosed_left_out_indicator():
    from app.services.ask import ask_session
    from app.services.review import answer_judge

    result = {"status": "ok", "indicator": "출생아 수", "value": 1, "left_out": ["난임 시술 건수"]}
    assert "함께 물었지만 뺀 지표: '난임 시술 건수'" in answer_judge.describe(result)
    res = {"result": result}
    assert ask_session._disclosed_left_out(
        res, {"reason": "조건이 빠짐", "missing": "난임 시술 건수"}
    )
    assert not ask_session._disclosed_left_out(res, {"reason": "조건이 빠짐", "missing": "성별"})


def _one(name, value, cell=None):
    return {
        "status": "ok",
        "answer": f"{name}는 {value}입니다.",
        "parsed": {"indicator": name},
        "result": {"status": "ok", "indicator": name, "value": value, "source_cell": cell or name},
    }


def _res(also=None):
    return {
        "status": "ok",
        "request_type": "new",
        "answer": "2020년 서울특별시의 출생아 수는 47,445명입니다.",
        "parsed": {"indicator": "출생아 수", "also_asked": also},
        "result": {"status": "ok", "indicator": "출생아 수", "value": 47445},
    }


def test_fill_out_of_scope_target_without_searching_tables(monkeypatch):
    """'출생아 수랑 난임 시술 건수': 범위 밖 지표를 찾느라 LLM 을 13번 불렀다 (11/29)"""
    from app.services.ask import ask_session

    searched = []

    async def gap(question, parsed, result):
        return {"missing": [], "out": ["난임 시술 건수"], "targets": 2}

    async def also(parsed, asked_q, sid, user_id, trace):
        searched.append(parsed["also_asked"])
        return None, None

    async def cards(res, asked_q):
        return None

    monkeypatch.setattr(asked, "gap", gap)
    monkeypatch.setattr(ask_session, "_also_answer", also)
    monkeypatch.setattr(ask_session, "_attach_cards", cards)
    res = _res(also="난임 시술 건수")
    assert asyncio.run(ask_session._fill_asked(res, None, "q", None))
    assert searched == []  # 표를 찾지 않았다
    assert res["answer"].endswith(
        "'난임 시술 건수'는 인구 통계 제공 범위 밖이라 답에 넣지 않았습니다."
    )
    assert res["also_missing"] == "난임 시술 건수" and res["reportable"] is False
    assert res["result"]["left_out"] == ["난임 시술 건수"]
    assert res["parsed"]["also_asked"] is None


def test_fill_missing_target_through_the_also_asked_path(monkeypatch):
    res = _res()
    placed = _fill(monkeypatch, res, ["1인 가구 수"], {"1인 가구 수": _one("1인 가구 수", 1)})
    assert [span for span, _ in placed[0]] == ["출생아 수", "1인 가구 수"]
    assert res["request_type"] == "new" and res["question"] == "q"


def test_fill_leaves_composite_answers_alone(monkeypatch):
    from app.services.ask import ask_session

    async def gap(question, parsed, result):
        raise AssertionError("복합 질문의 답은 보지 않는다")

    monkeypatch.setattr(asked, "gap", gap)
    res = _res()
    res["parsed"]["composite"] = True
    assert not asyncio.run(ask_session._fill_asked(res, None, "q", None))


def _fill(monkeypatch, res, missing, answers, extra=()):
    """빠진 대상을 채우는 길을 돌린다. 나란히 놓는 데 넘긴 (구절, 답)을 돌려준다"""
    from app.services.ask import ask_session
    from app.services.calculation import multi_indicator

    placed = []

    async def gap(question, parsed, result):
        return {"missing": missing, "out": [], "targets": 3, "extra": list(extra)}

    async def also(parsed, asked_q, sid, user_id, trace):
        return answers.get(parsed["also_asked"]), None

    async def cards(res, asked_q):
        return None

    def side_by_side(question, parsed, pairs, trace, **kw):
        placed.append(pairs)
        split = [r["result"] for _, r in pairs]
        return {
            "status": "ok",
            "answer": "나란히",
            "parsed": parsed,
            "result": {"status": "ok", "split_by": "indicator", "split": split},
            "trace": trace,
        }

    monkeypatch.setattr(asked, "gap", gap)
    monkeypatch.setattr(ask_session, "_also_answer", also)
    monkeypatch.setattr(ask_session, "_attach_cards", cards)
    monkeypatch.setattr(multi_indicator, "side_by_side", side_by_side)
    asyncio.run(ask_session._fill_asked(res, None, "q", None))
    return placed


def _split_res(*parts):
    res = _res()
    res["result"] = {
        "status": "ok",
        "split_by": "indicator",
        "split": [{**r["result"]} for r in parts],
    }
    return res


def test_fill_spreads_an_already_split_answer_instead_of_nesting_it(monkeypatch):
    """A · B · C를 물어 사전이 A · B를 지표마다 답하고 C가 빠졌다: 합친 답을 한 칸으로 넣으면
    답 안에 답이 들어간다. A · B를 펼쳐 C와 한 번에 놓는다"""
    res = _split_res(_one("출생아 수", 1), _one("사망자 수", 2))
    placed = _fill(monkeypatch, res, ["혼인 건수"], {"혼인 건수": _one("혼인 건수", 3)})
    assert len(placed) == 1
    assert [span for span, _ in placed[0]] == ["출생아 수", "사망자 수", "혼인 건수"]
    assert all("split" not in r["result"] for _, r in placed[0])
    assert [p["indicator"] for p in res["result"]["split"]] == [
        "출생아 수",
        "사망자 수",
        "혼인 건수",
    ]


def test_fill_two_missing_targets_at_once(monkeypatch):
    """빠진 대상이 둘이면 앞에서 합친 답을 다음 계산에 다시 넣지 않고 한 번에 놓는다"""
    answers = {"1인 가구 수": _one("1인 가구 수", 2), "혼인 건수": _one("혼인 건수", 3)}
    res = _res()
    res["result"]["source_cell"] = "출생아 수"
    placed = _fill(monkeypatch, res, ["1인 가구 수", "혼인 건수"], answers)
    assert len(placed) == 1
    assert [span for span, _ in placed[0]] == ["출생아 수", "1인 가구 수", "혼인 건수"]
    assert all("split" not in r["result"] for _, r in placed[0])


def test_fill_skips_a_target_that_turns_out_to_be_the_same_cell(monkeypatch):
    """이름이 달라 빠진 줄 알았는데 계산해 보니 이미 답한 칸이면 같은 지표다: 다시 놓지 않는다"""
    res = _res()
    res["result"]["source_cell"] = "출생아 수"
    placed = _fill(
        monkeypatch, res, ["태어난 아이 수"], {"태어난 아이 수": _one("출생아", 1, "출생아 수")}
    )
    assert placed == []
    assert res["result"]["indicator"] == "출생아 수" and "also_missing" not in res
    assert res["trace"]["asked_same_cell"] == ["태어난 아이 수"]


def test_fill_skips_a_target_with_the_same_value_from_another_table(monkeypatch):
    """다른 표에서 같은 숫자(같은 지역 · 연도 · 단위)가 나오면 이름만 달랐던 같은 대상이다
    ('둘째 아이 이상 출생 수' ↔ '둘째 이상 출생아 수'가 한 답에 두 번 나왔다)"""
    res = _res()
    res["result"]["source_cell"] = "출생아 수"
    same = _one("출생 아이 수", 47445, "출산순위 2아 + 3아 이상")
    placed = _fill(monkeypatch, res, ["출생 아이 수"], {"출생 아이 수": same})
    assert placed == []
    assert res["result"]["indicator"] == "출생아 수" and "also_missing" not in res
    assert res["trace"]["asked_same_value"] == ["출생 아이 수"]


def test_fill_says_which_missing_target_it_could_not_compute(monkeypatch):
    res = _res()
    placed = _fill(monkeypatch, res, ["혼인 건수"], {})
    assert placed == []
    assert "함께 물은 '혼인 건수'는" in res["answer"] and res["also_missing"] == "혼인 건수"


def test_gap_leaves_an_unknown_name_in_the_answer(monkeypatch):
    """사전에 없는 이름은 물은 지표와 같은 것일 수 있다: 묻지 않은 지표로 빼지 않는다"""
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(BIRTH, HOME)))
    other = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수"},
            {"status": "ok", "indicator": "혼자 사는 집 수"},
        ],
    }
    need = asyncio.run(asked.gap("q", {}, other))
    assert need["missing"] == ["1인 가구 수"] and "extra" not in need


def test_fill_drops_the_unasked_indicator_and_adds_the_missing_one(monkeypatch):
    """'출생아 수 · 1인 가구 수'를 물었는데 '출생아 수 · 사망자 수'로 답했다: 사망자 수는 빼고
    1인 가구 수를 채운다"""
    res = _split_res(_one("출생아 수", 1), _one("사망자 수", 2))
    answers = {"1인 가구 수": _one("1인 가구 수", 3)}
    placed = _fill(monkeypatch, res, ["1인 가구 수"], answers, extra=["사망자 수"])
    assert [span for span, _ in placed[0]] == ["출생아 수", "1인 가구 수"]
    assert res["trace"]["asked_dropped"] == ["사망자 수"]


def test_fill_drops_the_unasked_indicator_even_when_nothing_is_missing(monkeypatch):
    res = _split_res(_one("출생아 수", 1), _one("1인 가구 수", 2), _one("사망자 수", 3))
    placed = _fill(monkeypatch, res, [], {}, extra=["사망자 수"])
    assert [span for span, _ in placed[0]] == ["출생아 수", "1인 가구 수"]
    assert [p["indicator"] for p in res["result"]["split"]] == ["출생아 수", "1인 가구 수"]


def test_fill_keeps_the_answer_when_every_indicator_would_be_dropped(monkeypatch):
    res = _split_res(_one("사망자 수", 1), _one("혼인 건수", 2))
    placed = _fill(monkeypatch, res, [], {}, extra=["사망자 수", "혼인 건수"])
    assert placed == []
    assert [p["indicator"] for p in res["result"]["split"]] == ["사망자 수", "혼인 건수"]


def test_fill_leaves_an_ungrounded_dictionary_answer_to_the_table_path(monkeypatch):
    """사전 답의 지표를 확인하지 못했으면(grounded False) 채우지 않는다: 통계표로 질문 전체를 다시
    계산하는 길(_dynamic_instead)이 먼저다"""
    from app.services.ask import ask_session

    async def gap(question, parsed, result):
        raise AssertionError("확인 안 된 사전 답은 보지 않는다")

    monkeypatch.setattr(asked, "gap", gap)
    res = _res()
    res["parsed"]["grounded"] = False
    assert ask_session.ungrounded(res)
    assert not asyncio.run(ask_session._fill_asked(res, None, "q", None))


def test_fill_tells_about_targets_over_the_limit(monkeypatch):
    """빠진 대상이 한도(ASKED_FILL_MAX)보다 많으면 넘친 것은 계산하지 않고 답 끝에 알린다.
    전에는 앞의 2개만 계산하고 나머지는 말없이 빠졌다"""
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "asked_fill_max", 2)
    answers = {
        name: _one(name, i, name)
        for i, name in enumerate(["혼인 건수", "이혼 건수", "사망자 수", "전입자 수"], 1)
    }
    res = _res()
    placed = _fill(monkeypatch, res, ["혼인 건수", "이혼 건수", "사망자 수", "전입자 수"], answers)
    assert [span for span, _ in placed[0]] == [
        "출생아 수",
        "혼인 건수",
        "이혼 건수",
    ]  # 앞의 2개만 계산
    assert res["answer"].endswith(
        "※ 함께 물은 '사망자 수', '전입자 수'는 이번 답에 넣지 못했습니다 "
        "(빠진 지표는 한 번에 2개까지 계산합니다). 따로 물어봐 주세요."
    )
    assert res["also_missing"] == "사망자 수"
    assert res["trace"]["asked_over"] == ["사망자 수", "전입자 수"]


def test_fill_within_the_limit_adds_no_over_note(monkeypatch):
    res = _res()
    _fill(monkeypatch, res, ["B"], {"B": _one("B", 1)})
    assert "이번 답에 넣지 못했습니다" not in res["answer"]
    assert "asked_over" not in (res.get("trace") or {})


def test_fill_default_covers_three_asked_indicators(monkeypatch):
    """지표 3개를 물었는데 사전 답이 셋 다 놓쳐도(다른 지표로 답함) 기본 한도로 셋 다 채운다"""
    from app.core.config import Settings

    assert Settings.model_fields["asked_fill_max"].default == 3
    names = ["혼인 건수", "이혼 건수", "사망자 수"]
    res = _res()
    placed = _fill(monkeypatch, res, names, {n: _one(n, i, n) for i, n in enumerate(names, 1)})
    assert [span for span, _ in placed[0]][1:] == names
    assert "이번 답에 넣지 못했습니다" not in res["answer"]


def test_gap_counts_a_two_indicator_answer_as_its_operands(monkeypatch):
    # '등록된 외국인 중 결혼이민자 비중': 두 지표를 나눈 답에는 분자 · 분모 두 지표가 다 들었다.
    # 대상 이름이 답 이름과 달라도 빠졌다고 보고 다른 표로 다시 계산하지 않는다
    target = {"span": "등록된 외국인 중 결혼이민자", "search": "결혼이민자 비중", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(target, op="compare")))
    parsed = {"cross": {"num": "결혼이민자 수", "den": "등록외국인 수", "scale": 100}}
    result = {"status": "ok", "indicator": "등록외국인 수 중 결혼이민자 수 비율", "value": 1}
    assert asyncio.run(asked.gap("q", parsed, result))["missing"] == []


def test_gap_does_not_refill_one_unnamed_target_answered_once(monkeypatch):
    # 대상 하나('외국인 인구', 사전에 없는 이름)에 답도 하나면 같은 것을 달리 부른 것일 수 있다
    target = {"span": "외국인 인구", "search": "외국인 인구", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(target)))
    result = {"status": "ok", "indicator": "외국인주민 수", "value": 1}
    assert asyncio.run(asked.gap("q", {}, result))["missing"] == []
    # 사전 이름이 있는 다른 지표를 물었으면 지금처럼 빠진 것으로 본다
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(HOME)))
    other = {"status": "ok", "indicator": "출생아 수", "value": 1}
    assert asyncio.run(asked.gap("q", {}, other))["missing"] == ["1인 가구 수"]


def test_target_overlapping_the_answered_alias_is_not_missing(monkeypatch):
    """'30대 초반 여성 1천 명이 아기 몇 명 낳아?': 계획이 '아기 몇 명 낳아'를 대상으로 따로 세워도,
    질문에서 답한 지표(연령별 출산율)의 별칭 '여성 1천 명이 아기'와 겹치면 빠진 대상이 아니다"""
    target = {"span": "아기 몇 명 낳아", "search": "출생아 수", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(target)))
    monkeypatch.setattr(asked.indicators, "find_in_text", lambda text: [(5, 13, "연령별 출산율")])
    one = {"status": "ok", "indicator": "30~34세 연령별 출산율", "value": 73.1}
    need = asyncio.run(asked.gap("30대 초반 여성 1천 명이 아기 몇 명 낳아?", {}, one))
    assert need["missing"] == []


# ── 뜻 맞추기 (ASKED_SAME_LLM): 글자 · 사전 이름으로 못 맞춘 짝을 Gemma 에게 묻는다 ──────────


def _meaning(monkeypatch, verdicts, on=True):
    """뜻 맞추기를 켜고 Gemma 답을 정해 둔다. 물은 글을 돌려준다"""
    from app.core.config import get_settings
    from app.services.llm import prefetch

    seen = []

    async def llm(text):
        seen.append(text)
        return verdicts.pop(0) if verdicts else None

    monkeypatch.setattr(get_settings(), "asked_same_llm", on)
    monkeypatch.setattr(prefetch, "usable", lambda: True)
    monkeypatch.setattr(asked, "_same_llm", llm)
    return seen


# 규칙(same_target)이 못 잡는 짝: 구절의 말이 지표 이름 안에 없다
MOVED_IN = {"span": "이사 온 사람", "search": "지역별 이동", "scope": "in"}
MOVED_IN_ANSWER = {
    "status": "ok",
    "indicator": "전입자 수",
    "formula": "KOSIS 공표 값 (항목 총전입)",
    "region": "부산광역시",
    "year": 2025,
    "value": 1,
}


def test_gap_asks_the_meaning_when_only_the_wording_differs(monkeypatch):
    """물은 대상은 사용자의 말('이사 온 사람'), 답의 지표는 시스템 이름('전입자 수'): 글자도
    다르고 규칙도 못 잡지만 같은 것이다. 빠졌다고 보면 다른 표의 값을 한 번 더 구해 덧붙인다"""
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(MOVED_IN)))
    # 구절이 답한 지표의 별칭과 겹치는 규칙(_said_by_answer)이 먼저 맞추는 짝이다: 여기서는 그
    # 규칙을 끄고 뜻 맞추기만 본다 (규칙이 맞추는 경우는 아래 테스트)
    monkeypatch.setattr(asked, "_said_by_answer", lambda *a: False)
    seen = _meaning(monkeypatch, [{"answered": True, "why": "들어온 사람 수"}])
    parsed = {"indicator": "전입자 수", "term": "이사"}
    need = asyncio.run(asked.gap("부산으로 이사 온 사람 몇 명", parsed, MOVED_IN_ANSWER))
    assert need["missing"] == [] and "extra" not in need
    assert need["same"] == [
        {"span": "이사 온 사람", "answer": "전입자 수", "answered": True, "why": "들어온 사람 수"}
    ]
    # 지표 이름만이 아니라 답에 실린 조건(계산 · 지역 · 연도)과 질문 이해가 읽은 말을 보여 준다
    assert "물은 대상: 이사 온 사람" in seen[0] and "항목 총전입" in seen[0]
    assert "질문 이해가 읽은 말: '이사' → 전입자 수" in seen[0]


def test_gap_does_not_ask_the_meaning_when_the_rule_already_matched(monkeypatch):
    """구절이 질문에서 답한 지표의 별칭과 겹치면 규칙이 이미 맞춘 짝이다: 뜻을 묻지 않는다"""
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(MOVED_IN)))
    monkeypatch.setattr(asked.indicators, "find_in_text", lambda text: [(4, 9, "전입자 수")])
    seen = _meaning(monkeypatch, [{"answered": True, "why": "들어온 사람 수"}])
    parsed = {"indicator": "전입자 수", "term": "이사"}
    need = asyncio.run(asked.gap("부산으로 이사 온 사람 몇 명", parsed, MOVED_IN_ANSWER))
    assert need["missing"] == [] and "same" not in need
    assert seen == []


def test_gap_keeps_the_target_missing_when_the_answer_is_something_else(monkeypatch):
    """낸 답이 물은 대상보다 넓으면(전체 ↔ 그 일부) 답한 것이 아니다: 지금처럼 따로 채운다"""
    first = {"span": "첫째로 태어난 아이", "search": "출산순위별 출생", "scope": "in"}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(first)))
    _meaning(monkeypatch, [{"answered": False, "why": "전체 출생아 수"}])
    result = {"status": "ok", "indicator": "출생아 수", "value": 1}
    need = asyncio.run(asked.gap("q", {"indicator": "출생아 수"}, result))
    assert need["missing"] == ["첫째로 태어난 아이"]
    assert need["same"][0]["answered"] is False


def test_gap_does_not_ask_when_off_or_no_verdict_or_names_surely_differ(monkeypatch):
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(MOVED_IN)))
    # 끔: 묻지 않는다 (지금 동작)
    seen = _meaning(monkeypatch, [{"answered": True, "why": ""}], on=False)
    assert asyncio.run(asked.gap("q", {}, MOVED_IN_ANSWER))["missing"] == ["이사 온 사람"]
    assert seen == []
    # 판단을 못 받음: 지금처럼 빠진 것으로
    _meaning(monkeypatch, [])
    need = asyncio.run(asked.gap("q", {}, MOVED_IN_ANSWER))
    assert need["missing"] == ["이사 온 사람"] and "same" not in need
    # 계획이 사전 이름을 적었고 답도 다른 사전 지표: 뜻을 물을 것 없이 다르다
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(BIRTH, HOME)))
    seen = _meaning(monkeypatch, [{"answered": True, "why": ""}])
    other = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수"},
            {"status": "ok", "indicator": "사망자 수"},
        ],
    }
    need = asyncio.run(asked.gap("q", {}, other))
    assert need["missing"] == ["1인 가구 수"] and need["extra"] == ["사망자 수"]
    assert seen == []


def test_gap_without_gemma_keeps_the_current_matching(monkeypatch):
    from app.services.llm import prefetch

    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(MOVED_IN)))
    seen = _meaning(monkeypatch, [{"answered": True, "why": ""}])
    monkeypatch.setattr(prefetch, "usable", lambda: False)
    assert asyncio.run(asked.gap("q", {}, MOVED_IN_ANSWER))["missing"] == ["이사 온 사람"]
    assert seen == []


def test_fill_records_the_meaning_match_and_leaves_the_answer(monkeypatch):
    """뜻으로 같은 대상이면 채우지 않고 답을 그대로 둔다. 무엇을 같다고 봤는지는 기록한다"""
    from app.services.ask import ask_session

    async def gap(question, parsed, result):
        same = [{"span": "이사 온 사람", "answer": "전입자 수", "answered": True, "why": ""}]
        return {"missing": [], "out": [], "targets": 1, "same": same}

    monkeypatch.setattr(asked, "gap", gap)
    res = _res()
    before = res["answer"]
    assert not asyncio.run(ask_session._fill_asked(res, None, "q", None))
    assert res["answer"] == before and res["trace"]["asked_same"][0]["span"] == "이사 온 사람"


def test_fill_skips_a_target_that_is_the_same_value_from_another_table(monkeypatch):
    """표가 달라 다른 칸이지만 같은 지역 · 같은 해의 같은 값이다: 같은 것을 두 번 말하지 않는다"""
    res = _res()
    res["result"].update(region="서울특별시", year=2020, source_cell="출생아 수")
    again = _one("출생", 47445, "출생")
    again["result"].update(region="서울특별시", year=2020)
    placed = _fill(monkeypatch, res, ["태어난 아이"], {"태어난 아이": again})
    assert placed == []
    assert res["trace"]["asked_same_value"] == ["태어난 아이"]
    # 해가 다르면 다른 값이다: 지금처럼 나란히 놓는다
    res = _res()
    res["result"].update(region="서울특별시", year=2020, source_cell="출생아 수")
    other = _one("출생", 47445, "출생")
    other["result"].update(region="서울특별시", year=2019)
    placed = _fill(monkeypatch, res, ["태어난 아이"], {"태어난 아이": other})
    assert [span for span, _ in placed[0]] == ["출생아 수", "태어난 아이"]


def test_fill_keeps_two_dictionary_indicators_that_happen_to_have_the_same_value(monkeypatch):
    """서로 다른 사전 지표(출생아 수 · 사망자 수)는 같은 지역 · 같은 해의 숫자가 같아도 다른 값이다:
    하나를 같은 값이라고 버리지 않고 둘 다 남긴다 (#302 리뷰)"""
    res = _res()
    res["result"].update(region="서울특별시", year=2020, unit="명", source_cell="출생아 수")
    deaths = _one("사망자 수", 47445, "사망자 수")
    deaths["result"].update(region="서울특별시", year=2020, unit="명")
    placed = _fill(monkeypatch, res, ["사망자 수"], {"사망자 수": deaths})
    assert [span for span, _ in placed[0]] == ["출생아 수", "사망자 수"]
    assert "asked_same_value" not in res.get("trace", {})
    # 단위가 다르면 숫자가 같아도 다른 값이다
    res = _res()
    res["result"].update(region="서울특별시", year=2020, unit="명", source_cell="출생아 수")
    rate = _one("출생", 47445, "출생")
    rate["result"].update(region="서울특별시", year=2020, unit="건")
    placed = _fill(monkeypatch, res, ["태어난 아이"], {"태어난 아이": rate})
    assert [span for span, _ in placed[0]] == ["출생아 수", "태어난 아이"]


def test_gap_takes_a_non_boolean_verdict_as_no_verdict(monkeypatch):
    """뜻 맞추기 답의 answered 가 참 · 거짓이 아니면(글자 "false") 판단을 못 받은 것이다:
    글자를 참으로 읽어 빠진 대상을 답했다고 보지 않는다 (#302 리뷰)"""
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(MOVED_IN)))
    _meaning(monkeypatch, [{"answered": "false", "why": ""}])
    need = asyncio.run(asked.gap("q", {}, MOVED_IN_ANSWER))
    assert need["missing"] == ["이사 온 사람"] and "same" not in need
