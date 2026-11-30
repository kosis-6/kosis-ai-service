import pytest

from app.services import qa


def first_group(q):
    return next((w for w in qa.REGION_GROUPS if qa._group_in(w, q)), None)


@pytest.mark.parametrize(
    "q, group, n",
    [
        ("영남 지역 인구", "영남", 5),
        ("영남 인구", "영남", 5),
        ("호남 지역 인구", "호남", 3),
        ("충청 지역 인구", "충청 지역", 4),
        ("충청지역 인구", "충청지역", 4),
        ("마용성 인구", "마용성", 3),
        ("노도강 인구", "노도강", 3),
        ("금관구 인구", "금관구", 3),
        ("지방 광역시 인구", "지방 광역시", 5),
        ("특례시 인구", "특례시", 5),
        ("영남권 인구", "영남권", 5),
        ("호남권 인구", "호남권", 3),
        ("충청권 인구", "충청권", 4),
        ("광역시 전체 인구", "광역시 전체", 6),
    ],
)
def test_region_groups_2(q, group, n):
    assert first_group(q) == group, q
    assert len(qa.REGION_GROUPS[group]) == n, q


def test_regional_metros_exclude_incheon():
    assert "인천" not in qa.REGION_GROUPS["지방 광역시"]


@pytest.mark.parametrize(
    "q, area",
    [
        ("운정 인구", "운정"),
        ("다산 인구", "다산"),
        ("별내 인구", "별내"),
        ("미사 인구", "미사"),
        ("평촌 인구", "평촌"),
        ("산본 인구", "산본"),
        ("부천 중동 인구", "중동"),
        ("여의도 인구", "여의도"),
        ("센텀 인구", "센텀"),
        ("서면 인구", "서면"),
        ("둔산 인구", "둔산"),
        ("1기 신도시 인구", "1기 신도시"),
        ("일산 인구", "일산"),
        ("잠실에서 사는 사람", "잠실"),
        ("분당 인구", "분당"),
    ],
)
def test_sub_areas_2(q, area):
    sub = qa.find_sub_area(q)
    assert sub is not None, q
    assert sub[0] == area, q


@pytest.mark.parametrize(
    "q",
    [
        "일산화탄소 중독 사망자",
        "미사일 발사",
        "서울 다산 가정 몇 가구야",
        "서면으로 신청한 사람 수",
        "중동 출신 외국인 몇 명이야",
        "1분당 출생아 수",
        "분당구 인구",
    ],
)
def test_not_sub_area(q):
    assert qa.find_sub_area(q) is None, q


@pytest.mark.parametrize(
    "q",
    [
        "부울경 인구",
        "특례시 인구",
        "마용성 인구",
        "강남 3구 인구",
        "지방 광역시 인구",
        "영남 인구",
        "운정 인구",
    ],
)
def test_group_name_is_not_population_modifier(q):
    assert qa.population_modifier(q) is None, q


@pytest.mark.needs_data
def test_population_modifier_still_works():
    assert qa.population_modifier("통학 인구") is not None


METROS_6 = ["부산", "대구", "인천", "광주광역시", "대전", "울산"]


def group_regions(q):
    return qa._with_named_regions(q, *qa.region_group(q))[1]


@pytest.mark.needs_data  # 따로 말한 지역을 resolve_region으로 확인한다
@pytest.mark.parametrize(
    ("q", "members"),
    [
        # 11/27 차트 점검: '7개 광역시와 세종'을 묶음으로 못 읽어 지역 확인 실패
        ("7개 광역시와 세종의 출생아 수 추이", [*METROS_6, "세종"]),
        ("6개 광역시 인구", METROS_6),
        ("6대 광역시와 세종 인구", [*METROS_6, "세종"]),
        # PR 리뷰: '5대 광역시와 세종'에 울산이 끼어 7곳이 됐다 (5대 광역시 + 세종 = 6곳)
        ("5대 광역시와 세종 인구 비교", [*qa.REGION_GROUPS["5대 광역시"], "세종"]),
        ("지방 광역시와 세종 인구", [*qa.REGION_GROUPS["지방 광역시"], "세종"]),
        # 세종만이 아니라 묶음 밖에서 따로 말한 지역은 모두 더한다
        ("수도권과 강원 인구", [*qa.REGION_GROUPS["수도권"], "강원"]),
        ("영남과 제주 인구 비교", [*qa.REGION_GROUPS["영남"], "제주"]),
        # 묶음에 이미 든 지역은 두 번 넣지 않는다
        ("수도권과 서울 인구", qa.REGION_GROUPS["수도권"]),
        ("5대 광역시 인구", qa.REGION_GROUPS["5대 광역시"]),
    ],
)
def test_group_and_named_regions(q, members):
    assert group_regions(q) == members


