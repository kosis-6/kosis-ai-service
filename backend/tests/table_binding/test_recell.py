import pytest

from app.prompts import recell as prompt
from app.services.table_binding import binding, recell
from app.services.table_binding.binding import Binding, Bound, Unbound
from app.services.table_binding.dynamic_indicator import Dim

HOUSEHOLD = [
    Dim(0, "항목", {"T1": "일반가구", "T2": "가구원 모두 65세이상", "T3": "가구원 65세이상 없음"}),
    Dim(1, "행정구역별", {"00": "전국", "38": "경상남도"}),
]
FOREIGNER = [
    Dim(0, "항목", {"T1": "인원", "T2": "구성비"}),
    Dim(1, "국가별", {"A001": "계", "A002": "태국", "A003": "중국"}),
]


@pytest.fixture(autouse=True)
def schema(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.table_binding import dynamic_indicator as di

    monkeypatch.setattr(di, "schema", lambda tbl_id: (HOUSEHOLD, 1, ""))


def _household() -> Binding:
    return Binding(
        "DT_X",
        bound=[Bound("region", "경상남도", "region", 1)],
        unbound=[
            Unbound("age", "65세 이상", "그 연령이 든 칸이 여럿"),
            Unbound("항목", "", "합계 칸이 없음 (되묻기)"),
            Unbound("topic", "고령자 가구 수", "질문의 말과 맞는 칸이 없음"),
        ],
    )


def _pick(no, how, dim=None, codes=(), broader=False):
    return {"no": no, "how": how, "dim": dim, "codes": list(codes), "broader": broader, "why": ""}


def test_cell_pick_binds_and_clears_the_dim_and_topic() -> None:
    b = _household()
    conds = recell.conditions(b, HOUSEHOLD, None)
    assert [u.cond for u in conds] == ["age", "topic"]
    raw = {"picks": [_pick(1, prompt.CELLS, 0, ["T2"]), _pick(2, prompt.NONE)]}
    fix = recell.apply(b, conds, raw, HOUSEHOLD, 1)
    assert fix is not None and fix.binding.status == binding.BOUND
    assert fix.binding.picks() == {0: ["T2"]}
    assert "가구원 모두 65세이상" in fix.notice
    plan = binding.retry_plan(fix.binding, "고령자 가구 수", {"ages": [[65, None]]})
    assert plan.forced == {0: "T2"} and plan.parsed["ages"] is None


def test_class_pick_replaces_total_and_ranks() -> None:
    b = Binding(
        "DT_Y",
        bound=[Bound("국가별", "계", "total", 1, ["A001"], ["계"])],
        unbound=[
            Unbound("class", "국적", "그 분류가 없음"),
            Unbound("항목", "", "합계 칸이 없음 (되묻기)"),
            Unbound("topic", "불법체류 외국인 수", "질문의 말과 맞는 칸이 없음"),
        ],
    )
    conds = recell.conditions(b, FOREIGNER, None)
    raw = {"picks": [_pick(1, prompt.CLASS, 1), _pick(2, prompt.CELLS, 0, ["T1"])]}
    fix = recell.apply(b, conds, raw, FOREIGNER, None)
    assert fix is not None
    assert not any(x.by == "total" for x in fix.binding.bound)
    assert {(x.by, x.dim) for x in fix.binding.bound} == {("dim", 1), ("value", 0)}


def test_class_pick_for_a_topic_word_is_the_whole_table() -> None:
    """나눠 볼 분류는 '무엇별'로 물은 분류 말(class=)뿐이다. 대상 말('인구')을 분류 전체에 이으면
    그 분류의 칸끼리 견주는 답이 된다 ('A가 B보다 많습니다'): 표 전체의 말로 본다"""
    b = Binding("DT_Z", unbound=[Unbound("topic", "인구", "질문의 말과 맞는 칸이 없음")])
    conds = recell.conditions(b, FOREIGNER, None)
    raw = {"picks": [_pick(1, prompt.CLASS, 0, broader=True)]}
    fix = recell.apply(b, conds, raw, FOREIGNER, None, "주민등록연앙인구")
    assert fix is not None and not any(x.by == "dim" for x in fix.binding.bound)
    assert binding.retry_plan(fix.binding, "2024년 3월 서울 인구", {}).multi is None
    assert "'항목'" not in (fix.notice or "")


def test_broader_cell_is_allowed_with_a_notice() -> None:
    b = Binding("DT_Z", unbound=[Unbound("item", "농업", "맞는 칸 없음")])
    conds = recell.conditions(b, FOREIGNER, None)
    raw = {"picks": [_pick(1, prompt.TABLE, broader=True)]}
    fix = recell.apply(b, conds, raw, FOREIGNER, None, "농림어업종사자 혼인")
    assert fix is not None and fix.binding.status == binding.BOUND
    assert fix.notice == (
        "질문의 '농업'은(는) 표에 따로 없어 '농림어업종사자 혼인' 기준으로 답했습니다"
    )
    # 넓은 칸으로 답한 것은 따로 남겨, 판정이 밝힌 대안으로 본다
    assert fix.broad == [("농업", "농림어업종사자 혼인")]


def test_none_unknown_code_or_clash_keeps_refusing() -> None:
    b = _household()
    conds = recell.conditions(b, HOUSEHOLD, None)
    assert recell.apply(b, conds, {"picks": [_pick(1, prompt.NONE)]}, HOUSEHOLD, 1) is None
    bad = {"picks": [_pick(1, prompt.CELLS, 0, ["T9"])]}
    assert recell.apply(b, conds, bad, HOUSEHOLD, 1) is None
    region = {"picks": [_pick(1, prompt.CELLS, 1, ["38"])]}
    assert recell.apply(b, conds, region, HOUSEHOLD, 1) is None
    clash = Binding(
        "DT_X",
        bound=[Bound("word", "일반가구", "value", 0, ["T1"], ["일반가구"])],
        unbound=[Unbound("age", "65세 이상", "그 연령이 든 칸이 여럿")],
    )
    conds = recell.conditions(clash, HOUSEHOLD, None)
    raw = {"picks": [_pick(1, prompt.CELLS, 0, ["T2"])]}
    assert recell.apply(clash, conds, raw, HOUSEHOLD, 1) is None


def test_only_blank_dim_left_asks_with_the_topic() -> None:
    b = Binding("DT_X", unbound=[Unbound("항목", "", "합계 칸이 없음 (되묻기)")])
    conds = recell.conditions(b, HOUSEHOLD, "평균나이")
    assert [(u.cond, u.value) for u in conds] == [("topic", "평균나이")]
    assert recell.conditions(b, HOUSEHOLD, None) == []


def test_ratio_plan_only_without_multi() -> None:
    b = Binding("DT_X", bound=[Bound("age", "65세 이상", "value", 0, ["T2"], ["x"])])
    assert binding.retry_plan(b, "고령 가구 비율", {"type": "ratio"}) is None
    plan = binding.retry_plan(b, "고령 가구 비율", {"type": "ratio"}, ratio_ok=True)
    assert plan is not None and plan.forced == {0: "T2"}
    many = Binding("DT_X", bound=[Bound("item", "a", "value", 0, ["T1", "T2"], ["a", "b"])])
    assert binding.retry_plan(many, "비율", {"type": "ratio"}, ratio_ok=True) is None


def test_second_item_on_same_dim_joins_for_comparison() -> None:
    b = Binding(
        "DT_X",
        bound=[Bound("item", "지하철", "value", 0, ["T1"], ["일반가구"])],
        unbound=[Unbound("item", "시내버스", "맞는 칸 없음")],
    )
    conds = recell.conditions(b, HOUSEHOLD, None)
    raw = {"picks": [_pick(1, prompt.CELLS, 0, ["T2"], broader=True)]}
    fix = recell.apply(b, conds, raw, HOUSEHOLD, 1)
    assert fix is not None and fix.binding.picks() == {0: ["T1", "T2"]}
    assert "기준으로 답했습니다" in fix.notice
    plan = binding.retry_plan(fix.binding, "시내버스랑 지하철 차이", {})
    assert plan.multi is not None and plan.multi[1] == ["T1", "T2"]


def test_broader_cell_clashing_with_chosen_cell_reads_as_table_scope() -> None:
    b = Binding(
        "DT_X",
        bound=[Bound("word", "외국인 아내", "value", 0, ["T3"], ["가구원 65세이상 없음"])],
        unbound=[Unbound("item", "농업", "맞는 칸 없음")],
    )
    conds = recell.conditions(b, HOUSEHOLD, None)
    raw = {"picks": [_pick(1, prompt.CELLS, 0, ["T1"], broader=True)]}
    fix = recell.apply(b, conds, raw, HOUSEHOLD, 1)
    assert fix is not None and fix.binding.picks() == {0: ["T3"]}
    assert fix.notice == "질문의 '농업'은(는) 표에 따로 없어 '일반가구' 기준으로 답했습니다"
    exact = {"picks": [_pick(1, prompt.CELLS, 0, ["T1"])]}
    assert recell.apply(b, conds, exact, HOUSEHOLD, 1) is None


def test_class_pick_with_rank_words_ranks() -> None:
    b = Binding("DT_X", bound=[Bound("class", "국적", "dim", 0, note="항목")])
    plan = binding.retry_plan(b, "불법체류 외국인 국적 1, 2, 3위 알려줘", {"type": "value"})
    assert plan.multi[2] == "rank"
    plan = binding.retry_plan(b, "국적별로 보여줘", {"type": "value"})
    assert plan.multi[2] == "list"  # 11/30 S-40: 비교 말이 없으면 목록 (가장 큰 칸 vs 작은 칸 아님)
    plan = binding.retry_plan(b, "국적별 차이 보여줘", {"type": "value"})
    assert plan.multi[2] == "compare"


def test_class_split_made_by_binding_is_not_a_single_value_refusal() -> None:
    from app.services.table_binding import dynamic_indicator as di

    slots = {"conditions": {"classes": ["국적"]}, "cells_by_binding": True}
    plan = di.Plan(pick={0: "T1"}, multi=(1, ["A002", "A003"], "rank"))
    assert di.uncovered(slots, plan, FOREIGNER, {"type": "value"}, None, "국적 1, 2, 3위") is None
    plain = {"conditions": {"classes": ["국적"]}}
    why = di.uncovered(plain, plan, FOREIGNER, {"type": "value"}, None, "국적 1, 2, 3위")
    assert why == "나눠 보기(국적별)는 값 하나로 답할 수 없음"


PET = [
    Dim(
        0,
        "항목",
        {
            "T20": "반려동물보유가구-계",
            "T31": "단일-개",
            "T32": "단일-고양이",
            "T40": "복합-개+고양이",
        },
    ),
    Dim(1, "행정구역별", {"00": "전국"}),
]


@pytest.mark.parametrize("topic_first", [False, True])
def test_topic_cell_clashing_with_item_cells_is_dropped(topic_first: bool) -> None:
    """'강아지나 고양이 키우는 집': item 둘이 같은 분류에서 칸을 정하면, 같이 온 topic 칸
    ('반려동물보유가구-계')은 버리고 item 칸으로 잇는다 (전에는 topic 이 부딪혀 다 버려졌다)"""
    conds = [
        Unbound("item", "강아지", "맞는 칸 없음"),
        Unbound("item", "고양이", "맞는 칸 없음"),
        Unbound("topic", "반려동물 양육 가구 수", "질문의 말과 맞는 칸이 없음"),
    ]
    b = Binding("DT_X", unbound=list(conds))
    picks = [
        _pick(1, prompt.CELLS, 0, ["T31", "T40"]),
        _pick(2, prompt.CELLS, 0, ["T32", "T40"]),
        _pick(3, prompt.CELLS, 0, ["T20"]),
    ]
    if topic_first:
        picks = picks[::-1]
    fix = recell.apply(b, conds, {"picks": picks}, PET, 1)
    assert fix is not None and fix.binding.status == binding.BOUND
    assert sorted(fix.binding.picks()[0]) == ["T31", "T32", "T40"]


def test_topic_yields_to_item_cells_bound_by_their_words() -> None:
    """item(강아지 · 고양이)이 글자로 이미 칸을 정했고 topic 만 뜻으로 이으려 하면, topic 칸
    ('반려동물보유가구-계')은 버리고 item 칸 그대로 잇는다 (전에는 recell 이 이은 item 만 봐서
    부딪혀 다 버려졌다)"""
    topic = Unbound("topic", "반려동물 양육 가구 수", "질문의 말과 맞는 칸이 없음")
    words = [
        Bound("item", "강아지", "value", 0, ["T31", "T40"], ["단일-개", "복합-개+고양이"]),
        Bound("item", "고양이", "value", 0, ["T32", "T40"], ["단일-고양이", "복합-개+고양이"]),
    ]
    b = Binding("DT_X", bound=list(words), unbound=[topic])
    fix = recell.apply(b, [topic], {"picks": [_pick(1, prompt.CELLS, 0, ["T20"])]}, PET, 1)
    assert fix is not None and fix.binding.status == binding.BOUND
    assert [x.codes for x in fix.binding.bound] == [["T31", "T40"], ["T32", "T40"]]


def test_topic_yields_when_one_item_is_bound_by_words_and_one_by_meaning() -> None:
    topic = Unbound("topic", "반려동물 양육 가구 수", "질문의 말과 맞는 칸이 없음")
    cat = Unbound("item", "고양이", "맞는 칸 없음")
    dog = Bound("item", "강아지", "value", 0, ["T31"], ["단일-개"])
    b = Binding("DT_X", bound=[dog], unbound=[cat, topic])
    picks = [_pick(2, prompt.CELLS, 0, ["T20"]), _pick(1, prompt.CELLS, 0, ["T32", "T40"])]
    fix = recell.apply(b, [cat, topic], {"picks": picks}, PET, 1)
    assert fix is not None and fix.binding.status == binding.BOUND
    assert sorted(fix.binding.picks()[0]) == ["T31", "T32", "T40"]


def test_broader_answer_is_a_disclosed_change_for_the_judge() -> None:
    """넓은 칸(조정 이혼 → 재판이혼)으로 답하고 밝힌 답을 판정이 '조건이 빠짐'으로 걸어도 다시
    계산하지 않는다. 표시가 없는 답은 지금처럼 다시 본다"""
    from app.services.ask import ask_session
    from app.services.table_binding import dynamic_indicator as di

    res = {"status": "ok", "result": {"value": 19978}}
    marked = di._mark_broader(res, [("조정 이혼", "재판이혼")])
    assert marked["result"]["broader"] == [{"asked": "조정 이혼", "cell": "재판이혼"}]
    verdict = {"verdict": "retry", "reason": "조건이 빠짐"}
    assert ask_session._disclosed_change(marked, verdict)
    plain = {"status": "ok", "result": {"value": 19978}}
    assert not ask_session._disclosed_change(plain, verdict)
    assert di._mark_broader({"status": "missing_data"}, [("a", "b")]) == {"status": "missing_data"}


def test_duration_band_swap_is_a_disclosed_change_for_the_judge() -> None:
    """기간 구간을 가장 가까운 칸으로 바꾸고 밝힌 답('7년 6개월' → '7년')을 판정이 '조건이 빠짐'으로
    걸어도 다시 계산하지 않는다 (다시 계산이 '집계되지 않는 값'으로 맞는 답을 덮었다)"""
    from app.services.ask import ask_session

    swapped = {
        "status": "ok",
        "result": {"changed_condition": {"name": "구간", "from": "7년 6개월"}},
    }
    assert ask_session._disclosed_change(swapped, {"verdict": "retry", "reason": "조건이 빠짐"})
    assert not ask_session._disclosed_change(swapped, {"verdict": "retry", "reason": "기간이 다름"})


def test_region_change_named_in_a_shape_verdict_is_disclosed() -> None:
    """판정이 이름표를 '형태가 다름'으로 붙였어도 바꾼 지역(충청북도)을 짚었으면 밝힌 대안이다.
    바꾼 값을 짚지 않은 '형태가 다름'은 지금처럼 다시 본다"""
    from app.services.ask import ask_session

    cc = {"name": "지역", "from": "충청북도 청주시", "to": "충청북도"}
    res = {"status": "ok", "result": {"changed_condition": cc}}
    named = {"reason": "형태가 다름", "missing": "청주시의 값을 물었으나 충청북도 전체 값으로 답함"}
    assert ask_session._disclosed_change(res, named)
    other = {"reason": "형태가 다름", "missing": "순위를 물었으나 값 하나로 답함"}
    assert not ask_session._disclosed_change(res, other)
