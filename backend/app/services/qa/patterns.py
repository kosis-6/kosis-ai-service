"""질문 문장에서 뜻을 읽는 데 쓰는 낱말·정규식과 작은 판별 함수."""

import re

from app.services.ask import ask_followup
from app.services.language import agegroup, timeref
from app.services.language.josa import josa, ro
from app.services.statistics import indicators

GENDER_WORDS = {"여": re.compile(r"여성|여자"), "남": re.compile(r"남성|남자")}
HOUSEHOLD_MEMBER_GENDER = re.compile(r"(?:여성|여자|남성|남자)\s*(?:이|가)\s*(?:있|없)는\s*가구")
SEX_WORD = r"(?<![구특])성별"
SEX_SPLIT = re.compile(rf"남녀|{SEX_WORD}|(남성|남자).*(여성|여자)|(여성|여자).*(남성|남자)")
SEX_TOTAL = re.compile(
    rf"(?:남녀|{SEX_WORD}|(?:남성|남자).*(?:여성|여자)|(?:여성|여자).*(?:남성|남자))"
    r"\s*(?:인구\s*)?(?:합계|전체|합산|합쳐|합치|합한|모두|통틀어)"
    rf"|{SEX_WORD}\s*(?:구분\s*없이|상관\s*없이)"
)
# 연령대별 남녀 인구 = 인구 피라미드. parsed["by"] 값
AGE_SEX = "age_sex"
PYRAMID = re.compile(r"피라미드")
PYRAMID_WORDS = re.compile(r"(?:인구\s*)?피라미드(?:\s*(?:그래프|차트))?(?:으로|로|를)?")
# 그림으로 보여 달라는 말 ('누적 막대그래프로 그려줘'). 지표 이름이 아니다
DRAW_WORDS = re.compile(
    r"(?:(?:누적|쌓은|묶음|묶은|꺾은\s*선|막대|선|원|원형|도넛|파이)\s*)*(?:그래프|차트|막대|산점도|지도)"
    r"(?:으로|로|를)?|(?<![가-힣])(?:그려|보여)\s*(?:줘요?|주세요|줄래요?)?"
)
# 인구를 나눠 보는 말 ('구별' · '연령별 성별 … 분포'). 인구를 좁히지 않는다.
# 나누는 축 없이 '인구 구조 · 분포'만 말한 것은 해당하지 않는다
PEOPLE_SPLIT = re.compile(
    r"(?<![가-힣])(?:(?:연령|나이)\s*대?|성|남녀|시군구|시도|지역|구|군)\s*별(?:로)?(?![가-힣])"
    r"|(?<![가-힣])남녀(?![가-힣])"
)
DISTRIBUTION = re.compile(r"(?<![가-힣])(?:분포|구조)(?:를|을|는|은|로)?(?![가-힣])")
BY_AGE = re.compile(r"(?:연령|나이)\s*대?\s*(?:별|마다)")
AGE_STEP = re.compile(r"(?<!\d)(5|10)\s*(?:세|살)\s*(?:단위|간격|별|씩)")
SEX_IMPLIED = re.compile(
    r"남편|신랑|아버지|아빠|부친|아들|(?<!청)소년|할아버지|남아"
    r"|아내|부인|와이프|신부|어머니|엄마|모친|딸|소녀|할머니|여아|미혼모|산모|임산부|임신부"
)
NO_REGION_TYPES = {"rank", "other", "parse_error"}

