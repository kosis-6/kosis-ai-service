"""시점, 기간, 순위, 추이를 읽는 표현."""

import re

from app.services.ask import ask_followup
from app.services.language import agegroup, timeref

YEAR_EXTREME = {
    "min": re.compile(r"(가장|제일)\s*(낮|적)\S*(\s+\S+){0,2}\s*해(\s|$|[?가는를]|\d)"),
    "max": re.compile(r"(가장|제일)\s*(높|많)\S*(\s+\S+){0,2}\s*해(\s|$|[?가는를]|\d)"),
}

STREAK = re.compile(r"연속")

REBOUND = re.compile(r"다시\s*(오르|늘|증가|올라)|반등")

PER_YEAR = re.compile(r"해마다|매년|연평균|1년에|한 해에")


# 재작년 · 지지난해 안의 작년 · 지난해는 아님 ('재작년보다'는 전년 대비가 아니다)
PREV_YEAR = re.compile(
    r"(?<![재지])(작년|전년|지난해)\s*(보다|대비|에 비해|(?:이랑|하고|랑|과|와)\s*비교)"
)

RATIO_ASK = re.compile(r"몇\s*배")


# 두 값 가운데 어느 것이 큰지를 묻는 말 ('출생아랑 사망자 중 어느 쪽이 더 많았어?')
WHICH_LARGER = re.compile(
    r"(?:어느\s*(?:쪽|것|게|거|편)|뭐가|무엇이|어떤\s*(?:게|것)|누가|둘\s*중)"
    r"[^?]*?(?:많|적|높|낮|크|작)"
)

LEVEL_CITY = re.compile(r"전국\s*(의\s*)?시\s*(중|가운데)|시\s*단위")

ASCENDING = re.compile(
    r"꼴찌|최하위|가장\s*(낮|적)|제일\s*(낮|적)|(?:낮은|적은|작은)\s*순|오름차순"
)


# '제일 많이 남는 시도'의 '많이'도 큰 순이다
DESCENDING = re.compile(r"(높|많)(은|게|을|이)|상위|1등|1위|top", re.I)

DECREASE = re.compile(r"낮|적은|적게|감소|줄|유출|빠져")

TOP_N = re.compile(r"(상위|하위)\s*(\d+)|(\d+)\s*(곳|개|위까지)(?!\s*\S*\s*중)")


def said_order(question: str) -> bool | None:
    """질문 말이 정한 순위 순서: 낮은 순이면 True, 높은 순이면 False, 말이 없으면 None.
    새 질문과 이어 묻기가 같은 말로 순서를 정한다 (변경 추출이 순서를 빼면 앞 순서가 남는다)"""
    if ASCENDING.search(question) or ((m := TOP_N.search(question)) and m[1] == "하위"):
        return True
    if DESCENDING.search(question) and not DECREASE.search(question):
        return False
    return None


RECENT = timeref.RECENT_N_YEARS

UNIT_SUFFIX = re.compile(r"\s*\([^()]*\)\s*$")

FEW_YEARS = r"요\s*몇\s*년|몇\s*년\s*(새|사이|동안)|근\s*몇\s*년"

LATEST = re.compile(rf"최근|최신|현재|요즘|요새|지금|{FEW_YEARS}")

THESE_DAYS = re.compile(rf"요즘|요새|{FEW_YEARS}")

LATEST_KINDS = ("value", "compare", "rank")


# 바뀐 정도를 묻는 말 (이미 바뀐 것: '늘었어' · '많아졌어' · '증가했어'). 앞으로의 일('늘어날까')은
# 예측(PREDICT)이다
CHANGED = re.compile(
    r"늘었|늘어났|늘어난|줄었|줄어들었|줄어든|증가했|증가한|감소했|감소한|"
    r"많아졌|많아진|적어졌|적어진|높아졌|높아진|낮아졌|낮아진|올랐|떨어졌"
)

CHANGE_ASK = re.compile(
    r"추이|변화|변동|흐름|증감|추세|늘|줄|증가|감소|동안|사이|년간|그래프"
    rf"|{CHANGED.pattern}"
)

SPAN = re.compile(
    r"((?:19|20)\d{2})\s*년?\s*(대비|부터|에서|이랑|랑|하고|과|와|및)\s*((?:19|20)\d{2})\s*년"
)

YEAR_NUMBER = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")

YEAR = re.compile(r"((?:19|20)\d{2})\s*년(?!대(?!비)|생)")

NOW_WORD = r"(?:최근|지금|현재|요즘)"

WITH_WORD = r"(?:과|와|이랑|랑|하고|및|vs|VS)"

YEAR_VS_NOW = re.compile(
    rf"(?:19|20)\d{{2}}\s*년?\s*{WITH_WORD}\s*{NOW_WORD}(?!\s*\d)"
    rf"|{NOW_WORD}\s*{WITH_WORD}\s*(?:19|20)\d{{2}}\s*년?"
)

YEAR_WORDS = re.compile(r"(?<![청소노중장성])년|때|당시|해(?![가-힣])")

HAE_ATTACHED = ("그", "첫", "이듬", "다음")

HAE_SPACED = (*HAE_ATTACHED, "이", "한", "같은", "어느", "몇")


