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


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("q", "members"),
    [
        ("7개 광역시와 세종의 출생아 수 추이", [*METROS_6, "세종"]),
        ("6개 광역시 인구", METROS_6),
        ("6대 광역시와 세종 인구", [*METROS_6, "세종"]),
        ("5대 광역시와 세종 인구 비교", [*qa.REGION_GROUPS["5대 광역시"], "세종"]),
        ("지방 광역시와 세종 인구", [*qa.REGION_GROUPS["지방 광역시"], "세종"]),
        ("수도권과 강원 인구", [*qa.REGION_GROUPS["수도권"], "강원"]),
        ("영남과 제주 인구 비교", [*qa.REGION_GROUPS["영남"], "제주"]),
        ("수도권과 서울 인구", qa.REGION_GROUPS["수도권"]),
        ("5대 광역시 인구", qa.REGION_GROUPS["5대 광역시"]),
    ],
)
def test_group_and_named_regions(q, members):
    assert group_regions(q) == members


GANGNAM3 = qa.REGION_GROUPS["강남3구"]
SPECIAL = list(qa.REGION_GROUPS["특례시"])
GYEONGGI_SPECIAL = [m for m in SPECIAL if m.startswith("경기")]


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("q", "members", "label"),
    [
        ("서울 강남3구 인구", GANGNAM3, "강남3구"),
        ("서울 안의 강남3구 인구", GANGNAM3, "강남3구"),
        ("서울의 강남3구 인구", GANGNAM3, "강남3구"),
        ("서울 내 강남3구 인구", GANGNAM3, "강남3구"),
        ("경기 특례시 인구", GYEONGGI_SPECIAL, "경기 특례시"),
        ("서울과 강남3구 인구 비교", [*GANGNAM3, "서울"], "서울과 강남3구"),
        ("서울 인구 중 강남3구 인구 비율", [*GANGNAM3, "서울"], "강남3구"),
        ("서울 전체인구와 강남 3구인구를 비교해줘", [*GANGNAM3, "서울"], "강남 3구"),
        ("경기·경남 특례시 인구", SPECIAL, "특례시"),
        ("경남·경기 특례시 인구", SPECIAL, "특례시"),
        ("경기, 경남 특례시 인구", SPECIAL, "특례시"),
        ("경기와 경남 특례시 인구 비교", SPECIAL, "특례시"),
        ("경기 및 경남의 특례시 인구", SPECIAL, "특례시"),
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
    assert not qa._qualifies("강남3구와 서울", 5, "서울", 0)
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
        ("수도권과 강원 인구 비교", "수도권과 강원"),
        ("5대 광역시와 세종 인구 비교", "5대 광역시와 세종"),
        ("7개 광역시와 세종의 출생아 수 추이", "7개 광역시와 세종"),
        ("수도권과 서울 인구", "수도권"),
        ("5대 광역시 인구", "5대 광역시"),
    ],
)
def test_group_label_names_the_added_regions(q, label):
    assert qa._with_named_regions(q, *qa.region_group(q))[0] == label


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
    assert parsed["groups"] == [
        {"label": "강남3구", "members": GANGNAM3},
        {"label": "서울", "members": ["서울"]},
    ]


def test_city_list_groups():
    assert qa._city_list("5대 광역시") and qa._city_list("특례시") and qa._city_list("9개 도")
    assert qa._city_list("7개 광역시")
    assert (
        not qa._city_list("수도권") and not qa._city_list("강남3구") and not qa._city_list("영남권")
    )


@pytest.mark.needs_data
def test_city_list_with_named_region_is_compared_one_by_one():
    """도시 목록에 지역을 더해 물으면 한 곳씩 비교한다."""
    members = qa.REGION_GROUPS["5대 광역시"]
    parsed = {"type": "value"}
    log, fix = _fix_log()
    kind = qa._group_against_others(
        parsed, members, [*members, "세종"], "5대 광역시", "value", fix, "5대 광역시와 세종 인구"
    )
    assert kind == "compare" and "groups" not in parsed


@pytest.mark.needs_data
def test_area_group_with_named_region_is_answered_separately_unless_sum_is_asked():
    members = qa.REGION_GROUPS["수도권"]
    parsed = {"type": "value"}
    log, fix = _fix_log()
    kind = qa._group_against_others(
        parsed, members, [*members, "강원"], "수도권", "value", fix, "수도권과 강원 인구"
    )
    assert kind == "compare" and [g["label"] for g in parsed["groups"]] == ["수도권", "강원"]
    parsed = {"type": "value"}
    kind = qa._group_against_others(
        parsed, members, [*members, "강원"], "수도권", "value", fix, "수도권과 강원 인구의 합"
    )
    assert kind == "value" and "groups" not in parsed


def test_sum_words_cover_bare_hap():
    assert qa.SUM_WORDS.search("수도권과 강원 인구의 합")
    assert qa.SUM_WORDS.search("인구 합은 얼마")
    assert not qa.SUM_WORDS.search("수도권과 강원 인구")
    assert not qa.SUM_WORDS.search("합계출산율")


def test_seven_metros_is_asked_back():
    from app.services.ask import question_clarify as qc

    assert qc.metro_count("7개 광역시 인구 비교")["kind"] == "metro_count"
    assert qc.metro_count("7대 광역시 출생아 수") is not None
    assert qc.metro_count("6개 광역시 인구") is None
    assert qc.metro_reply("1") == qc.METRO_WITH_SEOUL
    assert qc.metro_reply("세종 포함") == qc.METRO_WITH_SEJONG
    assert qc.metro_reply("서울이요") == qc.METRO_WITH_SEOUL
    assert qc.metro_reply("모르겠어") is None
    assert qc.merge_metros("7개 광역시 인구", qc.METRO_WITH_SEOUL) == "서울과 6대 광역시 인구"
    assert qc.merge_metros("7개 광역시 인구", qc.METRO_WITH_SEJONG) == "6대 광역시와 세종 인구"
    assert (
        qc.merge_metros("7개 광역시와 세종 인구", qc.METRO_WITH_SEJONG) == "6대 광역시와 세종 인구"
    )


@pytest.mark.needs_data
def test_label_includes_region_joined_before_the_group():
    label, regions = qa._with_named_regions(
        "서울과 6대 광역시 인구", *qa.region_group("서울과 6대 광역시 인구")
    )
    assert label == "서울과 6대 광역시" and regions[-1] == "서울"


def test_metros_by_is_the_six_metros():
    assert qa.region_group("광역시별 인구 비교") == ("광역시", qa.REGION_GROUPS["광역시 전체"])
    assert qa.region_group("6대 광역시별 인구")[0] == "6대 광역시"


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("2024년 영남권 시도별 고령인구 비율 비교", True),
        ("수도권 지역별 인구 비교", True),
        ("수도권 시도별 인구", True),
        ("광역시별 인구 비교", True),
        ("6대 광역시별 인구", True),
        ("강남3구 구별 인구", True),
        ("수도권 시군구별 인구", False),
        ("경기도 시군별 인구", False),
        ("시도별 인구", False),
    ],
)
def test_by_group_members(q, expected):
    assert qa._by_group_members(q) is expected


@pytest.mark.needs_data
def test_group_rule_applies_after_a_composition_misread() -> None:
    """구성비로 잘못 읽은 것을 고친 뒤 지역 묶음 규칙을 적용한다."""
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