AGE_RANGE = re.compile(r"(?:만\s*)?(\d+)\s*(?:세|살)?\s*[~\-]\s*(\d+)\s*(?:세|살)")
AGE_UNDER = re.compile(r"(?:만\s*)?(\d+)\s*(?:세|살)\s*(?:미만|[이도]?\s*안\s*(?:된|되는))")
AGE_UNDER_EQ = re.compile(r"(?:만\s*)?(\d+)\s*(?:세|살)\s*이하")
AGE_SPAN = re.compile(
    r"(?:만\s*)?(\d{1,3})\s*(?:세|살)?\s*"
    r"(?:(?:에서|부터)\s*(?:만\s*)?(\d{1,3})\s*(?:세|살)|(?:와|과|하고)\s*(?:만\s*)?(\d{1,3})\s*(?:세|살)\s*사이)"
)
AGE_DECADE_SPAN = re.compile(r"(\d+)\s*대\s*(?:에서|부터)\s*(\d+)\s*대(?!\s*(광역시|도시))")
AGE_DECADE_OVER = re.compile(r"(\d+)\s*대\s*이상")
AGE_DECADE_RANGE = re.compile(r"(\d+)\s*[~\-]\s*(\d+)\s*대(?!\s*(광역시|도시))")
AGE_DECADE_PART = re.compile(r"(\d+)\s*대\s*(초반|중반|후반)")
DECADE_PART = {"초반": (0, 3), "중반": (4, 6), "후반": (7, 9)}
AGE_DECADE = re.compile(r"(\d+)\s*대(?!\s*(광역시|도시))")
REGION_GROUPS = {
    "비수도권": [
        "부산",
        "대구",
        "광주광역시",
        "대전",
        "울산",
        "세종",
        "강원",
        "충북",
        "충남",
        "전북",
        "전남",
        "경북",
        "경남",
        "제주",
    ],
    "수도권 외": [
        "부산",
        "대구",
        "광주광역시",
        "대전",
        "울산",
        "세종",
        "강원",
        "충북",
        "충남",
        "전북",
        "전남",
        "경북",
        "경남",
        "제주",
    ],
    "수도권 밖": [
        "부산",
        "대구",
        "광주광역시",
        "대전",
        "울산",
        "세종",
        "강원",
        "충북",
        "충남",
        "전북",
        "전남",
        "경북",
        "경남",
        "제주",
    ],
    "지방 인구": [
        "부산",
        "대구",
        "광주광역시",
        "대전",
        "울산",
        "세종",
        "강원",
        "충북",
        "충남",
        "전북",
        "전남",
        "경북",
        "경남",
        "제주",
    ],
    "수도권": ["서울", "인천", "경기"],
    "강남3구": ["서울 강남구", "서울 서초구", "서울 송파구"],
    "강남 3구": ["서울 강남구", "서울 서초구", "서울 송파구"],
    "강남4구": ["서울 강남구", "서울 서초구", "서울 송파구", "서울 강동구"],
    "강남 4구": ["서울 강남구", "서울 서초구", "서울 송파구", "서울 강동구"],
    "충청권": ["대전", "세종", "충북", "충남"],
    "호남권": ["광주광역시", "전북", "전남"],
    "영남권": ["부산", "대구", "울산", "경북", "경남"],
    "동남권": ["부산", "울산", "경남"],
    "부울경": ["부산", "울산", "경남"],
    "대경권": ["대구", "경북"],
    "영남": ["부산", "대구", "울산", "경북", "경남"],
    "호남": ["광주광역시", "전북", "전남"],
    "충청 지역": ["대전", "세종", "충북", "충남"],
    "충청지역": ["대전", "세종", "충북", "충남"],
    "충청도": ["충북", "충남"],
    "경상도": ["경북", "경남"],
    "전라도": ["전북", "전남"],
    "마용성": ["서울 마포구", "서울 용산구", "서울 성동구"],
    "노도강": ["서울 노원구", "서울 도봉구", "서울 강북구"],
    "금관구": ["서울 금천구", "서울 관악구", "서울 구로구"],
    "지방 광역시": ["부산", "대구", "광주광역시", "대전", "울산"],
    "지방광역시": ["부산", "대구", "광주광역시", "대전", "울산"],
    "특례시": ["경기 수원시", "경기 고양시", "경기 용인시", "경남 창원시(통합)", "경기 화성시"],
    "6대 광역시": ["부산", "대구", "인천", "광주광역시", "대전", "울산"],
    "5대 광역시": ["부산", "대구", "인천", "광주광역시", "대전"],
    "광역시 전체": ["부산", "대구", "인천", "광주광역시", "대전", "울산"],
    "모든 광역시": ["부산", "대구", "인천", "광주광역시", "대전", "울산"],
    "광역시 모두": ["부산", "대구", "인천", "광주광역시", "대전", "울산"],
    "9개 도": ["경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"],
    "9개도": ["경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"],
}
_HAP = r"합(?!계\s*출[산생])"
SUM_WORDS = re.compile(
    r"합계(?!\s*출[산생])|합친|합쳐|합하면|합치면|합산|총\s*몇|더하면|총합|총\s*인원"
    # '인구의 합' · '인구 합은'
    r"|(?<=[의\s])합(?=$|[은는이가을를도]|\s)"
    rf"|(?:모두|전부)\s*(?:몇|더|해서|{_HAP})|(?<![가-힣])다\s*(?:해서|더해|{_HAP})|통틀|누적"
)
COUNT_ASK = re.compile(r"몇\s*(명|건|가구|곳|개)|인구는|인구가|인구\s*수|수는|수가|건수")
PCT_ASK = re.compile(r"%|퍼센트|비율|비중|몇\s*프로")
# 기준 N명(가구 · 세대)마다의 값을 묻는 말: '인구 100명당' · '주민 1천 명당' · '일하는 연령 100명이
# 부양하는 노인 몇 명' · '여성 100명에 남성 몇 명꼴'. 건수가 아니라 기준에 견준 값이다.
# 1명당(평균)은 뜻이 달라 넣지 않는다
PER_BASE_NUMBER = r"(?:\d[\d,]*\d\s*(?:십|백|천|만)?|\d\s*(?:십|백|천|만)|십|백|천|만)"
PER_BASE = re.compile(rf"(?<![\d,]){PER_BASE_NUMBER}\s*(?:명|가구|세대)\s*(?:당|마다)")
PER_BASE_ASK = re.compile(rf"(?<![\d,]){PER_BASE_NUMBER}\s*명\s*(?:이(?!상|하|내)|에|중).*몇\s*명")
PER_BASE_ANY = re.compile(f"{PER_BASE.pattern}|{PER_BASE_ASK.pattern}")
# 'A에서 B가 차지하는 (몫)': 전체 가운데 부분의 비중을 묻는다
SHARE_ASK = re.compile(r"차지하")


