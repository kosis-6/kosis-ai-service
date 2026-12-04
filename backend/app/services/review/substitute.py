"""답할 수 없을 때 조건 하나를 가장 가까운 것으로 바꾼다.

연도, 연령 구간, 지역 단위 가운데 한 번에 하나만 바꾼다. 첫 문장(result["lead"])에서 바꾼 것을
밝히고 result["changed_condition"]에 남긴다. 여기서는 무엇으로 바꿀지만 정하고 계산은 하지 않는다.
"""

import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from app.services.language import agegroup
from app.services.language.josa import josa, ro

DONG_TABLE = "DT_1B04005N"
DONG = re.compile(r"^([가-힣]{1,6}?)(?:\d*|본)?(동|읍|면)$")
RATE_WORDS = re.compile(r"율|률|비$|비율|지수|평균|중위|기대수명")
AGE_RANGE = re.compile(
    r"(?:만\s*)?(\d+)\s*(?:세|살)\s*(?:부터|에서)\s*(?:만\s*)?"
    r"(\d+)\s*(?:세|살)\s*(?:까지|사이)?"
)
AGE_POINT = re.compile(r"(?:만\s*)?\d+\s*(?:세|살)")


@dataclass
class Swap:
    name: str
    before: str
    after: str
    change: dict[str, Any]
    lead: str
    others: list[str] = field(default_factory=list)
    why: str = ""
    because: str = ""
    first_because: str = ""

    def record(self) -> dict[str, Any]:
        out = {
            "name": self.name,
            "from": self.before,
            "to": self.after,
            "others": self.others,
            "applied": self.change,
            "because": self.because,
        }
        if self.first_because:
            out["first_because"] = self.first_because
        return out


def _single_year(q: dict) -> int | None:
    if q.get("type") not in (None, "value", "composition") or q.get("start_year"):
        return None
    y = q.get("year")
    return y if isinstance(y, int) else None


def year_swap(q: dict, result: dict) -> Swap | None:
    """자료가 없는 연도를 가장 가까운 연도로 바꾼다.

    그해에 없던 지역은 생긴 해로, 수록 전 연도는 첫해로, 연간 자료가 없는 해는 공표된 달까지의
    합으로 바꾼다. 월별 자료도 없는 미래 연도는 바꾸지 않는다.
    """
    y = _single_year(q)
    if y is None:
        return None
    status = result.get("status")
    if status == "region_not_in_year" and (born := result.get("available_from")):
        if born <= y:
            return None
        where = result.get("region") or "이 지역"
        lead = f"{josa(where, '은는')} {born}년에 생겨 {y}년 자료가 없어 {born}년 값으로 답합니다."
        why = f"{josa(where, '은는')} {born}년에 생겼고"
        return Swap("연도", f"{y}년", f"{born}년", {"year": born}, lead, why=why, because=status)
    if status == "out_of_range" and (span := result.get("available_years")):
        lo, hi = span
        last = result.get("latest_month") or []
        this_year = len(last) == 2 and last[0] == y and not q.get("months")
        if isinstance(hi, int) and y > hi and this_year:
            m = last[1]
            span_text = f"1~{m}월" if m > 1 else "1월"
            lead = f"{y}년 연간 자료는 아직 없어 공표된 {y}년 {span_text} 누적 값으로 답합니다."
            change = {"months": [1, m]}
            return Swap("기간", f"{y}년 연간", f"{y}년 {span_text}", change, lead, because=status)
        if not isinstance(lo, int) or y >= lo:
            return None
        what = result.get("indicator") or "이 통계"
        lead = (
            f"{josa(what, '은는')} {lo}년부터 자료가 있어 {y}년 대신 가장 가까운 {lo}년 값으로 "
            "답합니다."
        )
        return Swap("연도", f"{y}년", f"{lo}년", {"year": lo}, lead, because=status)
    return None


