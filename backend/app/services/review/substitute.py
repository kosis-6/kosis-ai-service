"""대안 답변: 답변 불가 대신 조건 하나를 가장 가까운 것으로 바꿔 값을 준다.

명세: docs/clarify_refusal_spec_2026-11-27.md '대안 답변 기능'
- 한 번에 조건 하나만 바꾼다 (연도 · 연령 구간 · 지역 단위)
- 첫 문장에서 무엇을 바꿨는지 밝힌다 (result["lead"])
- 바꾼 조건은 result["changed_condition"]에 남긴다 (화면 · 채점이 대안 답변으로 읽는 필드)

여기 함수는 계산하지 않는다. 결과(거절)와 질문 조건을 보고 '무엇으로 바꿀지'만 정한다.
"""

import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from app.services.language import agegroup
from app.services.language.josa import josa, ro

DONG_TABLE = "DT_1B04005N"  # 행정구역(읍면동)별 인구: 읍면동 → 시군구를 찾는 데 쓴다
DONG = re.compile(r"^([가-힣]{1,6}?)(?:\d*|본)?(동|읍|면)$")
RATE_WORDS = re.compile(r"율|률|비$|비율|지수|평균|중위|기대수명")
AGE_RANGE = re.compile(
    r"(?:만\s*)?(\d+)\s*(?:세|살)\s*(?:부터|에서)\s*(?:만\s*)?"
    r"(\d+)\s*(?:세|살)\s*(?:까지|사이)?"
)
AGE_POINT = re.compile(r"(?:만\s*)?\d+\s*(?:세|살)")