def asks_per_base(question: str) -> bool:
    return bool(PER_BASE_ANY.search(question))


BASE_UNITS = {"십": 10, "백": 100, "천": 1000, "만": 10000}


def asked_base(question: str) -> int | None:
    """물은 기준 N ('인구 10만 명당' → 100000, '1천 명이' → 1000). 없으면 None"""
    m = PER_BASE_ANY.search(question)
    if not m:
        return None
    text = re.sub(r"[\s,]", "", re.match(PER_BASE_NUMBER, m.group().lstrip()).group())
    digits = re.match(r"\d*", text).group()
    value = int(digits) if digits else 1
    for unit in text[len(digits) :]:
        value *= BASE_UNITS[unit]
    return value


def asks_rate(question: str) -> bool:
    """건수가 아니라 비율 · 비중 · 기준 N명당 값을 묻는가"""
    return bool(PCT_ASK.search(question) or SHARE_ASK.search(question)) or asks_per_base(question)


# 한 분류로 나눈 비중을 묻는 말 ('1인 가구의 연령대별 비율'). 지역 · 연도별 비율은 값마다 따로다
SHARE_BY = re.compile(
    r"(?<![가-힣])(?!\S*(?:시도|시군구|시군|지역|행정구역|읍면동|연도|년도|해|구|월)\s*별)"
    r"(?P<axis>[가-힣]+(?:\s[가-힣]+)?)\s*별[^?]*?(?:구성|비중|비율|%|퍼센트|프로)"
)
COMPOSITION_WORDS = re.compile(r"구성|비중|비율|%|퍼센트|나누면|몇\s*프로")
BY_REGION = re.compile(r"(구|시군구|시군|시도|지역|시)\s*(별|마다)|\d+\s*개\s*(구|시군구)\s*중")
BOTH_ENDS = re.compile(
    r"(높|많)\S*\s*\S*\s*(랑|와|과|하고)\s*.*(낮|적)|(낮|적)\S*\s*\S*\s*(랑|와|과|하고)\s*.*(높|많)"
)
NATIONAL_NAMES = {"우리나라", "한국", "국내", "대한민국"}
SUB_AREAS = {
    "송도": "인천 연수구",
    "청라": "인천 서구",
    "영종": "인천 중구",
    "판교": "경기 성남시 분당구",
    "분당": "경기 성남시 분당구",
    "일산": "경기 고양시",
    "동탄": "경기 화성시",
    "광교": "경기 수원시 영통구",
    "위례": "경기 성남시 수정구, 하남시, 서울 송파구",
    "마곡": "서울 강서구",
    "목동": "서울 양천구",
    "잠실": "서울 송파구",
    "1기 신도시": "경기 성남시 분당구, 고양시 일산동구·일산서구, 안양시 동안구, 군포시, 부천시",
    "운정": "경기 파주시",
    "다산": "경기 남양주시",
    "별내": "경기 남양주시",
    "미사": "경기 하남시",
    "평촌": "경기 안양시 동안구",
    "산본": "경기 군포시",
    "중동": "경기 부천시",
    "여의도": "서울 영등포구",
    "센텀": "부산 해운대구",
    "서면": "부산 부산진구",
    "둔산": "대전 서구",
}
SUB_AREA_NOT = {
    "일산": ("화",),
    "미사": ("일",),
    "다산": ("가정", "가구", "모", "장려", "정책", "여성"),
    "서면": ("으로", "신청", "동의", "제출", "조사"),
    "중동": ("출신", "국가", "국적", "사람", "전쟁", "지역"),
}