def follow(first: Swap, q: dict, again: dict) -> Swap | None:
    """연도를 바꿨는데 그 연도도 수록 기간 전이면 자료가 있는 첫해로 한 번 더.

    바꾸는 조건은 여전히 연도 하나다.
    """
    if first.name != "연도" or (second := year_swap(q, again)) is None:
        return None
    lead = (
        f"{first.why} 자료는 {second.after}부터 있어 {first.before} 대신 가장 가까운 "
        f"{second.after} 값으로 답합니다."
        if first.why
        else second.lead.replace(second.before, first.before)
    )
    return Swap(
        "연도",
        first.before,
        second.after,
        second.change,
        lead,
        because=second.because,
        first_because=first.because,
    )


OPEN_END = 100


def _overlap(asked: tuple[int, int], band: tuple[int, int | None]) -> Fraction:
    """두 연령 구간이 겹친 정도를 구한다.

    겹친 나이 수를 두 구간을 합친 나이 수로 나눈다. 'N세 이상'처럼 넓은 구간은 낮게 나온다.
    """
    lo, hi = asked
    a, b = band
    b = max(OPEN_END, a) if b is None else b
    inter = max(0, min(hi, b) - max(lo, a) + 1)
    union = max(hi, b) - min(lo, a) + 1
    return Fraction(inter, union)


def _label(band: tuple[int, int | None]) -> str:
    lo, hi = band
    if hi is None:
        return f"{lo}세 이상"
    return f"{lo}세" if lo == hi else f"{lo}~{hi}세"


def nearest_band(
    asked: tuple[int, int], bands: list[tuple[int, int | None]], rate: bool
) -> tuple[tuple[int, int | None], list[tuple[int, int | None]]] | None:
    """물은 연령과 가장 많이 겹치는 구간을 고른다.

    같은 만큼 겹치는 구간이 여럿이면 건수는 이어 붙인 합, 비율은 아래 구간을 고른다.

    Returns:
        고른 구간과 다른 후보 구간들. 겹치는 구간이 없으면 None.
    """
    scored = [(b, _overlap(asked, b)) for b in bands]
    scored = [(b, s) for b, s in scored if s > 0]
    if not scored:
        return None
    top = max(s for _, s in scored)
    best = sorted((b for b, s in scored if s == top), key=lambda b: b[0])
    others = [b for b, _ in sorted(scored, key=lambda x: (-x[1], x[0][0])) if b not in best]
    if len(best) == 1 or rate:
        return best[0], best[1:] + others
    lo, hi = best[0][0], best[-1][1]
    joined = all(
        prev[1] is not None and prev[1] + 1 == nxt[0]
        for prev, nxt in zip(best, best[1:], strict=False)
    )
    if not joined:
        return best[0], best[1:] + others
    return (lo, hi), best + others


def band_swap(q: dict, result: dict) -> Swap | None:
    """표에 없는 연령 구간을 가장 많이 겹치는 구간으로 바꾼다."""
    if result.get("status") != "band_mismatch":
        return None
    bands = [tuple(b) for b in result.get("available_band_ranges") or []]
    ages = q.get("ages") or []
    if not bands or len(ages) != 1 or ages[0][1] is None:
        return None
    asked = (ages[0][0], ages[0][1])
    rate = bool(RATE_WORDS.search(str(result.get("indicator") or q.get("indicator") or "")))
    picked = nearest_band(asked, bands, rate)
    if picked is None:
        return None
    band, others = picked
    new = [[band[0], band[1]]]
    lead = f"표에 {_label(asked)} 구간이 없어 가장 가까운 {_label(band)} 값으로 답합니다."
    return Swap(
        "연령",
        _label(asked),
        _label(band),
        {"ages": new, "age_group": None, "age_note": None, "born": None},
        lead,
        [_label(b) for b in others[:2]],
        because=str(result.get("status") or ""),
    )


