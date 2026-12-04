"""어느 해인지 묻는 질문: 변화가 가장 컸던 해 · 기준을 넘거나 밑돈 첫 해 · 늘거나 줄기 시작한 해.

질문에서 무엇을 찾는지 읽고(read), 추이 결과의 연도별 값에서 그 해를 찾아(found) 문장으로 쓴다.
"""

import re

from app.services.qa import parsing, patterns

ASKS = re.compile(
    r"(?:해|연도|년도|시기|시점)\s*(?:는|가|를|은|야|이|인|였|만|$|\?)|언제"
    r"|몇\s*년(?:도)?\s*(?:에|부터|이|야|인|\?|$)"
)
DOWN = r"줄|감소|떨어|하락|빠지|빠졌|빠진|낮아|급감"
UP = r"늘|증가|오르|오른|올라|올랐|상승|높아|급증"
MOVE = rf"(?:(?P<{{0}}down>{DOWN})|(?P<{{0}}up>{UP}))"
BIGGEST = re.compile(
    r"(?:가장|제일)\s*(?:많이|크게|큰\s*폭으로|가파르게|빠르게|급격히|급격하게|급하게)\s*"
    + MOVE.format("a")
    + "|"
    + MOVE.format("b")
    + r"[가-힣]*\s*(?P<by>폭|률|율|량|속도)[가-힣]*\s*(?:가장|제일)\s*(?:크|컸|큰|높|빠|많)"
)
BEGINS = re.compile(
    MOVE.format("a")
    + r"[가-힣]*\s*(?:시작|전환|돌아[서선]|바뀌|바뀐)"
    + r"|언제부터\s*(?:[가-힣]+\s+)?"
    + MOVE.format("b")
)
BELOW_ZERO = re.compile(r"음수|마이너스|자연\s*감소|순\s*유출")
ABOVE_ZERO = re.compile(r"양수|플러스|순\s*유입")
NUMBER = rf"(?P<n>\d+\.\d+|{patterns.KOREAN_NUMBER})\s*(?P<unit>%|퍼센트|프로|명|건|세|가구|호|쌍)"
PASSED = re.compile(
    NUMBER + r"\s*(?:대|선)?\s*(?:[을를이가]|\s)*\s*"
    r"(?:(?P<below>아래로|밑으로|미만으로|이하로|밑돌|무너|깨[지진졌]|못\s*미)"
    r"|(?P<above>넘|돌파|초과|웃돌|이상으로|이상이\s*[된되됐]|올라[서선섰]))"
)
NOT_FIRST = re.compile(r"가장|제일|연속|꼴찌|1위")


def read(question: str) -> dict | None:
    """무엇을 만족하는 해를 묻는가.

    값이 가장 크거나 작은 해는 patterns.YEAR_EXTREME 이 읽는다.
    """
    if not ASKS.search(question):
        return None
    if m := BIGGEST.search(question):
        down = bool(m["adown"] or m["bdown"])
        return {"kind": "change", "down": down, "rate": m["by"] in ("률", "율", "속도")}
    if NOT_FIRST.search(question):
        return None
    if m := PASSED.search(question):
        said = m["n"]
        value = float(said) if "." in said else parsing.birth_ratio_count(said)
        below = bool(m["below"])
        unit = "%" if m["unit"] in ("퍼센트", "프로") else m["unit"]
        label = f"{said.strip()}{' ' if said.strip()[-1] in '십백천만억조' else ''}{unit}"
        return {"kind": "pass", "below": below, "value": value, "label": label}
    if BELOW_ZERO.search(question):
        return {"kind": "pass", "below": True, "value": 0, "label": "0"}
    if ABOVE_ZERO.search(question):
        return {"kind": "pass", "below": False, "value": 0, "label": "0"}
    if m := BEGINS.search(question):
        return {"kind": "begin", "down": bool(m["adown"] or m["bdown"])}
    return None


def _run(flags: list[bool]) -> int | None:
    """마지막 해까지 이어진 참의 첫 자리를 찾는다."""
    start = None
    for i in range(len(flags) - 1, -1, -1):
        if not flags[i]:
            break
        start = i
    return start


def found(r: dict) -> dict | None:
    """연도별 값에서 찾은 해 (문장은 wording._year_text 가 쓴다).

    first: 찾은 해 · still: 그 뒤 마지막 해까지 이어짐 · again: 끊겼다가 다시 이어지기 시작한 해.
    """
    want = (r.get("asked") or {}).get("year_of")
    series = [s for s in r.get("series") or [] if s.get("value") is not None]
    if not want or len(series) < 2:
        return None
    out = {**want, "span": [series[0]["year"], series[-1]["year"]]}
    if want["kind"] == "pass":
        hit = [
            s["value"] < want["value"] if want["below"] else s["value"] > want["value"]
            for s in series
        ]
        first = next((i for i, x in enumerate(hit) if x), None)
        if first is not None:
            out["first"] = series[first]
            out["from_start"] = first == 0
            run = _run(hit)
            out["again"] = series[run] if run is not None and run > first else None
            out["still"] = run == first
        return out
    steps = [s for s in series if "diff_from_prev" in s]
    moved = [s for s in steps if (s["diff_from_prev"] < 0) == want["down"] and s["diff_from_prev"]]
    if not moved:
        return out
    if want["kind"] == "change":
        key = "rate_from_prev" if want["rate"] and "rate_from_prev" in moved[0] else None
        key = key or "diff_from_prev"
        out["first"] = max(moved, key=lambda s: abs(s.get(key) or 0))
        return out
    out["first"] = moved[0]
    hit = [s in moved for s in steps]
    run = _run(hit)
    out["still"] = run is not None and steps[run] is moved[0]
    out["again"] = steps[run] if run is not None and steps[run] is not moved[0] else None
    return out