def find_sub_area(question):
    for area, sigungu in SUB_AREAS.items():
        tail = "|".join(["[구시군]", *map(re.escape, SUB_AREA_NOT.get(area, ()))])
        if re.search(r"(?<!\d)" + re.escape(area) + r"(?!\s*(?:" + tail + r"))", question):
            return area, sigungu
    return None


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
REGISTERED_POPULATION = re.compile(r"주민\s*등록")
SURVEY_ASK = [
    (
        "장래인구추계",
        re.compile(r"장래\s*인구\s*추계|장래\s*추계|추계\s*인구|추계\s*(?:값|치|기준|자료|로)"),
    ),
    (
        "인구총조사",
        re.compile(
            r"인구\s*(?:주택\s*)?총조사|총조사|센서스|외국인\s*(?:까지\s*)?(?:포함|합쳐|넣어|더해)"
        ),
    ),
]
BIRTH_HOW_MANY = re.compile(
    r"(?:애|아이|아기|애기)(?:들)?(?:을|를)?\s*(?:얼마나|몇\s*명(?:씩)?|많이|적게)\s*(?:을|를)?"
    r"\s*(?:안\s*)?낳"
    r"|출산(?:을)?\s*(?:얼마나|많이)"
)
BIRTH_TOPIC = ("저출산", "저출생", "출산", "출생", "출산율", "출생률")
TFR_MEANING = indicators.spec("합계출산율")["definition"]
BIRTH_PAIR_NOTE = (
    f"{TFR_MEANING}. '얼마나 낳는지'는 합계출산율로 답하고, "
    "그해 태어난 아이 수(출생아 수)를 함께 보여 드립니다"
)
BIRTH_PER_WOMAN = re.compile(r"한\s*명(?:이|당)|평생")
BIRTH_CLEAR = re.compile(r"한\s*명(?:이|당)|평생|태어|낳았|낳은")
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