def dong_parent(name: str, labels: list[tuple[str, str]]) -> str | None:
    """읍면동이 속한 시군구를 찾는다('반포동'이면 '서울특별시 서초구').

    Returns:
        시군구 이름. 같은 이름의 읍면동이 여러 시군구에 있으면 None.
    """
    m = DONG.match(name)
    if not m:
        return None
    stem, tail = m.groups()
    by_code = dict(labels)
    hits = [
        code
        for code, label in labels
        if len(code) == 10
        and label.startswith(stem)
        and label.endswith(tail)
        and re.fullmatch(rf"{re.escape(stem)}(?:\d*|본|제\d+)?{tail}", label)
    ]
    parents = {code[:5] for code in hits}
    if len(parents) != 1:
        return None
    parent = parents.pop()
    sigungu, sido = by_code.get(parent), by_code.get(parent[:2])
    if not sigungu:
        return None
    return f"{sido} {sigungu}" if sido else sigungu


def same_name_places(area: str, labels: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """생활권과 같은 이름의 읍면동이 있는 시군구를 찾는다.

    Returns:
        (시군구 코드 앞 5자리, '시도 시군구') 목록.
    """
    stem = area[:-1] if area.endswith("동") else area
    by_code = dict(labels)
    pattern = re.compile(rf"{re.escape(stem)}(?:\d*|본|제\d+)?(?:\d+가)?[동읍면]")
    out: dict[str, str] = {}
    for code, label in labels:
        if len(code) == 10 and pattern.fullmatch(label):
            sido, sigungu = by_code.get(code[:2], ""), by_code.get(code[:5], "")
            city = by_code.get(code[:4] + "0", "") if code[4] != "0" else ""
            out.setdefault(code[:5], " ".join(x for x in (sido, city, sigungu) if x))
    return list(out.items())


def also_text(name: str, also: list[str]) -> str:
    """같은 이름의 동이 다른 곳에도 있다는 안내 한 문장."""
    where = " · ".join(also[:3]) + (" 등" if len(also) > 3 else "")
    quoted = f"'{name}'"
    return f"{where}에도 {josa(quoted, '이가')} 있으니, 다른 곳이면 지역을 함께 말씀해 주세요."


def region_swap(q: dict, result: dict, labels: list[tuple[str, str]]) -> Swap | None:
    """읍면동을 속한 시군구로 바꾼다."""
    if result.get("status") != "unknown_region":
        return None
    name = str(result.get("region") or "")
    regions = q.get("regions") or []
    if not name or (regions != [name] and regions):
        return None
    parent = result.get("alternative") if q.get("sub_area") else dong_parent(name, labels)
    if not parent or "," in parent:
        return None
    short = parent.split()[-1]
    lead = f"'{name}' 같은 읍면동 단위 자료는 없어 {short} 값으로 답합니다."
    sub = q.get("sub_area") or []
    if len(sub) > 2 and sub[2]:
        quoted = f"'{name}'"
        lead = f"{josa(quoted, '을를')} {ro(f'{short} {name}')} 보고 {short} 값으로 답합니다. "
        lead += also_text(name, sub[2])
    change = {"regions": [parent], "sub_area": None}
    return Swap("지역", name, parent, change, lead, because="unknown_region")


def plan(q: dict, result: dict, dong_labels=None) -> Swap | None:
    if q.get("substituted") or result.get("status") == "ok":
        return None
    if swap := year_swap(q, result) or band_swap(q, result):
        return swap
    if result.get("status") == "unknown_region":
        labels = dong_labels() if callable(dong_labels) else (dong_labels or [])
        return region_swap(q, result, list(labels))
    return None


def mark(result: dict, swap: Swap) -> dict:
    """다시 계산한 결과에 바꾼 조건과 첫 문장을 단다."""
    result["changed_condition"] = swap.record()
    lead = result.get("lead")
    result["lead"] = f"{swap.lead} {lead}" if lead else swap.lead
    return result


def _parts(result: dict) -> list[dict]:
    if result.get("split"):
        return [leaf for part in result["split"] for leaf in _parts(part)]
    return [result]


def _same_change(a: dict, b: dict) -> bool:
    return all(a.get(k) == b.get(k) for k in ("name", "from", "to"))


def common_change(result: dict | None) -> dict | None:
    """답에서 바꾼 조건(changed_condition)을 찾는다.

    여러 값으로 나눈 답은 값마다 대안을 쓴다. 모든 값이 같은 조건을 같게 바꿨을 때만 그 조건을 주어
    바꾼 사실을 한 번만 쓰게 한다.
    """
    result = result or {}
    if cc := result.get("changed_condition"):
        return cc
    if not result.get("split"):
        return None
    changes = [p.get("changed_condition") for p in _parts(result)]
    if not changes or not all(changes) or not all(_same_change(changes[0], c) for c in changes):
        return None
    return changes[0]


def shared_lead(parts: list[dict]) -> str | None:
    """나눈 값들이 모두 같은 '바꾼 사실' 첫 문장을 가지면 그 문장 (답에 한 번만 쓴다)."""
    leads = [p.get("lead") for p in parts]
    if len(parts) > 1 and all(leads) and len(set(leads)) == 1:
        return leads[0]
    return None


def applied_conditions(parsed: dict, result: dict) -> dict:
    change = (result.get("changed_condition") or {}).get("applied")
    return {**parsed, **change} if change else parsed


def is_age_item(item: str) -> bool:
    """검색 항목이 연령 표현 하나뿐인가.

    '중년층' · '청년층'처럼 '층'이 붙은 말도 연령 묶음이다.
    """
    text = agegroup.native_to_digits(item).strip()
    span = agegroup.span(text)
    return bool(
        AGE_RANGE.fullmatch(text)
        or AGE_POINT.fullmatch(text)
        or (span and span.expr in (text, text.removesuffix("층")))
    )


def age_band_items(checks: dict) -> list[str]:
    """연령 구간만 맞지 않을 때 바꿔도 되는 검색 항목을 찾는다."""
    failed = [key for key, ok in checks.items() if ok is False]
    if checks.get("class:연령") is not True:
        return []
    items = []
    for key in failed:
        if not key.startswith("item:"):
            return []
        item = key.removeprefix("item:")
        if not is_age_item(item):
            return []
        items.append(item)
    return items


def table_band_swap(
    q: dict, checks: dict, bands: list[tuple[int, int | None]], name: str
) -> Swap | None:
    """연령 칸만 맞지 않는 후보 표에서 가장 가까운 구간으로 바꾼다."""
    if not age_band_items(checks or {}):
        return None
    result = {"status": "band_mismatch", "available_band_ranges": bands, "indicator": name}
    swap = band_swap(q, result)
    if swap is not None and swap.before == swap.after:
        return None
    return swap


def table_region_swap(q: dict, checks: dict, resolve, name: str) -> Swap | None:
    """지역 단위만 맞지 않는 후보 표에서 바로 위 지역으로 바꾼다."""
    failed = [k for k, ok in (checks or {}).items() if ok is False]
    regions = q.get("regions") or []
    if failed != ["region_level"] or len(regions) != 1:
        return None
    reg = resolve(regions[0], q.get("year"))
    if reg.get("status") != "ok" or reg.get("kind") != "시군구" or not reg.get("sido_name"):
        return None
    sido = reg["sido_name"]
    what = f"'{name}' 통계는" if name else "이 통계는"
    lead = f"{what} 시도 단위까지만 집계돼 {sido} 값으로 답합니다."
    shown = reg.get("display") or regions[0]
    return Swap("지역", shown, sido, {"regions": [sido]}, lead, because="region_level")


def mark_response(res: dict, swap: Swap) -> dict:
    """표 경로 응답(qa.answer 모양)에 바꾼 조건과 첫 문장을 단다."""
    result = res.setdefault("result", {})
    if isinstance(result, dict):
        result["changed_condition"] = swap.record()
        res["parsed"] = applied_conditions(res.get("parsed") or {}, result)
    answer = res.get("answer") or ""
    if not answer.startswith(swap.lead):
        res["answer"] = f"{swap.lead}\n{answer}" if answer else swap.lead
    return res
