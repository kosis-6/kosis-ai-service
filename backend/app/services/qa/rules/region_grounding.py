"""질문에서 지역 목록, 행정구역 단위, 지역 묶음을 찾는다."""

import re

from app.services.qa.patterns import (
    BY_REGION,
    PERIOD_KINDS,
    PREV_YEAR,
    REGION_GROUPS,
    SINCE,
    SPAN,
    SUM_WORDS,
)
from app.services.retrieval import slots
from app.services.statistics import indicators

WHOLE_PERIOD = re.compile(r"추이|흐름|추세|매년|해마다|연도별|년도별")


def _region_years(question, parsed):
    years = {int(y) for y in slots.YEAR.findall(question)} | slots.short_years(question)
    years.update(ref["year"] for ref in parsed.get("time_refs") or [] if "year" in ref)
    if PREV_YEAR.search(question) and len(years) <= 1:
        year = next(iter(years), None)
        if year is None:
            year = indicators._data_years()[1]
        years.update((year - 1, year))
    return sorted(years)


def _read_region_list(question, parsed, fix):
    """해석한 연도와 질문에 나온 지역을 바탕으로 지역별 조회 유형을 정한다."""
    kind = parsed.get("type")
    if kind not in ("value", "compare", "trend", "rank") or not BY_REGION.search(question):
        return False
    if kind == "rank" and parsed.get("target"):
        return False

    named = indicators.find_regions(question)
    scope_ok = len(named) <= 1 and (
        all(indicators.resolve_region(n).get("kind") == "시도" for n in named)
        or _district_scope(question, named)
    )
    years = _region_years(question, parsed)
    whole_period = WHOLE_PERIOD.search(question) or (
        SINCE.search(question) and not SPAN.search(question)
    )
    if len(years) == 2 and scope_ok and not whole_period:
        fix("type", "rank", "지역별 두 해 비교")
        parsed["rank_by"] = "increase"
        parsed["change_from"] = years[0]
        fix("year", years[1], "두 해 중 나중 해")
        parsed["start_year"] = parsed["end_year"] = None
        _region_list(question, parsed, fix, named)
        return True
    if (
        whole_period
        or len(years) > 1
        or any(
            "start" in ref or ref["kind"] in PERIOD_KINDS for ref in parsed.get("time_refs") or []
        )
    ):
        return False
    if kind == "value" or (kind == "compare" and scope_ok):
        fix("type", "rank", "지역별 목록")
    elif kind != "rank" or not (
        parsed.get("regions") or parsed.get("sido") or parsed.get("within")
    ):
        return False
    _region_list(question, parsed, fix, named)
    if years and parsed.get("year") != years[0]:
        fix("year", years[0], "지역별 목록의 연도")
    return False


BY_DISTRICT = re.compile(r"(?<![시군])구\s*(?:별|마다)")


def _district_scope(question, named):
    """질문에 나온 시가 일반구를 두고 있고 구별로 물었으면 그 시를 돌려준다."""
    if not BY_DISTRICT.search(question):
        return None
    for name in named:
        if indicators.districts(name):
            return indicators.resolve_region(name)["display"]
    return None


def _region_list(question, parsed, fix, named=None):
    named = indicators.find_regions(question) if named is None else named
    level = "시도" if re.search(r"시도\s*(별|마다)", question) else "시군구"
    if parsed.get("level") != level:
        fix("level", level, "지역별 목록")
    city = _district_scope(question, named) if level == "시군구" else None
    sido = None
    if level == "시군구" and not city:
        sido = next((n for n in named if indicators.resolve_region(n).get("kind") == "시도"), None)
    if parsed.get("within") != city:
        fix("within", city, "시 안의 구별 목록")
    if parsed.get("sido") != sido:
        fix("sido", sido, "지역별 목록의 범위")
    if parsed.get("regions"):
        fix("regions", [], "지역별 목록")
    if re.search(r"(별|마다)", question) and parsed.get("top"):
        fix("top", None, "지역별 목록은 전체")


GROUP_TAIL = re.compile(r"(?:의|에서|에|은|는|이|가|로|으로|도|만|지역|인구)?(?![가-힣])")