GANGNAM3 = qa.REGION_GROUPS["강남3구"]
SPECIAL = list(qa.REGION_GROUPS["특례시"])
GYEONGGI_SPECIAL = [m for m in SPECIAL if m.startswith("경기")]


@pytest.mark.needs_data  # 상위 시도인지 resolve_region 의 sido_code 로 본다
@pytest.mark.parametrize(
    ("q", "members", "label"),
    [
        # 11/28 PR 검토: 묶음을 꾸미는 상위 시도를 따로 더해 서울 전체 + 세 구를 합했다
        ("서울 강남3구 인구", GANGNAM3, "강남3구"),
        ("서울 안의 강남3구 인구", GANGNAM3, "강남3구"),
        ("서울의 강남3구 인구", GANGNAM3, "강남3구"),
        ("서울 내 강남3구 인구", GANGNAM3, "강남3구"),
        # 상위 시도가 묶음 일부만 품으면 그 시도 안의 것만 남긴다
        ("경기 특례시 인구", GYEONGGI_SPECIAL, "경기 특례시"),
        # 사이에 다른 말이 끼면 시도를 따로 든 것 (비교 · 비율의 한쪽)
        ("서울과 강남3구 인구 비교", [*GANGNAM3, "서울"], "서울과 강남3구"),
        ("서울 인구 중 강남3구 인구 비율", [*GANGNAM3, "서울"], "강남3구"),
        # '전체'는 전국의 별칭이지만 전국을 든 말이 아니다
        ("서울 전체인구와 강남 3구인구를 비교해줘", [*GANGNAM3, "서울"], "강남 3구"),
        # 꾸미는 시도가 둘이면 두 시도의 특례시를 모두 남긴다 (순서와 상관없이)
        ("경기·경남 특례시 인구", SPECIAL, "특례시"),
        ("경남·경기 특례시 인구", SPECIAL, "특례시"),
        ("경기, 경남 특례시 인구", SPECIAL, "특례시"),
        ("경기와 경남 특례시 인구 비교", SPECIAL, "특례시"),
        ("경기 및 경남의 특례시 인구", SPECIAL, "특례시"),
        # 시도와 묶음을 나란히 든 말은 꾸밈이 아니다 (경기도 전체를 따로 더함)
        ("경기와 특례시 인구 비교", [*SPECIAL, "경기"], "경기와 특례시"),
    ],
)
def test_parent_province_qualifies_the_group(q, members, label):
    got_label, got = qa._with_named_regions(q, *qa.region_group(q))
    assert got == members
    assert got_label == label


def test_qualifier_gap():
    assert qa._qualifies("서울 강남3구", 0, "서울", 3)
    assert qa._qualifies("서울의 강남3구", 0, "서울", 3)
    assert qa._qualifies("서울 안의 강남3구", 0, "서울", 6)
    assert not qa._qualifies("서울과 강남3구", 0, "서울", 3)
    assert not qa._qualifies("서울 인구 중 강남3구", 0, "서울", 8)
    assert not qa._qualifies("강남3구와 서울", 5, "서울", 0)  # 시도가 뒤에 오면 꾸밈이 아님
    # 함께 꾸미는 다른 시도만 사이에 있으면 꾸민다 ('경기·경남 특례시'의 경기)
    assert qa._qualifies("경기·경남 특례시", 0, "경기", 6, ["경기", "경남"])
    assert qa._qualifies("경기와 경남 특례시", 0, "경기", 7, ["경기", "경남"])
    assert not qa._qualifies("경기와 특례시", 0, "경기", 4, ["경기"])
    assert not qa._qualifies("경기 인구와 경남 특례시", 0, "경기", 10, ["경기", "경남"])


def test_counted_words_without_a_group_are_not_groups():
    assert qa.region_group("17개 시도 인구") is None
    assert qa.region_group("부산광역시 인구") is None


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("q", "label"),
    [
        # 더한 지역이 있으면 묶음 이름도 질문의 말로 ('수도권은 … 강원 기준'이라 하지 않게)
        ("수도권과 강원 인구 비교", "수도권과 강원"),
        ("5대 광역시와 세종 인구 비교", "5대 광역시와 세종"),
        ("7개 광역시와 세종의 출생아 수 추이", "7개 광역시와 세종"),
        ("수도권과 서울 인구", "수도권"),
        ("5대 광역시 인구", "5대 광역시"),
    ],
)
def test_group_label_names_the_added_regions(q, label):
    assert qa._with_named_regions(q, *qa.region_group(q))[0] == label


