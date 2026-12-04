"""복합 계산의 적용 조건, 근거와 응답을 구성한다."""

from __future__ import annotations

from typing import Any

from app.services.calculation import composite, plan_exec
from app.services.calculation.plan_exec import Table
from app.services.language.josa import josa

# ---------------------------------------------------------------- 답 모양
COND_WORDS = {
    "ge": "{v} 이상", "gt": "{v} 초과", "le": "{v} 이하", "lt": "{v} 미만",
    "above": "{v}보다 높은", "below": "{v}보다 낮은",
    "top_pct": "상위 {v}%", "bottom_pct": "하위 {v}%",
}  # fmt: skip


def _cond_text(cond: dict, unit: str | None, base: tuple | None = None, every: bool = False) -> str:
    from app.services import qa

    key, val = next(iter(cond.items()))
    if key in ("ge", "gt", "le", "lt"):
        val = qa._val(float(val), unit or "")  # 답의 값과 같은 꼴 (단위 · 자릿수)
    elif key in ("above", "below") and base and base[1] is not None:
        val = f"{base[0]}({_num(base[1], unit)})"
    text = COND_WORDS.get(key, "{v}").format(v=val)
    return f"매년 {text}" if every else text


def _assumed(steps: list[dict], tables: list[Table]) -> list[str]:
    """'많은 편 · 적은 축'처럼 기준 숫자가 없어 계획이 정한 기준을 밝히는 문장"""
    out = []
    for step, t in zip(steps, tables, strict=False):
        if step.get("op") != "rank" or not step.get("assumed"):
            continue
        side = "적은" if step.get("ascending") else "많은"
        total = t.meta.get("total_regions")
        among = f"{total}곳 중 " if total else ""
        out.append(f"질문에 정해진 기준이 없어 {among}값이 {side} {len(t.rows)}곳으로 보았습니다")
    return out


def _is_sido(name: str) -> bool:
    from app.services.statistics import indicators

    return name == composite.NATION or indicators.resolve_region(name).get("kind") == "시도"


def up_region(name: str) -> str | None:
    """지역이 속한 시도 이름 (시도면 그대로, 모르면 None). plan_exec 의 parent 연산이 쓴다"""
    from app.services.statistics import indicators

    r = indicators.resolve_region(name)
    if r.get("status") != "ok":
        return None
    return r.get("region_name") if r.get("kind") == "시도" else r.get("sido_name")


def _listed(steps: list[dict], k: Any) -> dict | None:
    """답 step 이 앞 step 이 고른 지역들의 값(get regions from_step)이면 무엇으로 고른 지역인지.
    순위로 보이면 판정이 "값을 물었는데 순위로 답함"으로 건다"""
    if not isinstance(k, int) or not (0 <= k < len(steps)):
        k = len(steps) - 1
    s = steps[k]
    regs = s.get("regions")
    if s.get("op") != "get" or not isinstance(regs, dict):
        return None
    src = steps[regs["from_step"]]
    if src.get("op") == "parent" and isinstance(src.get("of"), int):
        what = str(steps[src["of"]].get("why") or "앞에서 고른 지역")
        return {"by": f"{josa(what, '이가')} 속한 시도"}
    return {"by": str(src.get("why") or "앞에서 고른 지역")}


def _parents(tables: list[Table]) -> list[str]:
    """parent 연산이 묶은 시군구 → 시도 ('속한 시도: 경기도(화성시 · 평택시)')"""
    out = []
    for t in tables:
        if members := t.meta.get("parent"):
            each = ", ".join(f"{s}({' · '.join(m[:5])})" for s, m in members.items())
            out.append(f"속한 시도: {each}")
    return out


def _times(tables: list[Table]) -> list[str]:
    """시점 맞추기 안내 (plan_exec 의 meta aligned · mixed)"""
    out = []
    for t in tables:
        if a := t.meta.get("aligned"):
            each = ", ".join(f"{k} {v}년" for k, v in a["latest"].items())
            out.append(
                f"두 자료가 함께 있는 가장 최근 해인 {a['year']}년 값으로 맞춰 계산했습니다 "
                f"(가장 최근 자료: {each})"
            )
        if m := t.meta.get("mixed"):
            each = ", ".join(f"{josa(k, '은는')} {v}년" for k, v in m.items())
            out.append(f"두 자료에 함께 있는 해가 없어 {each} 값으로 계산했습니다")
    return out


def _years(years) -> list[str]:
    """계획의 years (구간 "2016~2020" 은 그 사이 해로). 틀린 구간은 검증이 따로 잡는다"""
    try:
        return plan_exec.expand_years(list(years or []))
    except ValueError:
        return list(years or [])


