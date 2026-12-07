"""답 쓰기 검사 (12/05 세진: 지연님 PR #327 아이디어 1 · 2번 차용).

1 숫자 가리기: LLM에 주는 사실의 숫자(+단위, 날짜는 통째로)를 {1} {2} … 로 바꿔, LLM은 자리표시자만
  쓴다. 채울 때 값에 맞춰 조사(은/는 · 이/가 · 으로/로 …)를 다시 고른다. LLM이 값을 그대로 옮겨
  적었으면 같은 글자일 때만 자리표시자로 되돌린다. 음수 값은 '부호 뺀 크기' 자리표시자도 함께 준다
  ('줄었다'와 쓸지 부호째 쓸지는 LLM이 고름). 단위 겹침 · 이중 부정은 코드가 고치지 않고 계약 검사로
  걸러 이유를 붙여 다시 쓰게 한다 (세진 12/05: 코드 보정 최소, LLM 의존).
2 방향 뒤집힘: 계산 결과가 모두 감소(음수)인데 답에 '증가' 쪽 말만 있거나, 그 반대면 걸린다.
  결과의 부호로만 판단한다 (지역마다 부호가 섞이면 보지 않음).
판정 노드가 아니라 코드 검사 — 걸리면 이유를 붙여 한 번 다시, 그래도 걸리면 정형 문장.
"""

import re

from app.services.language.josa import has_final, ro

UNITS = (
    "명/㎢", "%p", "%", "‰", "포인트", "가구", "세대", "시간", "천명", "만명", "명", "건", "세",
    "곳", "배", "위", "원", "개", "쌍", "회", "호", "년", "월",
)  # fmt: skip
DATE = r"\d{4}년(?:\s*\d{1,2}(?:\s*~\s*\d{1,2})?월)?"
NUMBER = re.compile(
    r"(?<![\w.{])(?:" + DATE + r"|[+\-−]?\d[\d,]*(?:\.\d+)?"
    r"(?:" + "|".join(re.escape(u) for u in UNITS) + r")?)"
)
# 시점: '2016년', '2026년 11월', '2026년 1~9월', 연도만 '2016'
TIME = re.compile(r"(?:19|20)\d{2}(?:년(?:\s*\d{1,2}(?:\s*~\s*\d{1,2})?월)?)?")
YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
SLOT = re.compile(r"\{(\d+)\}")
SLOT_THEN_WORD = re.compile(r"\{(\d+)\}\s?([가-힣%‰㎢/]+)")
NEG = "-−"
DIGIT = re.compile(r"\d")
FREE_INTS = 20  # 자리표시자 밖에 써도 되는 작은 정수 (순위 · 개수 '3곳', '1위')
JOSA_AFTER = re.compile(r"\{(\d+)\}(으로|로|은|는|이|가|을|를|과|와)(?![가-힣])")
PAIRS = {"은": "은는", "는": "은는", "이": "이가", "가": "이가",
         "을": "을를", "를": "을를", "과": "과와", "와": "과와"}  # fmt: skip

UP = ("증가", "늘었", "늘어", "늘고", "상승", "올랐", "오르", "많아졌", "커졌")
DOWN = ("감소", "줄었", "줄어", "줄고", "하락", "내려", "떨어", "적어졌", "작아졌")
NEG_THEN_DOWN = re.compile(r"\{(\d+)\}[^,.;:\n{]{0,12}?(?:" + "|".join(DOWN) + ")")
# '나중 − 이전'이 정해진 연산만 (diff · subtract 는 계획이 '이전 − 나중'으로 쓸 수 있어 뺌)
CHANGE_OPS = ("change", "pct_change", "pp_change", "trend_summary", "cagr")


