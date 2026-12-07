"""단위 바꾸기 · 결과 단위 · 반올림 (결정 B7 · D1 · D3).

- 표 단위 그대로 읽고 계산 전에 기본 단위로 바꾼다 (천 명 → 명). 표에 적힌 단위만 쓴다.
- 반올림은 마지막에만(보여 줄 때). 조회값은 공표 자릿수, 계산값은 종류별 규칙, 사용자가 자릿수를
  말하면 그 자릿수(최대 6).
"""

SCALE = {"천": 1_000, "만": 10_000, "백만": 1_000_000, "억": 100_000_000, "십억": 1_000_000_000}
BASE = ("명", "가구", "건", "세대", "원", "호", "개", "쌍")
MAX_DIGITS = 6


def to_base(unit: str) -> tuple[float, str]:
    """'천명' → (1000, '명'), '명' → (1, '명'), 모르는 단위 → (1, 그대로)"""
    u = (unit or "").replace(" ", "")
    for prefix, factor in sorted(SCALE.items(), key=lambda x: -len(x[0])):
        if u.startswith(prefix) and u[len(prefix) :] in BASE:
            return float(factor), u[len(prefix) :]
    return 1.0, unit or ""


def ratio_unit(scale: float) -> str:
    return {1: "", 100: "%", 1000: "‰"}.get(int(scale), f"{int(scale):,}당")


def diff_unit(kind: str, unit: str) -> str:
    """차이의 단위 (D3): 비율의 차이 %p, 지수의 차이 포인트, 나머지는 원래 단위"""
    if kind == "ratio" and unit in ("%", "%p"):
        return "%p"
    if kind == "index":
        return "포인트"
    return unit


DIGITS = {"count": 0, "amount": 0, "ratio": 1, "index": 1, "number": 2}


def digits_for(kind: str, unit: str, source_digits: int | None, user: int | None) -> int:
    if user is not None:
        return max(0, min(int(user), MAX_DIGITS))
    if source_digits is not None:  # 조회값: 공표 자릿수 그대로
        return source_digits
    if unit == "배":
        return 2
    if unit == "위":
        return 0  # 순위는 정수 ('1.00위' 아님)
    if kind == "average":
        return 2  # 원 자릿수 + 1 (공표 평균은 보통 1자리)
    return DIGITS.get(kind, 2)


def show(
    value: float | None,
    kind: str,
    unit: str,
    source_digits: int | None = None,
    user: int | None = None,
) -> str:
    if value is None:
        return "못 냄"
    d = digits_for(kind, unit, source_digits, user)
    if user is None and unit in BASE and float(value).is_integer():
        d = 0  # 사람 · 건 · 가구처럼 세는 단위의 정수 값에 '.0'을 붙이지 않는다 (표시만)
    text = f"{value:,.{d}f}"
    if text.startswith("-") and not any(ch in "123456789" for ch in text):
        text = text[1:]  # 반올림해 0이 된 음수: '-0.0%' 대신 '0.0%' (표시만)
    if unit and (unit[0].isdigit() or unit.endswith("당")):
        # '100명당' · '천명당' 같은 기준 단위는 값 앞에 (12/07: '0.5100명당'으로 붙던 것). 모양만
        return f"{unit} {text}"
    return f"{text}{unit}" if unit else text