def _year_word(question):
    for m in YEAR_WORDS.finditer(question):
        word, head = m.group(0), question[: m.start()]
        last = head[-1:] if head else ""
        if word == "해" and "가" <= last <= "힣" and not head.endswith(HAE_ATTACHED):
            continue
        if word == "해" and last == " " and head.rstrip().split(" ")[-1] not in HAE_SPACED:
            continue
        tail = head.rstrip()[-1:]
        if word == "때" and "가" <= tail <= "힣" and (ord(tail) - 0xAC00) % 28 == 8:
            continue
        return True
    return False


COMMON_WORD_REGIONS = frozenset({"고령", "장수", "영양", "이천", "예산", "수영"})


def _says_year(question):
    return bool(
        YEAR.search(question)
        or ask_followup.has_explicit_year(question)
        or _year_word(question)
        or timeref.resolve(question)
    )


WILL_CHANGE = r"(오를|내릴|늘|줄|늘어날|줄어들|증가할|감소할|떨어질|올라갈|내려갈|회복할|반등할)"

PREDICT = re.compile(rf"앞으로|향후|미래에?|전망|예측|예상(?!보다)|{WILL_CHANGE}\s*(까|지)")

GUESS_TAIL = re.compile(r"(?:것|거)\s*같|(?:될|할)\s*(?:거|것)\s*래")


# '반등할 것 같아?': 앞으로 바뀔지를 짐작해 달라는 말 ('반등할까'와 같다). '까 · 지'로 끝나지
# 않아도 예측 질문이다
PREDICT_GUESS = re.compile(rf"{WILL_CHANGE}\s*(?:것|거)\s*같")


# 늘지 · 줄지(방향)를 짐작해 달라는 말. 미래 연도를 말해도 값이 아니라 판단을 묻는다
# ('내년에 출생아 늘어날 것 같아?'). '2040년 인구 몇 명으로 예상돼?'는 값을 물어 장래추계로 답한다
JUDGE_CHANGE = re.compile(rf"{WILL_CHANGE}\s*(?:까|지|(?:것|거)\s*같)")

FUTURE_WORDS = re.compile(r"내년|내후년|앞으로|향후|장차|\d+\s*년\s*(?:뒤|후)")

DIRECTION_WORDS = re.compile(r"더\s|다시|계속|여전히")


def asks_guess(question: str) -> bool:
    if GUESS_TAIL.search(question):
        return True
    for i, ch in enumerate(question):
        if ch != "까" or i == 0:
            continue
        prev = question[i - 1]
        if "가" <= prev <= "힣" and (ord(prev) - 0xAC00) % 28 == 8 and prev not in "일":
            return True
    return False


RANK_ASK = re.compile(
    r"(가장|제일|꼴찌|최하위)\S*\s*(\S+\s*){0,3}?(시군구|시도|지역|곳|구|시)(는|가|은|이|를|\s|$|\?)"
    r"|(?:비중|비율)이?\s*(?:높|낮)은\s*(?:시군구|시도|지역|곳)(?:은|는|이|가|\s|$|\?)"
)

CHANGE_RANK = re.compile(
    r"(가장|제일)\s*많이\s*(줄어|줄었|감소|빠졌|늘어|늘었|증가)|(감소|증가)\s*폭이?\s*(가장|제일)?\s*(큰|많)"
)

DECREASE_WORDS = re.compile(r"줄어|줄었|감소|빠졌")

YEAR_ASKED = re.compile(r"(해|연도|년도|때)\s*(는|가|를|은|가\s*언제|$|\?)|언제")

YEAR_ARITH = re.compile(r":\s*(?:19|20)\d{2}\s*[-+]\s*\d{1,3}(?=\s*[,}])")

PERIOD_KINDS = ("recent", "span", "compare_ago", "span_from", "span_until", "until_now")


# '나라 두 곳' · '시도 세 군데': 한글 수로 말한 개수 ('한 곳씩' · '두 곳 중'은 개수가 아님).
# 하나('한 곳')는 읽지 않는다: '제일 많이 한 지역'의 '한'(했다)과 글자로는 가를 수 없어, 여러
# 곳을 물은 질문을 상위 1곳으로 줄였다 (12/01). 한 곳만 묻는 말은 질문 이해가 읽는다
_NATIVE_MANY = [w for w, n in agegroup.NATIVE_UNITS.items() if n >= 2]

NATIVE_TOP_N = re.compile(
    rf"(?<![가-힣])({'|'.join(sorted(_NATIVE_MANY, key=len, reverse=True))})\s*"
    r"(곳|군데|개|나라|지역|도시)(?![가-힣]*씩)(?!\s*\S*\s*중)"
)

MONTH_SPAN = re.compile(
    r"(?<!\d)(\d{1,2})\s*(?:월\s*(?:부터|에서(?:부터)?)|(?:월\s*)?[~\-–∼])\s*(\d{1,2})\s*월"
)

MONTH_ONE = re.compile(r"(?<![\d개])(\d{1,2})\s*월(?!\s*(?:말|별|부터|에서))")

HALF = {"상반기": (1, 6), "하반기": (7, 12)}

QUARTER = re.compile(r"([1-4])\s*분기")
