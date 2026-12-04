"""대화에서 요청한 차트 보기의 해석과 표시 전환."""

import re

from app.services import charts, qa

# 순서대로 본다: '막대그래프'는 bar, 모양을 말하지 않은 '그래프로'는 chart(직전 차트의 기본 모양).
# '증감 막대 · 누적 막대'는 bar보다 먼저, '지도로 그려'는 chart보다 먼저 본다
CHART_WORDS = {
    "table": re.compile(r"표\s*로|표\s*형태|표로\s*정리|테이블"),
    "pyramid": qa.patterns.PYRAMID_WORDS,
    "stack": re.compile(
        r"(?:누적|쌓은|쌓아\s*올린)\s*(?:(?:가로|세로)\s*)?(?:막대|그래프|차트)(?:\s*그래프)?"
        r"|쌓아서?(?=\s*(?:보여|그려|볼))"
    ),
    "change": re.compile(
        r"(?:증감|늘고\s*준|변화량|증감폭)\s*(?:막대|그래프|차트)"
        r"|증감\s*으로(?=\s*(?:보여|그려|바꿔|볼))"
    ),
    "bar": re.compile(r"막대(?![하한])"),
    "line": re.compile(r"꺾은\s*선|선\s*그래프|라인|(?<![가-힣])선\s*으로"),
    "pie": re.compile(r"원\s*그래프|원형|파이|도넛"),
    "scatter": re.compile(r"산점도|산포도|스캐터"),
    "map": re.compile(r"(?<![가-힣])지도(?![가-힣])|지도\s*(?:로|에|위|상)"),
    "chart": re.compile(r"그래프|차트|시각화|그림\s*으로|그려"),
}
CHART_REQUEST = re.compile(
    r"보여|바꿔|바꾸|그려|볼래|볼\s*수|보고|줘|주세요|내놔|시각화"
    r"|(?:로|으로|그래프|차트|표|막대)\s*(?:는|은|도|요|가능)?\s*[?.!~]*$"
)
CHART_INSTEAD = re.compile(r"말고|대신|아니고|아니라")
CHART_MAX_CHARS = 40
# 차트 말을 지운 나머지가 이런 말뿐이어야 그림만 바꾸는 요청이다. 무엇이든 조건이 남으면
# ('남자만' · '상위 5개만' · '비율로' …) 변경 추출에 맡긴다 (빼는 말 목록 방식은 목록에 없는
# 조건을 버린다)
_CHART_FILLER = (
    r"그럼|그러면|그렇다면|혹시|이거|그거|이걸|그걸|이것|그것|이건|그건|지금|이번엔|이번에는"
    r"|(?:이|그|위|앞선|직전)?\s*결과|다시|한\s*번|좀|형태|모양|말고|대신|아니고|아니라"
    r"|묶음|묶은|나란한|나란히"
)
_CHART_VERB = (
    r"보여(?:줘요?|주세요|줄래요?|줄|주라|봐)?|바꿔(?:서|줘요?|주세요|줄래요?|줄|봐)?|바꿀|바꾸어"
    r"|그려(?:서|줘요?|주세요|줄래요?|줄)?|볼래요?|볼|보고|싶어요?|싶은데|봐요?"
    r"|해(?:서|줘요?|주세요|줄래요?|줄|봐)?|줘요?|주세요|줄래요?|주라"
    r"|내놔(?:요|봐)?|내\s*줘요?|내\s*주세요"
    r"|가능(?:해요?|할까요?|한가요?)?|수|있어요?|있나요|있을까요?|돼요?|되나요|될까요?|변경|전환"
)
_CHART_PARTICLE = r"으로|로|는|은|도|요|가|을|를|에|서|이"
CHART_ONLY_REST = re.compile(rf"(?:{_CHART_FILLER}|{_CHART_VERB}|{_CHART_PARTICLE}|[\s?.!~,])*")
# 모양을 정하지 않는 차트 말 ('표 말고 그래프로'의 '표'). '통계표'의 표는 아니다
CHART_NOUN = re.compile(r"(?<![가-힣])표")
CHART_NAMES = {
    "line": "꺾은선 그래프",
    "bar": "막대그래프",
    "parts": "구성비 막대그래프",
    "pie": "원그래프",
    "change": "증감 막대그래프",
    "scatter": "산점도",
    "map": "지도",
    "group": "묶음 막대그래프",
    "stack": "누적 막대그래프",
    "pyramid": "인구 피라미드",
}
CHART_CANNOT = {
    "line": "꺾은선은 연도별 추이에만 씁니다",
    "bar": "두 지표는 단위가 달라 한 막대그래프에 놓지 않습니다",
    "pie": "원그래프는 전체를 나눈 구성비에만 씁니다",
    "change": "증감 막대는 연도별 추이에만 씁니다",
    "scatter": (
        f"산점도는 여러 지역({charts.MIN_SCATTER_POINTS}곳 이상)의 두 지표를"
        " 함께 본 결과에만 씁니다"
    ),
    "map": f"지도는 시도나 시군구마다 값이 있는 결과({charts.MIN_MAP_REGIONS}곳 이상)에만 씁니다",
    "stack": "누적 막대는 지역별 · 연령대별로 남녀를 나눈 사람 수에만 씁니다",
    "pyramid": "인구 피라미드는 지역 하나의 연령대별 남녀 인구에만 씁니다",
}
# 그래프 종류를 정하는 보기 (막대 · 꺾은선 · 표는 차트 종류에 따라 이름이 달라진다)
NAMED_VIEWS = ("pie", "change", "scatter", "map", "stack", "pyramid")
# 막대로 보면 이름이 달라지는 차트 (꺾은선 → 막대, 인구 피라미드 → 남녀 묶음 막대)
BAR_OF = {"line": "bar", "pyramid": "group"}


