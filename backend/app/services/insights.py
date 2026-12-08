"""인사이트 후보 계산 (보고서 · 통합판 exp/integrated-1206)

대화에서 조회한 엔진 칸(지역 · 시점 · 항목 · 값)을 모아, 사람이 표만 봐서는 놓치기 쉬운 발견을
코드가 계산하고 문장까지 쓴다. LLM 은 이 후보 중 주제에 맞는 것을 고르고 순서만 정한다
(숫자를 쓰지 않는다). 의견 · 원인 · 전망은 만들지 않는다: 값끼리의 비교만.

  facts_of(lookups)     조회 결과(엔진 result 모양) → 칸 목록 (지표 이름 · 지역 · 시점 · 항목 · 값)
  candidates(facts)     칸 목록 → 인사이트 후보 [{id, kind, statement, refs, score, ...}]

후보 종류
  change        한 계열의 처음 → 끝 변화 (꾸준히 같은 방향이면 함께 적음)
  cagr          연평균 증감률 (연 단위 시점 3개 이상)
  peak          가장 높았던 시점이 끝이 아님 (정점 이후 줄어듦)
  biggest_step  전년 대비 가장 많이 늘거나 준 시점 (구간 3개 이상)
  gap           같은 시점 두 지역의 차이 · 배수
  rank          같은 시점 세 지역 이상의 가장 높은 · 낮은 곳
  benchmark     전국 대비 (개수는 전국 중 비중, 비율 지표는 차이 · 배수)
  share         항목 구성비 (합계 항목이 있을 때)
  growth_rank   같은 지표 · 같은 기간 지역별 증감률 비교
  divergence    같은 지역 · 같은 기간 두 지표가 반대 방향
  rate_compare  같은 지역 · 같은 기간 두 지표가 같은 방향, 증감률 비교
"""

from __future__ import annotations

import re
from itertools import combinations
from typing import Any

from app.services.language.josa import josa, ro

# 개수 단위: 합 · 비중을 말할 수 있다. 돈(원)은 평균일 수 있어 넣지 않는다
COUNT_UNITS = (
    "명",
    "가구",
    "건",
    "개",
    "곳",
    "세대",
    "호",
    "천명",
    "천가구",
)
TOTAL_ITEMS = ("계", "합계", "전체", "총계", "소계", "총")
NATIONAL = ("전국",)
# 지역 비교에서 빼는 칸 (지역이 아님)
# 지역이 아닌 칸: 읍부 · 면부 · 동부는 시도 안의 행정 구역 종류 (지역 순위에 섞지 않는다)
NOT_REGION = ("국외", "미상", "기타", "해외", "불명", "읍부", "면부", "동부")
YEAR = re.compile(r"(19|20)\d{2}")
# 결과 이름에서 뗄 시도 이름 (시군구는 칸의 지역 이름과 맞을 때만 뗀다: '1인가구' · '고령인구' 보호)
PROVINCE_WORD = re.compile(
    r"^(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충청북|충청남|전라북|전라남|경상북|경상남"
    r"|충북|충남|전북|전남|경북|경남|제주)(?:특별시|광역시|특별자치시|특별자치도|도)?$|^전국$"
)
SCORE = {
    "divergence": 5,
    "benchmark": 4,
    "growth_rank": 4,
    "rate_compare": 4,
    "rank": 3,
    "gap": 3,
    "peak": 3,
    "share": 2,
    "change": 2,
    "cagr": 1,
    "biggest_step": 1,
    "value": 0,
}
MAX_VALUE_CANDIDATES = 12


# ---------------------------------------------------------------- 칸 모으기


def _num(text: str | None) -> float | None:
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", text or "")
    return float(m[0].replace(",", "")) if m else None


def indicator_name(label: str, regions: set[str]) -> str:
    """결과 이름에서 지역 · 연도를 뗀 지표 이름

    '경상남도 김해시 등록외국인 수' → '등록외국인 수'
    """
    words = []
    for w in (label or "").split():
        if (
            w in regions
            or any(w.endswith(r) or r.endswith(w) for r in regions if len(w) >= 2)
            or PROVINCE_WORD.match(w)
            or YEAR.fullmatch(w.rstrip("년"))
        ):
            continue
        words.append(w)
    return " ".join(words) or (label or "").strip()