def _result(table: Table, getter: composite.Getter, level: str) -> dict:
    period = table.periods()[-1] if table.periods() else (table.meta.get("period") or "latest")
    src = getter.sources[0] if getter.sources else {}
    extra = [s for s in getter.sources[1:] if s.get("tbl_id") != src.get("tbl_id")]
    base: dict[str, Any] = {
        "status": "ok",
        "indicator": table.label or table.indicator or "",
        "unit": table.unit or "",
        "year": int(period) if period.isdigit() else None,
        # 기존 답 문장은 as_of 또는 year 로 시점을 적는다 ("2020→2025" 같은 구간은 as_of 로)
        "as_of": None if period.isdigit() else period.replace("→", "년→") + "년",
        "kind": "composite",
        "notes": [],
        **src,
    }
    seen = set()
    base["extra_sources"] = [
        s for s in extra if s.get("tbl_id") not in seen and not seen.add(s.get("tbl_id"))
    ]
    regions = table.regions()
    if table.meta.get("every") and len(ps := table.periods()) > 1:
        # 매년 조건: 한 해 값만 보이면 판정이 "한 해만 봤다"고 건다. 기간과 해마다 값을 보인다
        base["year"], base["as_of"] = None, f"{ps[0]}~{ps[-1]}년"
        base["notes"].append(
            "해마다 값: "
            + "; ".join(
                f"{r} " + ", ".join(f"{p}년 {_num(table.rows[r].get(p), table.unit)}" for p in ps)
                for r in regions[:10]
            )
        )
    if (cond := table.meta.get("cond")) is not None:
        # 조건 걸러내기 결과 (filter): 순위가 아니다 (순위로 실으면 판정이 "걸러야 하는데 상위
        # N곳 순위로 답함"으로 거절하고, 0곳이면 "순위를 매길 자료가 없습니다"가 된다).
        # 문장은 뒤에 LLM 이 맡을 것이라 표시(filtered)와 조건 · 개수만 싣는다
        regions = sorted(regions, key=lambda r: (table.single(r) is None, -(table.single(r) or 0)))
        return {
            **base,
            "filtered": {
                "cond": _cond_text(
                    cond, table.unit, table.meta.get("base"), bool(table.meta.get("every"))
                ),
                "count": len(regions),
                "total": table.meta.get("total_regions") or len(regions),
            },
            "ranking": [{"rank": None, "region": r, "value": table.single(r)} for r in regions],
            "order": "높은 순",
            "level": level,
            "total_regions": table.meta.get("total_regions") or len(regions),
        }
    if (pair := table.meta.get("scalar")) is not None:
        # 값 하나끼리 계산 ('상위 3곳 평균 − 최하위'): 두 값을 함께 밝힌다
        unit = pair.get("unit")
        base["notes"].append(
            " · ".join(f"{name} {_num(v, unit)}" for name, v in (pair["a"], pair["b"]))
        )
    if (agg := table.meta.get("agg")) and agg.get("over") == "regions" and not agg.get("single"):
        members = agg.get("members") or []
        base["notes"].append(f"{plan_exec.AGG_KO[agg['how']]}을 낸 지역: {', '.join(members)}")
        if skipped := agg.get("skipped"):
            # 전체 지역을 모을 때 그해 값이 없는 지역(출범 전 등)은 빼고 모았다는 것을 밝힌다
            base["notes"].append(f"자료가 없어 빼고 계산한 지역: {', '.join(skipped)}")
    if len(regions) == 1 and table.order is None:
        r = regions[0]
        return {**base, "region": r, "value": table.single(r)}
    if table.order is None:
        # 순위 step 이 아닌 결과(여러 지역의 변화 · 비율)는 값이 큰 순으로 보여 준다
        regions = sorted(regions, key=lambda r: (table.single(r) is None, -(table.single(r) or 0)))
    # 값이 없는 지역(두 지표의 차이에서 한쪽이 없음)은 순위를 매길 수 없다: 순위에 넣지 않고 따로
    unranked = [r for r in regions if table.single(r) is None]
    items = _ranked(
        [r for r in regions if r not in unranked], table, bool(table.meta.get("ascending"))
    )
    out = {
        **base,
        "ranking": items,
        "order": "낮은 순" if table.meta.get("ascending") else "높은 순",
        "level": level,
        "total_regions": table.meta.get("total_regions") or len(items),
    }
    if unranked:
        out["unranked"] = unranked
    return out


def _ranked(regions: list[str], table: Table, ascending: bool) -> list[dict]:
    """순위 목록. 값이 같은 지역은 같은 순위(공동)로: 격차 2.71세 두 곳이 1 · 2위로 갈리지 않게"""
    items = []
    for r in regions:
        v = table.single(r)
        better = [
            x for x in regions if (w := table.single(x)) is not None and v is not None
            and ((w < v) if ascending else (w > v))
        ]  # fmt: skip
        items.append({"rank": len(better) + 1, "region": r, "value": v})
    return items


def _lead(all_tables: list[Table], steps: list[dict], with_: list[int]) -> list[str]:
    out = []
    for k in with_:
        if not (0 <= k < len(all_tables)):
            continue
        t, s = all_tables[k], steps[k]
        regs = t.regions()
        if not regs or t.meta.get("parent"):
            continue  # parent 는 값이 없다: 묶인 시군구는 _parents 가 밝힌다
        what = plan_exec.describe_step(s, t)
        shown = ", ".join(f"{r}({_cell(t, r)})" for r in regs[:10])
        out.append(f"{what}: {shown}")
    return out


def _num(v: float | None, unit: str | None) -> str:
    if v is None:
        return "-"
    text = f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"
    return f"{text}{unit or ''}"


def _cell(t: Table, region: str) -> str:
    """지역 값 한 칸. 변화 표면 '전 → 후 (+변화)'까지"""
    v = t.single(region)
    if (ft := t.meta.get("from_to", {}).get(region)) and v is not None:
        a, b = ft
        u = t.meta.get("from_to_unit")
        return f"{_num(a, u)} → {_num(b, u)} ({'+' if v > 0 else ''}{_num(v, t.unit)})"
    return _num(v, t.unit)