def _group_in(word, question):
    if not word.endswith((" 외", " 밖")):
        return word in question
    return any(GROUP_TAIL.match(question, m.end()) for m in re.finditer(re.escape(word), question))


# 개수를 붙여 부르는 묶음 ('7개 광역시'): 개수를 떼고 같은 이름의 '○○ 전체' 묶음으로 읽는다
COUNTED_GROUP = re.compile(r"\d+\s*(?:개|대)\s*([가-힣]+?)(?=[와과랑및의은는이가을를에도만,·\s]|$)")


def region_group(question):
    """질문의 지역 묶음 → (질문 속 묶음 말, 지역들). 없으면 None"""
    for word, members in REGION_GROUPS.items():
        if _group_in(word, question):
            return word, members
    for m in COUNTED_GROUP.finditer(question):
        if (whole := f"{m[1]} 전체") in REGION_GROUPS:
            return m[0], REGION_GROUPS[whole]
    if METROS_BY.search(question):
        # '광역시별 인구': 광역시 6곳 ('시별'로 읽어 첫 광역시의 구 · 군 순위가 되지 않게)
        return "광역시", REGION_GROUPS["광역시 전체"]
    return None


METROS_BY = re.compile(r"광역시\s*(?:별|마다)")


# 묶음과 그 안의 지역을 나란히 든 말 ('서울과 수도권', '수도권 대비 서울')
SIDE_BY_SIDE = r"\s*(?:와|과|랑|이랑|하고|및|대비|vs\.?|,|·)\s*"


# 묶음을 풀어 한 곳씩 보려는 말
EACH_MEMBER = re.compile(r"각각|각\s*지역|따로|하나씩|한\s*곳씩")


def said_groups(question):
    """질문이 말한 지역 묶음들 [(묶음 말, 지역들)], 말한 순서로. 긴 이름에 든 짧은 이름은 뺀다
    ('비수도권' 안의 '수도권')"""
    spans = [
        (m.start(), m.end(), word, members)
        for word, members in REGION_GROUPS.items()
        for m in re.finditer(re.escape(word), question)
        if not word.endswith((" 외", " 밖")) or GROUP_TAIL.match(question, m.end())
    ]
    whole = [
        s
        for s in spans
        if not any(o[0] <= s[0] and s[1] <= o[1] and o[1] - o[0] > s[1] - s[0] for o in spans)
    ]
    return list({word: (word, members) for _, _, word, members in sorted(whole)}.values())


def side_by_side(question):
    """나란히 견줄 덩어리들 [{"label", "members"}]: 묶음이 둘 이상이거나('수도권과 영남권'),
    묶음과 그 안의 지역을 함께 들었다('서울과 수도권'). 아니면 빈 목록"""
    said = said_groups(question)
    if not said or any(_city_list(word) for word, _ in said):
        return []
    rest = question
    for word, _ in said:
        rest = rest.replace(word, " ")
    inside = {
        indicators.resolve_region(m).get("region_code") for _, members in said for m in members
    }
    named = []
    for name in indicators.find_regions(rest):
        reg = indicators.resolve_region(name)
        if reg["status"] != "ok" or reg.get("kind") == "전국":
            continue
        if reg["region_code"] not in inside or any(
            re.search(rf"{a}{SIDE_BY_SIDE}{b}", question)
            for word, _ in said
            for a, b in ((re.escape(name), re.escape(word)), (re.escape(word), re.escape(name)))
        ):
            named.append(name)
    if len(said) < 2 and not any(
        indicators.resolve_region(n)["region_code"] in inside for n in named
    ):
        return []  # 묶음 하나와 그 밖의 지역은 _group_against_others
    groups = [{"label": word.removesuffix(" 인구"), "members": list(m)} for word, m in said]
    return sorted(
        [*groups, *({"label": n, "members": [n]} for n in named)],
        key=lambda g: question.find(g["label"]),
    )


