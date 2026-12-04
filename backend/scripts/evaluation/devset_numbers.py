"""개발셋 정답과 응답에서 수치·순위를 추출해 비교한다."""

import re
from dataclasses import dataclass
from typing import Any

NUM = r"[+-]?\d[\d,]*(?:\.\d+)?"


NUMBER = re.compile(rf"({NUM})\s*(만|천)?")


URL = re.compile(r"https?://\S+")


TABLE_ID = re.compile(r"\b[A-Z]{2,3}_[0-9A-Z_]+\b")


UNIT_SCALE = {"만": 10_000, "천": 1_000}


@dataclass
class Num:
    value: float
    tol: float
    end: int
    raw: str
    date: bool = False  # '2025년' · '12월' · '12월 31일'의 31: 값과 견주지 않는다 (find_number)


def _decimals(text: str) -> int:
    return len(text.split(".")[1]) if "." in text else 0


def _is_date(raw: str, before: str, after: str) -> bool:
    """'2025년' · '12월' · '12월 31일'의 31 같은 날짜 숫자. 값과 견주면 '12월 31일 기준'의 12가
    정답 12.0과 맞아 버린다 (12/01: 총인구로 답했는데 인구이동률 12.0%로 채점).
    '일'은 '월' 바로 뒤일 때만 날짜다: '12일'만 있으면 기간 값이다"""
    if not re.fullmatch(r"\d+", raw):
        return False
    n = int(raw)
    to = r"\s*[~∼-]\s*\d+\s*"  # '2021~2025년' · '1~8월'의 앞 숫자도 날짜다
    return bool(
        (1900 <= n <= 2099 and re.match(rf"(?:{to})?년", after.lstrip()))
        or (1 <= n <= 12 and re.match(rf"(?:{to})?월", after.lstrip()))
        or (1 <= n <= 31 and re.match(r"\s*일", after) and re.search(r"월\s*$", before))
    )


def numbers(text: str) -> list[Num]:
    blank = lambda m: " " * len(m.group(0))  # noqa: E731  (위치를 원문과 맞춘다)
    clean = TABLE_ID.sub(blank, URL.sub(blank, text))
    out = []
    for m in NUMBER.finditer(clean):
        raw, unit = m.group(1), m.group(2)
        after = clean[m.end() : m.end() + 3]
        date = not unit and _is_date(
            raw, clean[max(0, m.start() - 3) : m.start()], clean[m.end(1) : m.end(1) + 10]
        )
        if unit and re.match(r"\s*명당", after):
            unit = None
        scale = UNIT_SCALE.get(unit, 1)
        value = float(raw.replace(",", "")) * scale
        tol = 0.5 * 10 ** (-_decimals(raw)) * scale
        out.append(Num(value, tol, m.end(), raw, bool(date)))
    return out


def _values_first(nums: list[Num]) -> list[Num]:
    """날짜가 아닌 숫자. 없으면 (정답 자체가 '2015년' · '1월'이면) 날짜 숫자"""
    return [n for n in nums if not n.date] or nums


def same_number(expected: Num, got: Num) -> bool:
    a, b = abs(expected.value), abs(got.value)
    tol = expected.tol
    if "." in got.raw or got.tol > 0.5:
        tol = max(tol, got.tol)
    return abs(a - b) <= tol + 1e-9


@dataclass
class Expect:
    label: str
    num: Num
    percent_point: bool = False
    unit: str | None = None  # 숫자 바로 뒤에 있어야 하는 단위 ('배': 3.48%를 3.48배로 보지 않게)


def _first(pattern: str, text: str) -> Num | None:
    m = re.search(pattern, text)
    if not m:
        return None
    found = numbers(m.group(1))
    return found[0] if found else None


def expected_numbers(kind: str, answer: str) -> list[Expect]:
    text = answer.split("\n")[0]
    out: list[Expect] = []

    def take(label: str, pattern: str, pp: bool = False) -> None:
        if (n := _first(pattern, text)) is not None:
            out.append(Expect(label, n, pp))

    if kind == "집계":
        take("합계", rf"합계\s*({NUM})")
    elif kind == "추이":
        take("증감량", rf"증감량\s*({NUM})")
        take("증감률", rf"증감률\s*({NUM})%")
        take("연평균", rf"연평균\s*({NUM})%")
        take("증감(%p)", rf"증감\s*({NUM})%p", pp=True)
    elif kind == "비교":
        m = re.search(rf"차이\s*({NUM})\s*(%p)?", text)
        if m:
            out.append(Expect("차이", numbers(m.group(1))[0], bool(m.group(2))))
        take("배수", rf"({NUM})배")
        if out and out[-1].label == "배수":
            out[-1].unit = "배"
    elif kind == "순위":
        for m in re.finditer(rf"(\d+)위\s+(\S+)\s+({NUM})", text):
            out.append(Expect(f"{m.group(1)}위 {m.group(2)}", numbers(m.group(3))[0]))
    elif kind == "구성비":
        take("비율", rf"({NUM})%")
        take("분자", rf"\(\S[^/]*?\s({NUM})\S*\s*/")
        take("분모", rf"/\s*\S[^)]*?\s({NUM})")
    else:
        found = _values_first(numbers(text))
        if found:
            out.append(Expect("값", found[0]))
    return out