@dataclass
class Swap:
    name: str  # 연도 · 연령 · 지역
    before: str
    after: str
    change: dict[str, Any]  # 질문 조건(parsed)에 덮어쓸 값
    lead: str  # 답 첫 문장
    others: list[str] = field(default_factory=list)  # 다른 대안 (후속 버튼용)
    why: str = ""  # 바꾼 이유만 (follow가 이어 쓸 때)
    because: str = ""  # 바꾸게 된 원래 status (region_not_in_year · out_of_range …)
    first_because: str = ""  # 두 번 바꿨을 때 처음 바꾸게 된 status (follow)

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
    """그해에 없던 지역 → 생긴 해, 수록 기간 전 연도 → 첫해, 연간 자료가 아직 없는 해 → 월별
    자료가 공표된 달까지의 합. 월별 자료도 없는 미래 연도는 바꾸지 않는다"""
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
            # 연간 자료가 아직 없는 해: 월별 자료가 공표된 달까지의 합 (건수 지표만 lookup 이 단다)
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
    바꾸는 조건은 여전히 연도 하나다"""
    if first.name != "연도" or (second := year_swap(q, again)) is None:
        return None
    lead = (
        f"{first.why} 자료는 {second.after}부터 있어 {first.before} 대신 가장 가까운 "
        f"{second.after} 값으로 답합니다."
        if first.why
        else second.lead.replace(second.before, first.before)
    )
    # 두 번째로 바꾼 까닭(수록 기간 전)이 마지막 값을 정했으니 그 까닭을 남기고, 처음 까닭
    # (그해에 없던 지역)도 따로 둔다: 지표와 상관없이 참인 까닭이라 사전 답을 남길지 가른다
    return Swap(
        "연도",
        first.before,
        second.after,
        second.change,
        lead,
        because=second.because,
        first_because=first.because,
    )


OPEN_END = 100  # 'N세 이상' 구간의 끝으로 보는 나이


def _overlap(asked: tuple[int, int], band: tuple[int, int | None]) -> Fraction:
    """겹친 나이 수 ÷ 두 구간을 합친 나이 수. 'N세 이상'처럼 넓은 구간은 낮게 나온다"""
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
    """가장 많이 겹치는 구간. 같은 만큼 겹치는 구간이 여럿이면 건수는 이어 붙인 합,
    비율은 아래 구간.
    돌려주는 것: (고른 구간, 다른 후보 구간들)"""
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
    """표에 없는 연령 구간 → 가장 많이 겹치는 표의 구간"""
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
    """'반포동' → '서울특별시 서초구'. 읍면동별 인구 표의 지역 목록에서 같은 이름으로 시작하는
    읍면동을 찾고, 모두 한 시군구(코드 앞 5자리)에 있을 때만 그 시군구를 돌려준다"""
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
    """'중동' · '일산'과 같은 이름의 읍면동이 있는 시군구 → [(시군구 코드 5자리, '시도 시군구')].
    생활권 이름(qa.SUB_AREAS)이 다른 곳의 동 이름이기도 한지 본다"""
    stem = area[:-1] if area.endswith("동") else area
    by_code = dict(labels)
    pattern = re.compile(rf"{re.escape(stem)}(?:\d*|본|제\d+)?(?:\d+가)?[동읍면]")
    out: dict[str, str] = {}
    for code, label in labels:
        if len(code) == 10 and pattern.fullmatch(label):
            sido, sigungu = by_code.get(code[:2], ""), by_code.get(code[:5], "")
            city = by_code.get(code[:4] + "0", "") if code[4] != "0" else ""  # 일반구의 시
            out.setdefault(code[:5], " ".join(x for x in (sido, city, sigungu) if x))
    return list(out.items())


def also_text(name: str, also: list[str]) -> str:
    """같은 이름의 동이 다른 곳에도 있다는 안내 한 문장"""
    where = " · ".join(also[:3]) + (" 등" if len(also) > 3 else "")
    quoted = f"'{name}'"
    return f"{where}에도 {josa(quoted, '이가')} 있으니, 다른 곳이면 지역을 함께 말씀해 주세요."


def region_swap(q: dict, result: dict, labels: list[tuple[str, str]]) -> Swap | None:
    """읍면동 → 속한 시군구"""
    if result.get("status") != "unknown_region":
        return None
    name = str(result.get("region") or "")
    regions = q.get("regions") or []
    # 질문 이해가 그 동 하나를 뽑았거나, 지역을 비워 두고 계산이 질문 글에서 그 동을 찾았을 때
    # ('광교 인구'에서 HCX 가 지역을 비우면 대안 없이 "시군구로 다시 질문해 주세요"로 끝났다)
    if not name or (regions != [name] and regions):
        return None
    parent = result.get("alternative") if q.get("sub_area") else dong_parent(name, labels)
    if not parent or "," in parent:
        return None
    short = parent.split()[-1]
    lead = f"'{name}' 같은 읍면동 단위 자료는 없어 {short} 값으로 답합니다."
    sub = q.get("sub_area") or []
    if len(sub) > 2 and sub[2]:
        # 같은 이름의 동이 다른 곳에도 있다: 생활권으로 보고 답했다고 밝힌다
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
    """다시 계산한 결과에 바꾼 조건과 첫 문장을 단다"""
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
    """답에서 바꾼 조건 (changed_condition). 여러 값으로 나눈 답(지표 여럿 · 남녀 따로)은 값마다
    대안 답변을 하므로, 모든 값이 같은 조건을 같게 바꿨을 때 그 조건 (바꾼 사실을 한 번만 쓰고
    판정도 알 수 있게)"""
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
    """나눈 값들이 모두 같은 '바꾼 사실' 첫 문장을 가지면 그 문장 (답에 한 번만 쓴다)"""
    leads = [p.get("lead") for p in parts]
    if len(parts) > 1 and all(leads) and len(set(leads)) == 1:
        return leads[0]
    return None


def applied_conditions(parsed: dict, result: dict) -> dict:
    change = (result.get("changed_condition") or {}).get("applied")
    return {**parsed, **change} if change else parsed


def is_age_item(item: str) -> bool:
    """검색 항목이 연령 표현 하나뿐인가. '중년층' · '청년층'처럼 '층'이 붙은 말도 연령 묶음이다"""
    text = agegroup.native_to_digits(item).strip()
    span = agegroup.span(text)
    return bool(
        AGE_RANGE.fullmatch(text)
        or AGE_POINT.fullmatch(text)
        or (span and span.expr in (text, text.removesuffix("층")))
    )


def age_band_items(checks: dict) -> list[str]:
    """연령 구간만 맞지 않은 경우 바꿔도 되는 검색 항목을 돌려준다."""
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
    """표 경로: 후보 표가 연령 칸만 ✘ (연령 분류는 있음) → 표의 가장 가까운 구간"""
    # 안 맞은 칸이 모두 연령 칸일 때만 ('미혼' 칸이 ✘면 연령 대안이 아니다)
    if not age_band_items(checks or {}):
        return None
    result = {"status": "band_mismatch", "available_band_ranges": bands, "indicator": name}
    swap = band_swap(q, result)
    if swap is not None and swap.before == swap.after:
        return None  # 물은 구간이 표에 있다: 연령 문제가 아니다 ('25~29세 → 25~29세')
    return swap


def table_region_swap(q: dict, checks: dict, resolve, name: str) -> Swap | None:
    """표 경로: 후보 표가 지역 단위만 ✘ → 바로 위 지역 (시군구 → 시도)"""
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
    """표 경로 응답(qa.answer 모양)에 바꾼 조건과 첫 문장을 단다"""
    result = res.setdefault("result", {})
    if isinstance(result, dict):
        result["changed_condition"] = swap.record()
        res["parsed"] = applied_conditions(res.get("parsed") or {}, result)
    answer = res.get("answer") or ""
    if not answer.startswith(swap.lead):
        res["answer"] = f"{swap.lead}\n{answer}" if answer else swap.lead
    return res