# 순서대로 본다: '막대그래프'는 bar, 모양을 말하지 않은 '그래프로'는 chart(직전 차트의 기본 모양).
# '증감 막대 · 누적 막대'는 bar보다 먼저, '지도로 그려'는 chart보다 먼저 본다
CHART_WORDS = {
    "table": re.compile(r"표\s*로|표\s*형태|표로\s*정리|테이블"),
    "pyramid": qa.patterns.PYRAMID_WORDS,
    "stack": re.compile(
        r"(?:누적|쌓은|쌓아\s*올린)\s*(?:(?:가로|세로)\s*)?(?:막대|그래프|차트)(?:\s*그래프)?"
        r"|쌓아서?(?=\s*(?:보여|그려|볼))"
    ),
    "change": re.compile(
        r"(?:증감|늘고\s*준|변화량|증감폭)\s*(?:막대|그래프|차트)"
        r"|증감\s*으로(?=\s*(?:보여|그려|바꿔|볼))"
    ),
    "bar": re.compile(r"막대(?![하한])"),
    "line": re.compile(r"꺾은\s*선|선\s*그래프|라인|(?<![가-힣])선\s*으로"),
    "pie": re.compile(r"원\s*그래프|원형|파이|도넛"),
    "scatter": re.compile(r"산점도|산포도|스캐터"),
    "map": re.compile(r"(?<![가-힣])지도(?![가-힣])|지도\s*(?:로|에|위|상)"),
    "chart": re.compile(r"그래프|차트|시각화|그림\s*으로|그려"),
}
CHART_REQUEST = re.compile(
    r"보여|바꿔|바꾸|그려|볼래|볼\s*수|보고|줘|주세요|내놔|시각화"
    r"|(?:로|으로|그래프|차트|표|막대)\s*(?:는|은|도|요|가능)?\s*[?.!~]*$"
)
CHART_INSTEAD = re.compile(r"말고|대신|아니고|아니라")
CHART_MAX_CHARS = 40
# 차트 말을 지운 나머지가 이런 말뿐이어야 그림만 바꾸는 요청이다. 무엇이든 조건이 남으면
# ('남자만' · '상위 5개만' · '비율로' …) 변경 추출에 맡긴다 (빼는 말 목록 방식은 목록에 없는
# 조건을 버린다)
_CHART_FILLER = (
    r"그럼|그러면|그렇다면|혹시|이거|그거|이걸|그걸|이것|그것|이건|그건|지금|이번엔|이번에는"
    r"|(?:이|그|위|앞선|직전)?\s*결과|다시|한\s*번|좀|형태|모양|말고|대신|아니고|아니라"
    r"|묶음|묶은|나란한|나란히"
)
_CHART_VERB = (
    r"보여(?:줘요?|주세요|줄래요?|줄|주라|봐)?|바꿔(?:서|줘요?|주세요|줄래요?|줄|봐)?|바꿀|바꾸어"
    r"|그려(?:서|줘요?|주세요|줄래요?|줄)?|볼래요?|볼|보고|싶어요?|싶은데|봐요?"
    r"|해(?:서|줘요?|주세요|줄래요?|줄|봐)?|줘요?|주세요|줄래요?|주라"
    r"|내놔(?:요|봐)?|내\s*줘요?|내\s*주세요"
    r"|가능(?:해요?|할까요?|한가요?)?|수|있어요?|있나요|있을까요?|돼요?|되나요|될까요?|변경|전환"
)
_CHART_PARTICLE = r"으로|로|는|은|도|요|가|을|를|에|서|이"
CHART_ONLY_REST = re.compile(rf"(?:{_CHART_FILLER}|{_CHART_VERB}|{_CHART_PARTICLE}|[\s?.!~,])*")
# 모양을 정하지 않는 차트 말 ('표 말고 그래프로'의 '표'). '통계표'의 표는 아니다
CHART_NOUN = re.compile(r"(?<![가-힣])표")
CHART_NAMES = {
    "line": "꺾은선 그래프",
    "bar": "막대그래프",
    "parts": "구성비 막대그래프",
    "pie": "원그래프",
    "change": "증감 막대그래프",
    "scatter": "산점도",
    "map": "지도",
    "group": "묶음 막대그래프",
    "stack": "누적 막대그래프",
    "pyramid": "인구 피라미드",
}
CHART_CANNOT = {
    "line": "꺾은선은 연도별 추이에만 씁니다",
    "bar": "두 지표는 단위가 달라 한 막대그래프에 놓지 않습니다",
    "pie": f"원그래프는 전체를 나눈 구성비(항목 {charts.MAX_PARTS}개까지)에만 씁니다",
    "change": "증감 막대는 연도별 추이에만 씁니다",
    "scatter": (
        f"산점도는 여러 지역({charts.MIN_SCATTER_POINTS}곳 이상)의 두 지표를"
        " 함께 본 결과에만 씁니다"
    ),
    "map": f"지도는 시도나 시군구마다 값이 있는 결과({charts.MIN_MAP_REGIONS}곳 이상)에만 씁니다",
    "stack": "누적 막대는 지역별 · 연령대별로 남녀를 나눈 사람 수에만 씁니다",
    "pyramid": "인구 피라미드는 지역 하나의 연령대별 남녀 인구에만 씁니다",
}
# 그래프 종류를 정하는 보기 (막대 · 꺾은선 · 표는 차트 종류에 따라 이름이 달라진다)
NAMED_VIEWS = ("pie", "change", "scatter", "map", "stack", "pyramid")
# 막대로 보면 이름이 달라지는 차트 (꺾은선 → 막대, 인구 피라미드 → 남녀 묶음 막대)
BAR_OF = {"line": "bar", "pyramid": "group"}