def facts_of(lookups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """조회 결과들 → 칸 목록. lookup: {id, results: [{label, unit, cells: [...]}], sources}

    칸에 value · region · period · label 이 있으면 그대로, 없으면(대화 계층에 보여 준 모양)
    text 의 숫자와 where 의 첫 말을 쓴다.
    """
    out: list[dict[str, Any]] = []
    for lk in lookups:
        for r in lk.get("results") or []:
            # 검정 · 예측 결과(p값 · 예측값)는 관측값이 아니다 — 보고서의 따로 된 절로 (12/07)
            if r.get("method"):
                continue
            cells = r.get("cells") or []
            has_keys = any("region" in c or "period" in c for c in cells)
            regions = {str(c.get("region")) for c in cells if c.get("region")}
            if not has_keys:  # 대화 계층에 보여 준 모양(ref · where · text)만 있을 때
                regions = {(c.get("where") or "").split()[0] for c in cells if c.get("where")}
            name = indicator_name(r.get("label") or "", regions)
            for i, c in enumerate(cells, 1):
                value = c.get("value")
                if not isinstance(value, (int, float)):
                    value = _num(c.get("text"))
                if value is None:
                    continue
                where = (c.get("where") or "").split()
                if has_keys:  # 엔진 칸: 빈 지역("")은 지역 축이 없는 표 · 지역을 합친 결과
                    region, period, item = c.get("region"), c.get("period"), c.get("label")
                else:
                    region = where[0] if where else None
                    period = next((w for w in where if YEAR.search(w)), None)
                    item = " ".join(where[2:]) if len(where) > 2 else None
                out.append(
                    {
                        "ref": c.get("ref") or f"{lk.get('id')}#{i}",
                        "lookup": lk.get("id"),
                        "indicator": name,
                        "unit": r.get("unit") or "",
                        "region": str(region) if region else None,
                        "period": str(period) if period else None,
                        "item": str(item) if item not in (None, "") else None,
                        "value": float(value),
                        "text": c.get("text"),
                        "sources": lk.get("sources") or [],
                        # 결과의 칸이 일부만 담겼다 (엔진이 engine.cell_limit 칸만 보여 줌):
                        # 순위의 '가장 낮은 곳' · 전국보다 높은 곳의 수는 말할 수 없다
                        "partial": bool(r.get("more")),
                    }
                )
    return out


# ---------------------------------------------------------------- 숫자 · 말


RANK_UNITS = ("위", "순위", "등")
COUNT_NAME = re.compile(r"(수|건수|인구|인구수|가구|출생아|사망자)(\(.*\))?$")


def _is_count(unit: str, name: str = "") -> bool:
    """개수인가 (단위가 없으면 지표 이름 끝으로: '출생아 수')"""
    return unit in COUNT_UNITS or (not unit and bool(COUNT_NAME.search(name.strip())))


def _ro(text: str) -> str:
    """숫자 · 단위 뒤 '으로/로' ('%p' · '%' 는 '퍼센트(포인트)로' 로 읽는다)"""
    if text.endswith(("%", "%p", "‰")):
        return text + "로"
    return ro(text)


def _is_pct(unit: str) -> bool:
    return unit == "%"


def fmt(value: float, unit: str = "") -> str:
    if abs(value - round(value)) < 1e-9 and abs(value) >= 1:
        s = f"{round(value):,}"
    elif abs(value) >= 100:
        s = f"{value:,.1f}"
    else:
        s = f"{value:,.2f}".rstrip("0").rstrip(".")
    return f"{s}{unit}"


def _signed(value: float, unit: str) -> str:
    return ("+" if value > 0 else "") + fmt(value, unit)


def _diff_unit(unit: str) -> str:
    return "%p" if _is_pct(unit) else unit


def _period_word(p: str | None) -> str:
    if not p:
        return ""
    if re.fullmatch(r"(19|20)\d{2}", p):
        return f"{p}년"
    m = re.fullmatch(r"((?:19|20)\d{2})[.\-/ ]?(\d{1,2})", p)
    if m:
        return f"{m[1]}년 {int(m[2])}월"
    return p


def _period_key(p: str | None) -> tuple:
    nums = [int(x) for x in re.findall(r"\d+", p or "")]
    return tuple(nums) or (0,)


def _shape(p: str | None) -> str:
    """시점 모양: 연 · 월 · 분기 · 기타 (모양이 다른 시점은 한 계열로 잇지 않는다)"""
    p = (p or "").strip()
    if re.fullmatch(r"(19|20)\d{2}(?:년)?", p):
        return "year"
    if re.fullmatch(r"(19|20)\d{2}[.\-/ ]?(?:년\s*)?\d{1,2}(?:월)?", p):
        return "month"
    if "분기" in p or re.fullmatch(r"(19|20)\d{2}\s*Q[1-4]", p):
        return "quarter"
    return "other"


def _annual(periods: list[str]) -> bool:
    return all(re.fullmatch(r"(19|20)\d{2}(?:년)?", p or "") for p in periods)


def _up_down(diff: float, count: bool) -> str:
    if diff == 0:
        return "같습니다"
    if count:
        return "늘었습니다" if diff > 0 else "줄었습니다"
    return "높아졌습니다" if diff > 0 else "낮아졌습니다"


def _more(count: bool) -> str:
    return "많고" if count else "높고"


def _subject(f: dict) -> str:
    """'김해시 등록외국인 수' (항목이 합계가 아니면 항목도)"""
    parts = [f.get("region"), f["indicator"]]
    if f.get("item") and f["item"] not in TOTAL_ITEMS:
        parts.append(f"({f['item']})")
    return " ".join(p for p in parts if p)


# ---------------------------------------------------------------- 계열 · 단면


def _series(facts: list[dict]) -> dict[tuple, list[dict]]:
    """(지표, 단위, 지역, 항목) → 시점 순 칸 (시점 2개 이상만)"""
    groups: dict[tuple, dict[str, dict]] = {}
    for f in facts:
        if not f.get("period"):
            continue
        if f["unit"] in RANK_UNITS:
            continue
        key = (f["indicator"], f["unit"], f.get("region"), f.get("item"), _shape(f["period"]))
        groups.setdefault(key, {})[f["period"]] = f
    return {
        k: sorted(v.values(), key=lambda f: _period_key(f["period"]))
        for k, v in groups.items()
        if len(v) >= 2
    }


def _sections(facts: list[dict]) -> dict[tuple, list[dict]]:
    """(지표, 단위, 시점, 항목) → 지역별 칸 (지역 2개 이상만)"""
    groups: dict[tuple, dict[str, dict]] = {}
    for f in facts:
        if not f.get("region") or f["region"] in NOT_REGION or f["unit"] in RANK_UNITS:
            continue
        key = (f["indicator"], f["unit"], f.get("period"), f.get("item"))
        groups.setdefault(key, {})[f["region"]] = f
    keep = {k: list(v.values()) for k, v in groups.items() if len(v) >= 2}
    latest: dict[tuple, tuple] = {}
    for ind, unit, period, item in keep:
        k = (ind, unit, item)
        if k not in latest or _period_key(period) > _period_key(latest[k][2]):
            latest[k] = (ind, unit, period, item)
    return {k: keep[k] for k in latest.values()}


def _change(rows: list[dict]) -> dict[str, Any]:
    a, b = rows[0], rows[-1]
    diff = b["value"] - a["value"]
    steps = [y["value"] - x["value"] for x, y in zip(rows, rows[1:], strict=False)]
    out = {
        "from": a,
        "to": b,
        "diff": diff,
        "rate": (diff / abs(a["value"]) * 100) if a["value"] and not _is_pct(a["unit"]) else None,
        "steady": len(steps) >= 2 and (all(s > 0 for s in steps) or all(s < 0 for s in steps)),
        "steps": steps,
    }
    return out


# ---------------------------------------------------------------- 후보 만들기


def _end(text: str) -> str:
    return text if text.endswith(".") else text + "."


def _series_insights(rows: list[dict]) -> list[dict]:
    out = []
    unit, count = rows[0]["unit"], _is_count(rows[0]["unit"], rows[0]["indicator"])
    ch = _change(rows)
    a, b = ch["from"], ch["to"]
    subj = _subject(a)
    pa, pb = _period_word(a["period"]), _period_word(b["period"])
    if ch["diff"] == 0:
        text = f"{josa(subj, '은는')} {pa}과 {pb} 모두 {_ro(fmt(a['value'], unit))} 같습니다."
    else:
        rate = f"({ch['rate']:+.1f}%)" if ch["rate"] is not None else ""
        text = (
            f"{josa(subj, '은는')} {pa} {fmt(a['value'], unit)}에서 {pb} "
            f"{_ro(fmt(b['value'], unit))} {fmt(abs(ch['diff']), _diff_unit(unit))}{rate} "
            f"{_up_down(ch['diff'], count)}."
        )
        if ch["steady"]:
            text = text[:-1] + f" (그사이 {len(rows) - 1}개 구간 모두 같은 방향)."
    out.append(
        {
            "kind": "change",
            "statement": text,
            "refs": [a["ref"], b["ref"]],
            "rate": ch["rate"],
            "diff": ch["diff"],
            "steady": ch["steady"],
        }  # fmt: skip
    )
    if (
        len(rows) >= 3
        and _annual([r["period"] for r in rows])
        and a["value"] > 0
        and b["value"] > 0
    ):
        years = _period_key(b["period"])[0] - _period_key(a["period"])[0]
        if years >= 2 and not _is_pct(unit):
            cagr = ((b["value"] / a["value"]) ** (1 / years) - 1) * 100
            if abs(cagr) >= 0.05:
                out.append(
                    {
                        "kind": "cagr",
                        "statement": f"{pa}부터 {pb}까지 {subj}의 연평균 증감률은 "
                        f"{cagr:+.1f}%입니다.",
                        "refs": [a["ref"], b["ref"]],
                        "rate": cagr,
                    }
                )
    if len(rows) >= 3:
        inner = rows[1:-1]
        top, low = max(inner, key=lambda r: r["value"]), min(inner, key=lambda r: r["value"])
        if top["value"] > max(a["value"], b["value"]):
            ext, word = top, ("가장 많았던" if count else "가장 높았던")
        elif low["value"] < min(a["value"], b["value"]):
            ext, word = low, ("가장 적었던" if count else "가장 낮았던")
        else:
            ext = None
        if ext is not None:
            gap = b["value"] - ext["value"]
            if gap == 0:
                rel = "같습니다"
            elif count:
                rel = "많습니다" if gap > 0 else "적습니다"
            else:
                rel = "높습니다" if gap > 0 else "낮습니다"
            out.append(
                {
                    "kind": "peak",
                    "statement": f"{josa(subj, '이가')} {word} 시점은 {_period_word(ext['period'])}"
                    f"({fmt(ext['value'], unit)})이고, {josa(pb, '은는')} 그보다 "
                    f"{fmt(abs(gap), _diff_unit(unit))} {rel}.",
                    "refs": [ext["ref"], b["ref"]],
                }
            )
    if len(ch["steps"]) >= 3:
        i = max(range(len(ch["steps"])), key=lambda k: abs(ch["steps"][k]))
        step = ch["steps"][i]
        if step:
            if count:
                verb = "늘어난" if step > 0 else "줄어든"
            else:
                verb = "높아진" if step > 0 else "낮아진"
            out.append(
                {
                    "kind": "biggest_step",
                    "statement": f"{josa(subj, '이가')} 직전 시점보다 가장 많이 {verb} 때는 "
                    f"{_period_word(rows[i + 1]['period'])}"
                    f"({_signed(step, _diff_unit(unit))})입니다.",
                    "refs": [rows[i]["ref"], rows[i + 1]["ref"]],
                }
            )
    return out


def _section_insights(cells: list[dict]) -> list[dict]:
    out = []
    unit, count = cells[0]["unit"], _is_count(cells[0]["unit"], cells[0]["indicator"])
    when = _period_word(cells[0].get("period"))
    name = cells[0]["indicator"]
    if cells[0].get("item") and cells[0]["item"] not in TOTAL_ITEMS:
        name += f"({cells[0]['item']})"
    head = f"{when} {name}" if when else name
    partial = any(c.get("partial") for c in cells)
    nat = [c for c in cells if c["region"] in NATIONAL]
    local = [c for c in cells if c["region"] not in NATIONAL]
    if partial and len(local) > 3:
        nat = []  # 일부 칸만으로 '전국보다 높은 곳 N곳'을 세지 않는다
    if nat and len(local) > 3 and nat[0]["value"] and not count:
        base = nat[0]
        above = sorted((c for c in local if c["value"] > base["value"]), key=lambda c: -c["value"])
        below = [c for c in local if c["value"] < base["value"]]
        names = ", ".join(f"{c['region']}({fmt(c['value'], unit)})" for c in above[:5])
        more = " 등" if len(above) > 5 else ""
        text = (
            f"{head}에서 전국({fmt(base['value'], unit)})보다 높은 곳은 {len(local)}개 지역 중 "
            f"{len(above)}곳({names}{more}), 낮은 곳은 {len(below)}곳입니다."
            if above
            else f"{head}에서 비교한 {len(local)}개 지역 모두 "
            f"전국({fmt(base['value'], unit)}) 이하입니다."
        )
        out.append({"kind": "benchmark", "statement": text,
                    "refs": [base["ref"], *(c["ref"] for c in above[:5])]})  # fmt: skip
        nat = []
    for base in nat[:1]:
        for c in local:
            if not base["value"]:
                continue
            if count:
                share = c["value"] / base["value"] * 100
                text = (
                    f"{head}에서 {josa(c['region'], '은는')} {_ro(fmt(c['value'], unit))} "
                    f"전국({fmt(base['value'], unit)})의 {share:.1f}%입니다."
                )
            else:
                diff = c["value"] - base["value"]
                rel = "같습니다" if diff == 0 else ("높습니다" if diff > 0 else "낮습니다")
                text = (
                    f"{head}에서 {josa(c['region'], '은는')} {_ro(fmt(c['value'], unit))} "
                    f"전국({fmt(base['value'], unit)})보다 {fmt(abs(diff), _diff_unit(unit))} {rel}"
                    f" (전국의 {c['value'] / base['value']:.2f}배)."
                )
                if diff == 0:
                    text = (
                        f"{head}에서 {josa(c['region'], '은는')} 전국과 같은 "
                        f"{fmt(c['value'], unit)}입니다."
                    )
            out.append({"kind": "benchmark", "statement": text, "refs": [c["ref"], base["ref"]]})
    if len(local) == 2:
        hi, lo = sorted(local, key=lambda c: -c["value"])
        diff = hi["value"] - lo["value"]
        if diff:
            times = (
                f"({hi['value'] / lo['value']:.2f}배)"
                if lo["value"] > 0 and not _is_pct(unit)
                else ""
            )
            text = (
                f"{josa(head, '은는')} {hi['region']} {fmt(hi['value'], unit)}, {lo['region']} "
                f"{_ro(fmt(lo['value'], unit))} {josa(hi['region'], '이가')} "
                f"{fmt(diff, _diff_unit(unit))} {'많습니다' if count else '높습니다'}{times}."
            )
            text = text.replace("습니다(", "습니다 (")
            out.append({"kind": "gap", "statement": text, "refs": [hi["ref"], lo["ref"]]})
    elif len(local) >= 3 and not partial:
        ranked = sorted(local, key=lambda c: -c["value"])
        hi, lo = ranked[0], ranked[-1]
        word = ("가장 많은", "가장 적은") if count else ("가장 높은", "가장 낮은")
        out.append(
            {
                "kind": "rank",
                "statement": f"{josa(head, '은는')} 비교한 {len(local)}개 지역 중 {word[0]} 곳이 "
                f"{hi['region']}({fmt(hi['value'], unit)}), {word[1]} 곳이 {lo['region']}"
                f"({fmt(lo['value'], unit)})입니다.",
                "refs": [hi["ref"], lo["ref"]],
                "order": [c["region"] for c in ranked],
            }
        )
    return out


def _share_insights(facts: list[dict]) -> list[dict]:
    """같은 지표 · 지역 · 시점에서 합계 항목이 있으면 각 항목의 비중 (개수 단위만)"""
    groups: dict[tuple, list[dict]] = {}
    for f in facts:
        if f.get("item") and _is_count(f["unit"], f["indicator"]):
            groups.setdefault(
                (f["indicator"], f["unit"], f.get("region"), f.get("period")), []
            ).append(f)
    out = []
    for (name, unit, region, period), cells in groups.items():
        total = next((c for c in cells if c["item"] in TOTAL_ITEMS), None)
        parts = [c for c in cells if c is not total]
        if not total or not total["value"] or len(parts) < 2:
            continue
        top = max(parts, key=lambda c: c["value"])
        share = top["value"] / total["value"] * 100
        where = " ".join(x for x in (_period_word(period), region) if x)
        out.append(
            {
                "kind": "share",
                "statement": f"{where} {name} 중 {josa(top['item'], '이가')} "
                f"{_ro(fmt(top['value'], unit))} "
                f"전체({fmt(total['value'], unit)})의 {share:.1f}%를 차지해 가장 큽니다.",
                "refs": [top["ref"], total["ref"]],
            }
        )
    return out


def _cross_insights(series: dict[tuple, list[dict]]) -> list[dict]:
    """계열끼리: 같은 지표 · 기간 지역별 증감률 비교, 같은 지역 · 기간 지표끼리 방향 · 증감률"""
    changes = []
    for (name, unit, region, item, _), rows in series.items():
        ch = _change(rows)
        if ch["rate"] is None and not _is_pct(unit):
            continue
        if item and item not in TOTAL_ITEMS:
            name = f"{name}({item})"
        changes.append({"name": name, "unit": unit, "region": region, "item": item,
                        "span": (rows[0]["period"], rows[-1]["period"]), **ch})  # fmt: skip
    out = []
    # 같은 지표 · 같은 기간, 지역 여럿
    by_ind: dict[tuple, list[dict]] = {}
    for c in changes:
        by_ind.setdefault((c["name"], c["unit"], c["item"], c["span"]), []).append(c)
    for (name, unit, _item, span), cs in by_ind.items():
        cs = [c for c in cs if c["region"] not in NATIONAL] + [
            c for c in cs if c["region"] in NATIONAL
        ]
        if len(cs) < 2:
            continue
        key = (lambda c: c["diff"]) if _is_pct(unit) else (lambda c: c["rate"])
        ranked = sorted(cs, key=lambda c: -key(c))
        shown = ", ".join(
            f"{c['region']} {_signed(c['diff'], '%p')}"
            if _is_pct(unit)
            else f"{c['region']} {c['rate']:+.1f}%"
            for c in ranked
        )
        what = "변화폭" if _is_pct(unit) else "증감률"
        out.append(
            {
                "kind": "growth_rank",
                "statement": f"{_period_word(span[0])}부터 {_period_word(span[1])}까지 "
                f"{name}의 {what}은 "
                f"{shown} 순입니다.",
                "refs": [r for c in ranked for r in (c["from"]["ref"], c["to"]["ref"])],
            }
        )
    # 같은 지역 · 같은 기간, 지표 둘
    by_reg: dict[tuple, list[dict]] = {}
    for c in changes:
        by_reg.setdefault((c["region"], c["span"]), []).append(c)
    for (region, span), cs in by_reg.items():
        for x, y in combinations(cs, 2):
            if x["name"] == y["name"]:
                continue
            refs = [x["from"]["ref"], x["to"]["ref"], y["from"]["ref"], y["to"]["ref"]]
            head = f"{_period_word(span[0])}부터 {_period_word(span[1])}까지 {region or ''}".strip()

            def part(c: dict) -> str:
                if c["rate"] is not None:
                    return f"{c['name']} {c['rate']:+.1f}%"
                return f"{c['name']} {_signed(c['diff'], '%p')}"

            if x["diff"] * y["diff"] < 0:
                out.append(
                    {
                        "kind": "divergence",
                        "statement": f"{head} {part(x)}, {_ro(part(y))} 두 지표가 반대 방향으로 "
                        "움직였습니다.",
                        "refs": refs,
                    }
                )
            elif x["rate"] is not None and y["rate"] is not None and x["diff"] * y["diff"] > 0:
                fast, slow = sorted((x, y), key=lambda c: -abs(c["rate"]))
                verb = "빠르게 늘었습니다" if fast["diff"] > 0 else "빠르게 줄었습니다"
                out.append(
                    {
                        "kind": "rate_compare",
                        "statement": f"{head} {part(x)}, {_ro(part(y))} "
                        f"{josa(fast['name'], '이가')} {slow['name']}보다 {verb}",
                        "refs": refs,
                    }
                )
                out[-1]["statement"] += "."
    return out


def _value_insight(f: dict) -> dict:
    when = _period_word(f.get("period"))
    text = f.get("text") or fmt(f["value"], f["unit"])
    subj = " ".join(x for x in (when, _subject(f)) if x)
    return {"kind": "value", "statement": f"{josa(subj, '은는')} {text}입니다.", "refs": [f["ref"]]}


def candidates(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """인사이트 후보. 점수(score) 높은 순, id 는 i1, i2 …"""
    series = _series(facts)
    found: list[dict] = []
    for rows in series.values():
        found += _series_insights(rows)
    for cells in _sections(facts).values():
        found += _section_insights(cells)
    found += _share_insights(facts)
    found += _cross_insights(series)
    if not found:  # 비교할 것이 없는 답(값 하나 · 서로 다른 지표 하나씩): 값 소개만
        found = [_value_insight(f) for f in facts[:MAX_VALUE_CANDIDATES]]
    seen, out = set(), []
    for c in sorted(found, key=lambda c: -SCORE.get(c["kind"], 0)):
        if c["statement"] in seen:
            continue
        seen.add(c["statement"])
        out.append({"id": f"i{len(out) + 1}", "score": SCORE.get(c["kind"], 0), **c})
    return out