SINCE = re.compile(r"((?:19|20)\d{2})\s*년\s*(이후|이래|부터)(?!.*까지)")
UNTIL = re.compile(r"((?:19|20)\d{2})\s*년\s*까지")
NATIONWIDE = re.compile(
    r"전국|우리\s*나라|대한민국|한국\s*(?:전체|의|은|는|인구|사람)"
    r"|국내(?!\s*(?:이동|인구\s*이동|출생(?!\s*아)"
    r"|에서\s*(?:태어난|출생한)\s*(?:다문화\s*가구\s*)?자녀))"
)
# 까닭을 묻는 '원인'. '사망 원인'은 사망원인별 통계의 이름이다
CAUSE = r"(?<!사망)(?<!사망\s)(?<!사망의\s)원인"
WHY_WORDS = re.compile(rf"왜|이유|{CAUSE}|때문|탓|효과|영향")
CAUSAL = re.compile(rf"효과가?\s*(있|없|컸)|효과적|{CAUSE}|왜\s|영향을?\s*(줬|주|미쳤|끼쳤)")
UNSUPPORTED_MEASURE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:kg|킬로그램|킬로|키로|그램)|\d+(?:\.\d+)?\s*(?:cm|센티)|"
    r"\d+\s*년\s*반|\d+\s*개월|(?:결혼|혼인|동거|거주|근속|재직)\s*기간|체중|몸무게|키가|"
    r"임신\s*(?:기간|주수|\d+\s*주)|\d+\s*주\s*(?:차|에서|부터|\s*~|\s*사이|\s*만에|\s*미만|\s*이상)"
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
BIRTHS_PER_WOMAN = re.compile(
    r"(?:여자|여성|엄마|가임\s*여성)?\s*(?:한|1)\s*명\s*(?:당|이|이서|마다)|평균|평생|일생|몇\s*명\s*씩"
)
PER_WOMAN_BIRTH = re.compile(r"(낳|출산)")
BABIES_BORN = re.compile(r"(?:아이|아기|애|신생아)\S*\s*몇\s*명\S*\s*(?:\S+\s*){0,2}낳")
BARE_FOREIGNER = re.compile(
    r"(?<![가-힣])외국인(?!\s*(?:주민|아내|남편|며느리|사위|배우자|근로자|노동자|유학생|관광객|과의|와의|과|와\s|등록|비율|비중))"
)
NOT_BARE_FOREIGNER = re.compile(
    r"불법\s*체류|체류|등록|결혼|혼인|이민|귀화|유학|근로|국적|아내|남편|이혼|출생|다문화|비율|비중"
    r"|퍼센트|%|프로|입국|출국|들어왔|들어온|나갔|인구\s*조사|총조사|중에?\s*외국인"
)
INDICATOR_PATTERNS = [
    (re.compile(r"(아이|아기|신생아)\S*\s*(\S+\s*){0,3}태어"), "출생아 수"),
    (re.compile(r"결혼(을|한)?\s*(\S+\s*){0,2}(많이|적게)"), "혼인 건수"),
    (
        re.compile(
            r"(태어|출생)\S*\s*(\S+\s*){0,4}?(돌아가|사망|죽)"
            r"|(돌아가|사망|죽)\S*\s*(\S+\s*){0,4}?(태어|출생)"
        ),
        "자연증가 건수",
    ),
    (
        re.compile(
            r"(일할|일하는|생산\s*가능|생산\s*연령)\s*(나이\s*)?(인구|사람)\S*\s*"
            r"(?:(?:100|백)\s*명\s*)?당\s*(노인|어르신|고령)"
        ),
        "노년부양비",
    ),
    (
        re.compile(
            r"(노인|어르신|고령)\S*\s*(\S+\s*){0,2}부양"
            r"|(젊은|일할|일하는|생산\s*가능|생산\s*연령)\s*(나이\s*)?(인구|사람)?\S*\s*"
            r"(\S+\s*){0,3}?(노인|어르신|고령)\S*\s*(부양|부담)"
        ),
        "노년부양비",
    ),
    (re.compile(r"(아이|어린이|유소년|아동)\S*\s*(\S+\s*){0,2}부양"), "유소년부양비"),
    (
        re.compile(
            r"(노인|어르신|고령\S*)\s*(수|인구)?\s*(가|이)\s*(아이|어린이|유소년|애)\S*\s*"
            r"(수|인구)?\s*의\s*몇\s*배"
            r"|(아이|어린이|유소년|애)\S*\s*보다\s*(노인|어르신|고령\S*)\S*\s*(\S+\s*){0,2}몇\s*배"
        ),
        "노령화지수",
    ),
    (
        re.compile(r"(나이|연령)\s*순\S*\s*(줄|세우|정렬).*(가운데|중간)|(가운데|중간)\s*나이"),
        "중위연령",
    ),
    (re.compile(r"인구\s*(에\s*비해|대비|당)\S*\s*.*(태어|출생)"), "조출생률"),
    (re.compile(r"(이사\s*온|들어온|전입)\S*.*(떠난|나간|전출)\S*.*(빼|뺀|차감)"), "순이동"),
    (
        re.compile(r"(어르신|노인|고령자|노령)\S*\s*(인구\s*)?(몇\s*)?(비율|비중|%|퍼센트|프로)"),
        "고령인구 비율",
    ),
]
BIRTH_SEX_RATIO = "출생성비"
REVERSE_BIRTH_SEX_RATIO = "남아 100명당 여아 수"
BIRTH_RATIO_OPPOSITE = {
    BIRTH_SEX_RATIO: REVERSE_BIRTH_SEX_RATIO,
    REVERSE_BIRTH_SEX_RATIO: BIRTH_SEX_RATIO,
}
BIRTH_SEX_RATIO_WORDS = re.compile(r"(?:태어|출생|신생아|아기|아이)\S*\s*(?:\S+\s*){0,2}성비")
MALE_BIRTH_WORDS = r"남아|남자|아들"
FEMALE_BIRTH_WORDS = r"여아|여자|딸"
# 태어난 아이의 성별은 '아들 · 딸 · 남아 · 여아'로도 말한다
BIRTH_GENDER_WORDS = {
    "여": re.compile(rf"여성|{FEMALE_BIRTH_WORDS}"),
    "남": re.compile(rf"남성|{MALE_BIRTH_WORDS}"),
}
SINO_DIGITS = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
SMALL_UNITS = {"십": 10, "백": 100, "천": 1000}
BIG_UNITS = {"만": 10**4, "억": 10**8, "조": 10**12}
_SINO_DIGIT = f"[{''.join(SINO_DIGITS)}]"
_COEF = rf"(?:\d+|{_SINO_DIGIT})"
# 만 아래 한 덩어리: 1,000 · 이천오백 · 2천5백 · 2천 5백 · 2천 오백 (띄어 쓰기는 단위 뒤에만)
_CHUNK = (
    r"(?:\d{1,3}(?:,\d{3})+"
    rf"|(?:{_COEF}?천\s*)?(?:{_COEF}?백\s*)?(?:{_COEF}?십\s*)?{_COEF}?)"
)
_NUMBER_CHARS = f"\\d,{''.join(SINO_DIGITS)}{''.join(SMALL_UNITS)}{''.join(BIG_UNITS)}"
# 1,000 · 2천 · 이백오십 · 1억 5천만 · 삼조
# 숫자나 십 · 백 · 천 · 만 · 억 · 조 중 하나는 있어야 한다 ('이' 한 글자는 조사일 수 있음)
KOREAN_NUMBER = (
    rf"(?=[{_NUMBER_CHARS}\s]*[\d{''.join(SMALL_UNITS)}{''.join(BIG_UNITS)}])"
    + "".join(rf"(?:{_CHUNK}\s*{unit}\s*)?" for unit in reversed(BIG_UNITS))
    + _CHUNK
)
_NATIVE_TENS = "|".join(sorted(agegroup.NATIVE_TENS, key=len, reverse=True))
_NATIVE_UNITS = "|".join(sorted(agegroup.NATIVE_UNITS, key=len, reverse=True))
NATIVE_NUMBER = rf"(?:{_NATIVE_TENS})\s*(?:{_NATIVE_UNITS})?|(?:{_NATIVE_UNITS})"
NATIVE_PARTS = re.compile(rf"(?P<tens>{_NATIVE_TENS})?(?P<units>{_NATIVE_UNITS})?")
BIRTH_RATIO_COUNT = rf"[+-]?{KOREAN_NUMBER}|{NATIVE_NUMBER}"
BIRTH_RATIO_REFERENCE = re.compile(
    rf"(?<![가-힣])(?P<sex>{MALE_BIRTH_WORDS}|{FEMALE_BIRTH_WORDS})"
    # 조사 '이'는 수를 먼저 읽어 본 뒤에만 뗀다 ('남아 이백 명'의 '이'는 이백의 이)
    rf"\s*(?P<child>아기|아이|애기|애)?\s*[이가]??\s*(?P<count>{BIRTH_RATIO_COUNT})\s*명\s*"
    r"(?:당|[을를]?\s*기준(?:으로)?|[이가]?\s*(?:정도\s*)?"
    r"(?:태어날\s*(?:때|경우)|태어나면|출생할\s*(?:때|경우)|출생하면))"
)
OUT_OF_WEDLOCK = re.compile(
    r"(?:혼인|결혼)\s*신고\s*(?:를|도)?\s*(?:안|않|없|하지\s*않)"
    r"|결혼\s*(?:을|도)?\s*안\s*한\s*(?:부모|엄마|아빠)|혼인\s*외|혼외"
)
BIRTH_WORDS = re.compile(r"태어|출생|낳|아기|아이|애기")
MORE_SPECIFIC = {
    BIRTH_SEX_RATIO: {"출생아 수", "성비"},
    REVERSE_BIRTH_SEX_RATIO: {"출생아 수", "성비", BIRTH_SEX_RATIO},
    "혼인 외 출생아 비율": {"출생아 수", "혼인 외 출생아 수"},
    "혼인 외 출생아 수": {"출생아 수"},
    "조출생률": {"출생아 수"},
    "셋째 이상 출생아 수": {"출생아 수"},
    # '첫째 말고 둘째부터'의 '첫째'는 출산순위별 출생 구성(별칭 '첫째')을 물은 것이 아니다
    "둘째 이상 출생아 수": {"출생아 수", "출산순위별 출생 구성"},
    "삼태아 이상 출생아 수": {"출생아 수"},
    "다문화 출생아 수": {"출생아 수"},
    "첫째아 평균 출산연령": {"모의 평균 출산연령", "출산순위별 출생 구성"},
}
CHANGE_RANK = re.compile(
    r"(가장|제일)\s*많이\s*(줄어|줄었|감소|빠졌|늘어|늘었|증가)|(감소|증가)\s*폭이?\s*(가장|제일)?\s*(큰|많)"
)
DECREASE_WORDS = re.compile(r"줄어|줄었|감소|빠졌")
OTHER_AXIS = re.compile(
    r"(국적|나라|국가|교통\s*수단|이동\s*사유|전입\s*사유)\s*(별|중|가|이|마다)?"
)
AXIS_REGION = re.compile(r"시도|시군구|지역|도시|광역시|어느\s*(시|구|군|도)")
CITY_RANK = re.compile(r"(?<![가-힣])도시(?:별|의|는|가|를|들|(?![가-힣]))")
MOVE_WORD = re.compile(r"이사|이주|이동|전입|전출|옮")
MOVE_TO = re.compile(r"\s*(?:으로|로)(?![가-힣])")
MOVE_OTHER_TOPIC = re.compile(r"통근|통학|출퇴근|출근|등교|교통|유동\s*인구")
MOVE_REASON = re.compile(r"직업|가족|주택|교육|주거\s*환경|자연\s*환경|기타")
MOVE_REASON_SCOPE = re.compile(r"사유|이유|때문|목적")
MOVE_REASONS = {
    "직업": "15",
    "가족": "20",
    "주택": "25",
    "교육": "30",
    "주거환경": "35",
    "자연환경": "40",
    "기타": "45",
}
YEAR_ASKED = re.compile(r"(해|연도|년도|때)\s*(는|가|를|은|가\s*언제|$|\?)|언제")
PEOPLE_COUNT = re.compile(
    r"몇\s*(명|분)|얼마나\s*(살|계|있|돼|되|줄|늘)|(수|인구)\s*(는|가|를|합|얼마|좀)|사람|분\s*(이|들)"
)
OTHER_PEOPLE = re.compile(
    r"외국|등록|이사|전입|전출|이동|통근|통학|결혼|혼인|이혼|사망|돌아가|태어|출생|낳|가구|유학|귀화|"
    r"근로|이민|입국|출국|취업|학생(?!\s*나이)|"
    r"혼자|홀로|독거|장애|아파트|주택|단독|연립|다세대|오피스텔|거처|셋방|기숙사"
)
HOUSING_CONDITION = re.compile(
    r"(?:아파트|단독\s*주택|연립\s*주택|다세대\s*주택|다가구\s*주택|빌라|오피스텔|기숙사|고시원"
    r"|(?<![가-힣])(?:주택|전세|월세|자가))"
    r"(?=\s*(?:(?:에서?|으?로)(?:는|도|만)?\s*)?(?:살|사는|거주|인구|주민|사람|몇\s*명))"
)
HOUSING_PEOPLE = re.compile(r"인구(?!\s*(?:주택\s*)?총조사)|주민|사람|거주자|가구원|몇\s*명")