# ---------------------------------------------------------------- 묶음 합계 vs 지역 (11/28)


def _fix_log():
    log = []

    def fix(key, value, why):
        log.append((key, value, why))

    return log, fix


@pytest.mark.needs_data
def test_compare_marks_group_against_named_region():
    parsed = {"type": "compare"}
    log, fix = _fix_log()
    kind = qa._group_against_others(
        parsed, GANGNAM3, [*GANGNAM3, "서울"], "강남3구", "compare", fix
    )
    assert kind == "compare"
    assert parsed["group_split"] == {"members": GANGNAM3, "label": "강남3구"}


@pytest.mark.needs_data
def test_share_of_parent_province_becomes_group_sum_over_province():
    parsed = {"type": "composition", "unsupported": True}
    log, fix = _fix_log()
    kind = qa._group_against_others(
        parsed, GANGNAM3, [*GANGNAM3, "서울"], "강남3구", "composition", fix
    )
    assert kind == "value" and parsed["share_base"] == "서울"
    assert ("regions", GANGNAM3, "'서울' 중 '강남3구'의 비율") in log
    assert "unsupported" not in parsed


@pytest.mark.needs_data
def test_share_needs_the_parent_province():
    """'부산 중 강남3구'는 상위 시도가 아니라 비율로 바꾸지 않는다"""
    parsed = {"type": "composition"}
    log, fix = _fix_log()
    kind = qa._group_against_others(
        parsed, GANGNAM3, [*GANGNAM3, "부산"], "강남3구", "composition", fix
    )
    assert kind == "composition" and "share_base" not in parsed


@pytest.mark.needs_data
def test_group_vs_sums_members_into_one_value():
    result = {
        "status": "ok",
        "kind": "count",
        "unit": "명",
        "values": [
            {"region": "서울특별시", "value": 9000},
            {"region": "서울특별시 송파구", "value": 600},
            {"region": "서울특별시 강남구", "value": 500},
            {"region": "서울특별시 서초구", "value": 400},
        ],
        "notes": [],
    }
    q = {"group_split": {"members": GANGNAM3, "label": "강남3구"}}
    out = qa._group_vs(result, q)
    assert out["values"] == [
        {"region": "서울특별시", "value": 9000},
        {"region": "강남3구", "value": 1500},
    ]
    assert out["highest"] == "서울특별시" and out["lowest"] == "강남3구" and out["gap"] == 7500
    assert out["ratio"]["value"] == 6.0
    assert out["notes"][0].startswith("강남3구: ") and out["notes"][0].endswith("의 합계")


def test_group_vs_leaves_rates_alone():
    """비율 지표(%)는 더할 수 없어 그대로"""
    result = {"status": "ok", "kind": "ratio", "unit": "%", "values": [{"region": "a", "value": 1}]}
    q = {"group_split": {"members": GANGNAM3, "label": "강남3구"}}
    assert qa._group_vs(result, q) is result


def test_share_in_divides_by_the_base_region():
    result = {"status": "ok", "value": 1500}
    out = qa._share_in(
        result,
        {"share_base": "서울"},
        lambda b: {"status": "ok", "value": 9000, "region": "서울특별시"},
    )
    assert out["share"] == {"base": "서울특별시", "base_value": 9000, "value": 16.67}


def test_city_list_groups():
    assert qa._city_list("5대 광역시") and qa._city_list("특례시") and qa._city_list("9개 도")
    assert qa._city_list("7개 광역시")  # 개수를 붙인 말도 도시 목록
    assert (
        not qa._city_list("수도권") and not qa._city_list("강남3구") and not qa._city_list("영남권")
    )


@pytest.mark.needs_data
def test_city_list_with_named_region_is_compared_one_by_one():
    """'5대 광역시와 세종 인구': 도시 목록은 합계를 세우지 않고 한 곳씩 (11/28 세진 분류)"""
    members = qa.REGION_GROUPS["5대 광역시"]
    parsed = {"type": "value"}
    log, fix = _fix_log()
    kind = qa._group_against_others(
        parsed, members, [*members, "세종"], "5대 광역시", "value", fix, "5대 광역시와 세종 인구"
    )
    assert kind == "compare" and "group_split" not in parsed