def _by_group_members(question):
    """'○○별'이 묶음 지역의 단위와 같은가 ('영남권 시도별', '수도권 지역별', '강남3구 구별',
    '광역시별'). 그러면 지역별 목록(전국)이 아니라 묶음 지역끼리 비교. 시도 묶음을 시군구로
    나누는 말('수도권 시군구별')은 아직 계산 길이 없어 여기서 다루지 않는다"""
    if not (group := region_group(question)):
        return False
    if METROS_BY.search(question):
        return True
    if not (m := BY_REGION.search(question)) or not m[1]:
        return False
    kinds = {indicators.resolve_region(r).get("kind") for r in group[1]}
    unit = m[1]
    if kinds == {"시도"}:
        return unit in ("시도", "지역", "시")
    if kinds == {"시군구"}:
        return unit in ("구", "시", "시군", "시군구", "지역")
    return False


# 묶음 앞에 지역을 나란히 든 말 ('서울과 6대 광역시', '서울, 6대 광역시')
JOINED_BEFORE = re.compile(r"^\s*(?:와|과|랑|이랑|하고|및|,|·)\s*$")


def _with_named_regions(question, word, members):
    """묶음 말 밖에서 따로 말한 지역을 묶음에 더한다 ('5대 광역시와 세종' → 5대 광역시 + 세종).
    → (묶음 이름, 지역들). 더한 지역이 있으면 이름은 질문의 그 말('수도권과 강원')이라
    답이 '수도권은 … 강원 기준'처럼 강원을 수도권에 넣지 않는다"""
    at = question.find(word)
    rest = question.replace(word, " ")
    resolved = [(m, indicators.resolve_region(m)) for m in members]
    have = {r.get("region_code") for _, r in resolved}
    parents = {r.get("sido_code") for _, r in resolved if r.get("sido_code")}
    named = []
    for name in indicators.find_regions(rest):
        reg = indicators.resolve_region(name)
        if reg["status"] == "ok" and reg["region_code"] not in have:
            named.append((name, reg))
    # 묶음을 함께 꾸밀 수 있는 상위 시도들 ('경기·경남 특례시'의 경기 · 경남)
    siblings = [n for n, r in named if r.get("kind") == "시도" and r["region_code"] in parents]
    qualifying: set = set()
    added: list[str] = []
    start, end = at, at + len(word)
    for name, reg in named:
        if reg["region_code"] in have:
            continue
        if reg.get("kind") == "전국" and not indicators.NATIONAL_WORDS.search(question):
            # '서울 전체인구와 강남3구'의 '전체'는 전국의 별칭으로 잡히지만 전국을 든 말이 아니다.
            # '전국 · 우리나라'를 말했을 때만 더한다
            continue
        i = question.find(name)
        if name in siblings and _qualifies(question, i, name, at, siblings):
            # 묶음을 꾸미는 상위 시도 ('서울 강남3구', '경기 특례시'): 더하지 않고 그 시도 안의
            # 묶음 지역만 남긴다. 꾸미는 시도가 여럿이면 모두의 지역을 남긴다 ('경기·경남 특례시')
            qualifying.add(reg["region_code"])
            start = min(start, i) if i >= 0 else start
            continue
        have.add(reg["region_code"])
        added.append(name)
        if 0 <= i < at and JOINED_BEFORE.match(question[i + len(name) : at]):
            # '서울과 6대 광역시': 앞에 나란히 든 지역도 이름에 넣는다
            # ('6대 광역시는 서울 … 기준'처럼 서울이 광역시로 보이지 않게)
            start = min(start, i)
        if (i := question.find(name, at)) >= 0:
            end = max(end, i + len(name))
    kept = [m for m, r in resolved if r.get("sido_code") in qualifying] if qualifying else members
    out = [*kept, *added]
    if out == list(members):
        return word, out
    label = question[start:end] if start >= 0 else ""
    return (label if len(label) < len(word) + 12 else word), out


# 상위 시도가 묶음을 꾸미는 말 ('서울 강남3구', '서울의 · 서울 안의 · 서울 내 강남3구'):
# 시도 바로 뒤에 묶음 말이 오고 사이에 이 말만 있을 때. 그 밖의 말이 끼면
# ('서울 전체 인구와 강남3구', '서울 인구 중 강남3구') 서울을 따로 든 것이라 더한다
# (비교 · 비율의 한쪽)
QUALIFIER_TAIL = r"\s*(?:의|안|안의|내|내의|속|속의|에서|에\s*있는)?\s*$"