def chart_request(question: str) -> str | None:
    """직전 답의 그림만 바꾸는 말이면 모양 (table · bar · line · pie · scatter · chart),
    아니면 None.
    차트 말을 지운 나머지에 요청 말 · 조사만 남아야 한다. 연도 · 지표 · 지역 · 성별 · 순위 같은
    조건이 남으면 조건 변경이라 변경 추출에 맡긴다 ('남자만 막대그래프로'를 전체 값의 막대로만
    바꿨다)"""
    q = question.strip()
    if len(q) > CHART_MAX_CHARS or not (view := chart_shape(q)):
        return None
    rest = q
    for pattern in [*CHART_WORDS.values(), CHART_NOUN]:
        rest = pattern.sub(" ", rest)
    return view if CHART_ONLY_REST.fullmatch(rest) else None


def chart_shape(question: str) -> str | None:
    """말한 차트 모양. 조건 변경과 함께 말해도 읽는다 ('남자만 막대그래프로' → bar)"""
    if not CHART_REQUEST.search(question):
        return None
    asked = CHART_INSTEAD.split(question)[-1]  # '표 말고 그래프로' → '그래프로'
    return next((view for view, pattern in CHART_WORDS.items() if pattern.search(asked)), None)


# 차트 말을 지운 뒤 홀로 남은 조사 · 모양 말 ('막대로' → '로')
CHART_LEFTOVER = re.compile(
    r"(?<!\S)(?:(?:형태|모양)\s*)?(?:으로|로)(?:는|도)?(?!\S)|(?<!\S)(?:형태|모양|말고|대신)(?!\S)"
)


def condition_part(question: str) -> str:
    """차트 말을 뺀 조건 부분 ('10개만 막대로 보여줘' → '10개만 보여줘')"""
    rest = question
    for pattern in [*CHART_WORDS.values(), CHART_NOUN]:
        rest = pattern.sub(" ", rest)
    return " ".join(CHART_LEFTOVER.sub(" ", rest).split())


SEX_VIEW_WORDS = re.compile(
    r"남녀\s*별?|(?<![구특])성별|나눠서?|나누어서?|나눈|구분해서?|따로|비교(?:해서?)?|각각|알려"
)