@pytest.mark.needs_data
def test_area_group_with_named_region_is_answered_separately_unless_sum_is_asked():
    members = qa.REGION_GROUPS["수도권"]
    parsed = {"type": "value"}
    log, fix = _fix_log()
    kind = qa._group_against_others(
        parsed, members, [*members, "강원"], "수도권", "value", fix, "수도권과 강원 인구"
    )
    assert kind == "compare" and parsed["group_split"]["label"] == "수도권"
    parsed = {"type": "value"}
    kind = qa._group_against_others(
        parsed, members, [*members, "강원"], "수도권", "value", fix, "수도권과 강원 인구의 합"
    )
    assert kind == "value" and "group_split" not in parsed


def test_sum_words_cover_bare_hap():
    assert qa.SUM_WORDS.search("수도권과 강원 인구의 합")
    assert qa.SUM_WORDS.search("인구 합은 얼마")
    assert not qa.SUM_WORDS.search("수도권과 강원 인구")
    assert not qa.SUM_WORDS.search("합계출산율")


def test_seven_metros_is_asked_back():
    from app.services import question_clarify as qc

    assert qc.metro_count("7개 광역시 인구 비교")["kind"] == "metro_count"
    assert qc.metro_count("7대 광역시 출생아 수") is not None
    assert qc.metro_count("6개 광역시 인구") is None
    assert qc.metro_reply("1") == qc.METRO_WITH_SEOUL
    assert qc.metro_reply("세종 포함") == qc.METRO_WITH_SEJONG
    assert qc.metro_reply("서울이요") == qc.METRO_WITH_SEOUL
    assert qc.metro_reply("모르겠어") is None
    assert qc.merge_metros("7개 광역시 인구", qc.METRO_WITH_SEOUL) == "서울과 6대 광역시 인구"
    assert qc.merge_metros("7개 광역시 인구", qc.METRO_WITH_SEJONG) == "6대 광역시와 세종 인구"
    # 세종을 따로 말했으면 두 번 넣지 않는다
    assert (
        qc.merge_metros("7개 광역시와 세종 인구", qc.METRO_WITH_SEJONG) == "6대 광역시와 세종 인구"
    )


@pytest.mark.needs_data
def test_label_includes_region_joined_before_the_group():
    label, regions = qa._with_named_regions(
        "서울과 6대 광역시 인구", *qa.region_group("서울과 6대 광역시 인구")
    )
    assert label == "서울과 6대 광역시" and regions[-1] == "서울"


# ---------------------------------------------------------------- 묶음 안 지역별 비교 (11/28)


def test_metros_by_is_the_six_metros():
    assert qa.region_group("광역시별 인구 비교") == ("광역시", qa.REGION_GROUPS["광역시 전체"])
    assert qa.region_group("6대 광역시별 인구")[0] == "6대 광역시"


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("q", "expected"),
    [
        # 묶음 지역의 단위와 같은 '○○별'이면 묶음 지역끼리 비교
        ("2024년 영남권 시도별 고령인구 비율 비교", True),
        ("수도권 지역별 인구 비교", True),
        ("수도권 시도별 인구", True),
        ("광역시별 인구 비교", True),
        ("6대 광역시별 인구", True),
        ("강남3구 구별 인구", True),
        # 시도 묶음을 시군구로 나누는 말은 아직 다루지 않음
        ("수도권 시군구별 인구", False),
        # 묶음이 없으면 지금처럼 지역별 목록
        ("경기도 시군별 인구", False),
        ("시도별 인구", False),
    ],
)
def test_by_group_members(q, expected):
    assert qa._by_group_members(q) is expected


@pytest.mark.needs_data
def test_group_rule_applies_after_a_composition_misread() -> None:
    """질문 이해가 '영남권 시도별 인구'를 구성비로 읽어도, 구성비가 아니라고 고친 뒤 묶음 규칙을
    본다 (지역별 목록으로 가면 전국 17개 시도 순위가 된다)"""
    parsed = {
        "type": "composition",
        "indicator": "총인구",
        "regions": ["부산", "대구", "울산", "경북", "경남"],
        "year": None,
        "start_year": None,
        "end_year": None,
        "sex": "계",
        "level": None,
        "top": None,
        "ascending": False,
    }
    p = qa.correct("영남권 시도별 인구", parsed)
    assert p["type"] == "compare" and p["group"] == "영남권"
    assert len(p["regions"]) == 5 and not p.get("sido")