def housing_population_condition(question: str) -> str | None:
    if HOUSING_PEOPLE.search(question) and (match := HOUSING_CONDITION.search(question)):
        return match[0]
    return None


FOCUS_WORDS = {
    "일자리": "직업",
    "직장": "직업",
    "직업": "직업",
    "가족": "가족",
    "주택": "주택",
    "교육": "교육",
    "첫째": "첫째",
    "둘째": "둘째",
    "셋째": "셋째 이상",
    "결혼이민": "결혼이민자",
    "유학생": "유학생",
    "근로자": "외국인근로자",
    "귀화한 자녀": "귀화·인지 및 외국국적 자녀",
    "한국 출생": "국내출생 자녀",
}
STATS_WORDS = re.compile(
    r"인구|출생|출산|사망|혼인|결혼|이혼|이사|전입|전출|이동|외국인|다문화|가구|주민|아이|자녀|국적|귀화"
    r"|태어|돌아가"
    r"|몇\s*(명|건|가구|분)"
)


YEAR_ARITH = re.compile(r":\s*(?:19|20)\d{2}\s*[-+]\s*\d{1,3}(?=\s*[,}])")
PERIOD_KINDS = ("recent", "span", "compare_ago", "span_from", "span_until", "until_now")


PEOPLE_INDICATOR = re.compile(rf"인구|사람|주민|남녀|{SEX_WORD}|연령|나이")
CROSS_DYNAMIC = "cross_dynamic"