def mask(text: str) -> tuple[str, dict[str, str]]:
    """숫자(+단위) → {n}. 같은 글자는 같은 자리표시자"""
    slots: dict[str, str] = {}
    by_text: dict[str, str] = {}

    def key(token: str) -> str:
        if token not in by_text:
            by_text[token] = str(len(slots) + 1)
            slots[by_text[token]] = token
        return by_text[token]

    def put(m: re.Match[str]) -> str:
        token = m.group(0)
        if TIME.fullmatch(token):  # 시점(연도 · 월)은 계산한 숫자가 아니라 가리지 않는다 (12/05)
            return token
        k = key(token)
        if token[:1] in NEG:  # 음수는 부호 뺀 크기 자리표시자도 만든다 (값 표에서 짝을 알려 줌)
            key(token[1:])
        return "{" + k + "}"

    return NUMBER.sub(put, text), slots


def slot_table(slots: dict[str, str]) -> str:
    """LLM에 줄 자리표시자 값 표. 음수에는 '감소 말과 쓸 때의 크기' 자리표시자를 짝으로 적는다"""
    by_text = {v: k for k, v in slots.items()}
    lines = []
    for k, v in slots.items():
        size = by_text.get(v[1:]) if v[:1] in NEG else None
        lines.append(f"{{{k}}} = {v}" + (f" (감소 말과 쓸 때는 {{{size}}})" if size else ""))
    return "\n".join(lines)


def remask(text: str, slots: dict[str, str]) -> str:
    """LLM이 값을 그대로 옮겨 적었으면(글자가 같을 때만) 자리표시자로 되돌린다"""
    by_text = {v: k for k, v in slots.items()}
    return NUMBER.sub(lambda m: "{" + by_text[m[0]] + "}" if m[0] in by_text else m[0], text)


def fill(text: str, slots: dict[str, str]) -> str:
    """자리표시자를 값으로 채우고, 바로 뒤 조사를 값의 받침에 맞춘다"""

    def josa(m: re.Match[str]) -> str:
        value, particle = slots.get(m.group(1)), m.group(2)
        if value is None:
            return m.group(0)
        if particle in ("으로", "로"):
            return "{" + m.group(1) + "}" + ro(value)[len(value) :]
        final = has_final(value)
        if final is None:
            return m.group(0)
        pair = PAIRS[particle]
        return "{" + m.group(1) + "}" + (pair[0] if final else pair[1])

    text = JOSA_AFTER.sub(josa, text)
    return SLOT.sub(lambda m: slots.get(m.group(1), m.group(0)), text)


def fact_years(facts_text: str) -> set[str]:
    """사실에 나온 연도 — 답에 그대로 써도 되는 숫자 (사실에 없는 연도를 쓰면 검사에 걸림)"""
    return set(YEAR.findall(facts_text))


def plan_constants(plan: dict) -> set[str]:
    """계획 단계 인자에 적힌 상수(×100 등)는 데이터 값이 아니라 답의 계산식에 그대로 써도 된다"""
    out: set[str] = set()
    for s in plan.get("steps") or []:
        for v in ((s or {}).get("args") or {}).values() if isinstance(s, dict) else ():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.add(f"{v:g}")
    return out