QUALIFIER_GAP = re.compile(rf"^{QUALIFIER_TAIL}")


# 묶음을 함께 꾸미는 시도들 사이의 말 ('경기·경남 특례시', '경기와 경남 특례시')
SIBLING_JOINER = r"\s*(?:와|과|랑|이랑|하고|및|,|·|ㆍ|/)\s*"


def _qualifies(question, i, name, at, siblings=()):
    """상위 시도 name(질문 위치 i)이 묶음 말(위치 at)을 꾸미나.
    시도가 앞에 있고 사이가 QUALIFIER_GAP 일 때. 사이에 묶음을 함께 꾸미는 다른 상위 시도만
    나란히 있어도 꾸민다 ('경기·경남 특례시'의 경기). '경기와 특례시'처럼 시도와 묶음을 나란히
    든 말은 꾸미는 말이 아니다 (경기도 전체를 따로 든 것)"""
    if i < 0 or at < 0 or i > at:
        return False
    gap = question[i + len(name) : at]
    others = [re.escape(s) for s in siblings if s != name]
    if not others:
        return bool(QUALIFIER_GAP.match(gap))
    chain = rf"^(?:{SIBLING_JOINER}(?:{'|'.join(others)}))*{QUALIFIER_TAIL}"
    return bool(re.match(chain, gap))


# 도시 목록 묶음: '이 도시들'이라는 뜻이라 다른 지역과 함께 물으면 한 곳씩 본다.
# 여기 없는 묶음(권역 · 서울 구 묶음)은 한 덩어리라 합계로 세운다. '7개 광역시'처럼 개수를 붙인
# 말(COUNTED_GROUP)도 도시 목록
CITY_LIST_GROUPS = frozenset(
    {
        "5대 광역시",
        "6대 광역시",
        "지방 광역시",
        "지방광역시",
        "광역시 전체",
        "모든 광역시",
        "광역시 모두",
        "특례시",
        "9개 도",
        "9개도",
    }
)


def _city_list(word):
    return word in CITY_LIST_GROUPS or bool(COUNTED_GROUP.fullmatch(word))


def _group_against_others(parsed, members, regions, label, kind, fix, question=""):
    """묶음과 묶음 밖에서 따로 든 지역을 함께 물은 비교 · 추이 · 비율.
    비교: 묶음을 합계 하나로 세워 따로 든 지역과 견준다 ('서울 전체 인구와 강남3구 인구 비교' →
    강남3구 합계 vs 서울). 이 표시가 없으면 묶음을 풀어 한 곳씩 견줘 판정이 '합산해야 함'으로
    막는다. 비율: '서울 인구 중 강남3구 비율'처럼 따로 든 지역이 묶음의 상위 시도 하나이면
    묶음 합계 ÷ 그 시도.
    → 바뀐 유형"""
    inside = [r for r in regions if r in members]
    others = [r for r in regions if r not in members]
    if not inside or not others:
        return kind
    city_list = _city_list(label)
    if kind == "value" and not SUM_WORDS.search(question):
        # '수도권과 강원 인구': 합을 묻지 않았으면 묶음 합계와 그 지역을 따로 답한다.
        # '수도권과 강원 인구의 합'처럼 합을 물으면 지금처럼 모두 더한 값 하나.
        # 도시 목록('5대 광역시와 세종')은 한 곳씩
        why = "한 곳씩" if city_list else f"'{label}' 합계와 따로 든 지역"
        fix("type", "compare", f"묶음과 다른 지역을 함께 물음 ({why})")
        kind = "compare"
    if city_list:
        return kind  # 한 곳씩 비교 (묶음 합계를 세우지 않음 · 비율로 바꾸지 않음)
    if kind in ("compare", "trend"):
        parsed["groups"] = [
            {"label": label, "members": inside},
            *({"label": r, "members": [r]} for r in others),
        ]
        return kind
    return kind