def only_sex_view_words(question: str) -> bool:
    """남녀로 나눠 보자는 말과 그림 말뿐인가. 다른 조건이 있으면 변경 추출에 맡긴다"""
    if not qa.SEX_SPLIT.search(question) or len(question) > CHART_MAX_CHARS:
        return False
    rest = SEX_VIEW_WORDS.sub(" ", question)
    for pattern in [*CHART_WORDS.values(), CHART_NOUN]:
        rest = pattern.sub(" ", rest)
    return bool(CHART_ONLY_REST.fullmatch(rest))


def only_splits_by_sex(question: str, state: dict) -> bool:
    """직전 답을 남녀로 나누라는 말뿐인가 ('남녀로 나눠줘' · '남녀 묶음 막대로').
    이미 나눈 답이면 아니다: 그림만 바꾸면 된다"""
    chart = (state.get("last") or {}).get("chart") or {}
    if chart.get("type") in ("group", "pyramid") or state["conditions"].get("split_sex"):
        return False
    return only_sex_view_words(question)


def redraw(
    chart: dict | None, view: str, status: str | None, split_by: str | None = None
) -> tuple[dict | None, str]:
    """직전 차트를 view 모양으로. 그 모양으로 못 그리면 그릴 수 있는 기본 모양과 이유를 준다.
    되묻지 않는다: 무엇을 원하는지(그림 바꾸기)는 분명하다.
    split_by: 직전 답이 지표별로 나눈 답이면 "indicator" (값이 여럿이라 '값이 하나라'가 아니다)"""
    if not chart:
        prefix = f"{CHART_CANNOT[view]}. " if view in NAMED_VIEWS else ""
        if status == "ok" and split_by == "indicator":
            # 지표마다 나눠 답한 값은 여럿이다 ('값이 하나라'가 아니다). 단위가 같은 지표는
            # 차트가 있다(charts._indicators): 여기는 단위나 모양(값 · 추이)이 다른 지표다
            shape = "표" if view == "table" else "그래프"
            return None, (
                f"{prefix}직전 답은 단위나 모양(값 · 추이)이 다른 지표들이라 한 {shape}로 "
                "보여 드리지 않습니다. 지표 하나를 '최근 5년 추이로'처럼 기간을 넓히거나 "
                "'서울도 같이'처럼 지역을 더하면 그래프로 보여 드립니다."
            )
        if status == "ok":
            return None, (
                f"{prefix}직전 답은 값이 하나라 그래프로 그릴 수 없습니다. "
                "'최근 5년 추이로'처럼 기간을 넓히거나 '서울도 같이'처럼 지역을 더하면 "
                "그래프로 보여 드립니다."
            )
        return None, f"{prefix}직전 답에는 그래프로 그릴 수치가 없습니다."
    shown, cannot = reshape(chart, view)
    if cannot:
        return shown, f"{cannot}. {chart_name(shown)}로 보여 드립니다."
    if view == "table":
        return shown, "표로 바꿨습니다."
    if view == "chart":
        return shown, f"{chart_name(shown)}로 보여 드립니다."
    return shown, f"{chart_name(shown)}로 바꿨습니다."


def chart_name(chart: dict) -> str:
    view = chart.get("view")
    if view in NAMED_VIEWS:
        return CHART_NAMES[view]
    if charts.crowded(chart):
        return "지역별 꺾은선 그래프"
    if view == "bar":
        return CHART_NAMES[BAR_OF.get(chart["type"], chart["type"])]
    return CHART_NAMES[chart["type"]]


def reshape(chart: dict, view: str) -> tuple[dict, str | None]:
    """차트를 view 모양으로 → (차트, 못 그린 이유). 못 그리면 그릴 수 있는 기본 모양으로 둔다"""
    kind = chart["type"]
    if view == "stack" and kind == "parts":
        view = "bar"  # 구성비 막대가 전체를 쌓아 나눈 막대다
    shown = {**chart, "view": charts.default_view(chart)}
    if view == "chart":
        return shown, None
    if charts.view_fits(chart, view):
        return {**chart, "view": view}, None
    if view == "bar" and kind == "line":
        count = len(chart["series"])
        return shown, f"{count}개 지역을 막대로 그리면 겹쳐 읽기 어렵습니다"
    return shown, CHART_CANNOT[view]


def with_asked_shape(res: dict, question: str, read: str | None) -> str | None:
    """다시 계산한 답의 차트를 질문에서 함께 말한 모양으로 ('남자만 막대그래프로') → 못 그린 이유.
    말한 모양이 '그래프 · 차트'처럼 정해지지 않았으면 변경 추출이 읽은 모양(read)을 쓴다"""
    said = chart_shape(question)
    shape = said if said not in (None, "chart") else read or said
    if not (res.get("chart") and shape):
        return None
    res["chart"], cannot = reshape(res["chart"], shape)
    return f"{cannot}. {chart_name(res['chart'])}로 보여 드립니다." if cannot else None