def slot_problems(
    text: str, slots: dict[str, str], constants: set[str] | frozenset[str] = frozenset()
) -> list[str]:
    """계약 검사 (고치지 않고 이유만 돌려줌 → LLM이 다시 쓴다):
    없는 자리표시자 · 자리표시자 밖의 숫자(작은 정수 제외) ·
    단위가 든 값 뒤에 단위 · 세는 말을 또 붙임 · 음수 값 바로 뒤에 감소 말(이중 부정)"""
    out = []
    for m in SLOT_THEN_WORD.finditer(text):
        value = slots.get(m.group(1)) or ""
        if value and not value[-1].isdigit() and m.group(2).startswith(UNITS):
            out.append(
                f"{{{m.group(1)}}} 값({value})에 단위가 이미 있는데"
                f" 뒤에 '{m.group(2)[:2]}'를 또 붙임"
                " — 자리표시자 뒤에 단위 · 세는 말(곳 · 개 · 명 …)을 붙이지 말 것"
            )
    # 음수 자리표시자 바로 뒤(같은 마디 — 쉼표 · 마침표 · 다른 자리표시자 전)에 감소 말 → 이중 부정
    for m in NEG_THEN_DOWN.finditer(text):
        k = m.group(1)
        if (slots.get(k) or "")[:1] in NEG:
            out.append(
                f"음수 값 {{{k}}}({slots[k]}) 바로 뒤에 감소 말을 씀(이중 부정)"
                " — 감소로 쓸 때는 '부호 뺀 크기' 자리표시자를 쓸 것"
            )
    if unknown := sorted(set(SLOT.findall(text)) - set(slots), key=int):
        out.append(f"없는 자리표시자 {unknown}")
    # 표 id · 코드 안의 숫자(DT_1B04006)는 숫자로 보지 않는다 (앞이 글자 · 밑줄이면 제외)
    found = re.findall(r"(?<![A-Za-z_\d.])\d[\d,]*(?:\.\d+)?", SLOT.sub(" ", text))
    outside = [
        m
        for m in found
        if not (m.isdigit() and int(m) <= FREE_INTS) and m.replace(",", "") not in constants
    ]
    if outside:
        out.append(f"자리표시자 밖의 숫자 {outside} — 숫자는 자리표시자로만")
    return out


def expected_direction(state: dict) -> str | None:
    """변화 연산 결과의 부호가 모두 같으면 'up' | 'down' (섞이거나 없으면 None)"""
    steps = {
        s.get("id"): s for s in (state.get("plan") or {}).get("steps") or [] if isinstance(s, dict)
    }
    signs = set()
    for s in (state.get("facts") or {}).get("shown") or []:
        if (steps.get(s["from"]) or {}).get("op") not in CHANGE_OPS:
            continue
        for c in s.get("cells") or []:
            v = c.get("value")
            if isinstance(v, (int, float)) and v != 0:
                signs.add("up" if v > 0 else "down")
    return signs.pop() if len(signs) == 1 else None


# 한국어 답에 섞인 외국어: 소문자가 든 로마자 낱말(matter · simply), 한자(另行), 성조 글자(đây).
# 표 id · 약어(DT_1B04006, KOSIS, F-6)는 대문자 · 숫자 · 기호뿐이라 걸리지 않고,
# 숫자 · % 바로 뒤의 단위(%p, 3.9kg, 10km)도 걸리지 않는다
# × · ÷ 는 라틴 글자 범위 안의 수학 기호라 뺀다 (12/06: '65세 이상 ÷ 총인구 × 100'이 걸림)
FOREIGN = re.compile(r"(?<![\d%A-Za-z])[A-Za-z]*[a-z][A-Za-z]*|[一-鿿]+|[À-ÖØ-öø-ɏḀ-ỿ]+")


def foreign_problem(text: str, facts: str = "") -> str | None:
    """계약 검사: 답은 한국어로만 (고치지 않고 이유를 붙여 다시 쓰게 함).
    사실(facts)에 이미 있는 낱말(검정 기호 p · t · r · g 등)은 옮겨 쓴 것이라 걸지 않는다 (12/06)"""
    known = set(FOREIGN.findall(facts))
    found = sorted(set(FOREIGN.findall(text)) - known)
    if found:
        return f"한국어가 아닌 낱말 {found[:5]} — 한국어로만 쓸 것"
    return None


def direction_problem(text: str, want: str | None) -> str | None:
    if want is None:
        return None
    up = any(w in text for w in UP)
    down = any(w in text for w in DOWN)
    if want == "down" and up and not down:
        return "결과는 감소(음수)인데 답에 증가 쪽 말만 있음 — 방향을 결과대로"
    if want == "up" and down and not up:
        return "결과는 증가(양수)인데 답에 감소 쪽 말만 있음 — 방향을 결과대로"
    return None