AND_WORDS = re.compile(r"^(와|과|하고|랑|이랑|및|,|그리고|,그리고|와함께|과함께)$")


PLAIN_POPULATION = {
    "총", "전체", "주민등록", "우리나라", "대한민국", "한국", "국내", "전국", "남자", "여자",
    "남성", "여성", "남녀", "이상", "이하", "미만", "대", "세", "살", "노인", "고령", "노년",
    "청년", "청소년", "유소년", "어린이", "아동", "생산연령", "중장년", "현재", "작년", "올해",
    "지난해", "의",
    "수도권", "비수도권", "광역시", "특별시", "시군구", "시군", "시도", "지역", "구", "군",
    "시", "도", "나이", "연령", "연령대", "만",
    "합쳐서", "합친", "합하면", "더한", "중", "모두", "전부", "다", "사는",
    "개", "곳", "군데",
}  # fmt: skip
POPULATION_NOUN = re.compile(r"([가-힣]+)\s*인구")
POPULATION_PARTICLE = re.compile(r"(의|은|는|이|가|에서|에|별)$")
MAX_INDICATORS = 3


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


_josa, _ro = josa, ro


SUPPRESSED_WHY = (
    "값이 아주 작아(5 미만 등) 개인이 드러날 수 있을 때 통계 작성 기관이 공표하지 않는 칸입니다"
    "(비밀보호)."
)
SUPPRESSED_GUIDE = (
    "대신 더 넓은 구분(합계, 더 넓은 연령 구간, 시도 단위)의 값은 확인할 수 있습니다."
)