def allowed_answers(answer: str) -> list[str]:
    return [
        re.sub(r"^\s*허용\s*:\s*", "", line)
        for line in answer.split("\n")[1:]
        if line.strip().startswith("허용")
    ]


def rank_names(answer: str) -> list[str]:
    return [m.group(2) for m in re.finditer(rf"(\d+)위\s+(\S+)\s+{NUM}", answer.split("\n")[0])]


def find_number(exp: Expect, nums: list[Num], text: str) -> bool:
    for n in nums:
        if n.date and not exp.num.date:
            continue
        if not same_number(exp.num, n):
            continue
        if exp.unit and not re.match(rf"\s*{exp.unit}", text[n.end :]):
            continue
        if exp.percent_point and not re.match(r"\s*(%p|%포인트|퍼센트포인트)", text[n.end :]):
            continue
        return True
    return False


def short_name(name: str) -> str:
    name = re.sub(r"(특별자치시|특별자치도|특별시|광역시)$", "", name)
    pairs = {
        "전라남도": "전남",
        "전라북도": "전북",
        "전북특별자치도": "전북",
        "경상남도": "경남",
        "경상북도": "경북",
        "충청남도": "충남",
        "충청북도": "충북",
        "강원특별자치도": "강원",
        "제주특별자치도": "제주",
        "경기도": "경기",
    }
    return pairs.get(name, name)


def ranks_in_order(names: list[str], text: str) -> bool:
    pos = -1
    for name in names:
        pattern = "|".join(re.escape(n) for n in {name, short_name(name)})
        hits = [m.start() for m in re.finditer(pattern, text)]
        nxt = [h for h in hits if h > pos]
        if not nxt:
            return False
        pos = nxt[0]
    return True


CLAIM = re.compile(
    r"때문|원인|탓|덕분|영향으로|영향을\s*받|전망|예상된다|예상됩니다|될\s*것|할\s*것으로"
    r"|가능성이\s*(높|크)|정책|효과가|효과를|바람직|우려|해석된다|보인다|보입니다"
)


def _leaf_numbers(obj: Any, out: list[float]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, int | float):
        out.append(float(obj))
    elif isinstance(obj, str):
        out.extend(n.value for n in numbers(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            _leaf_numbers(v, out)
    elif isinstance(obj, list | tuple):
        for v in obj:
            _leaf_numbers(v, out)


def hallucinated_numbers(res: dict, question: str = "") -> list[str]:
    allowed: list[float] = []
    for key in ("result", "parsed", "applied", "sources", "chart", "tables"):
        _leaf_numbers(res.get(key), allowed)
    _leaf_numbers(question, allowed)
    base = sorted({abs(a) for a in allowed})[:300]
    allowed += [a - b for i, a in enumerate(base) for b in base[:i]]
    text = res.get("answer") or ""
    out = []
    for n in numbers(text):
        after = text[n.end : n.end + 2] if n.end <= len(text) else ""
        if n.value.is_integer() and 1900 <= abs(n.value) <= 2100:
            continue
        if re.match(r"\s*(위|등|번째)", after):
            continue
        if any(abs(abs(n.value) - abs(a)) <= n.tol + 1e-9 for a in allowed):
            continue
        if any(abs(abs(n.value) - abs(a) * 100) <= n.tol + 1e-9 for a in allowed):
            continue
        out.append(n.raw)
    return out


ASKS_RATIO = re.compile(r"몇\s*배")


ASKS_DIFF = re.compile(r"차이|얼마나|어느\s*쪽|누가|더\s*(많|적|높|낮|크|작)")


def only_ratio_asked(question: str) -> bool:
    """'A가 B의 몇 배야?'처럼 배수만 물은 비교 질문. 골든셋 정답 칸의 '차이'는 참고 값이라
    요구하지 않는다 (12/01: 3.48배를 맞게 답했는데 차이가 없다고 오답)"""
    return bool(ASKS_RATIO.search(question)) and not ASKS_DIFF.search(question)


def alternative_numbers(answer: str) -> list[Expect]:
    """질문 종류가 없는 대안 답변: 첫 줄의 숫자를 모두 맞혀야 한다 (괄호 안 계산 근거는 뺌).
    예) '미혼모 20,074명, 등록외국인 1,604,920명' → 둘 다, '50.8% (11,837,472명 / …)' → 50.8%"""
    text = re.sub(r"\([^)]*\)", "", answer.split("\n")[0])
    return [Expect(f"값{i + 1}", n) for i, n in enumerate(_values_first(numbers(text)))]


def _first_wrong(g, answered, table_issue, cond_wrong, in_result, claims) -> str:
    if g.action_error:
        return f"행동 ({g.action_error})"
    if not answered:
        return "행동 (최종 답 없음)"
    if table_issue:
        return "표"
    if cond_wrong:
        return "조건"
    if g.number == "X" and not in_result:
        return "계산"
    return "요약"
