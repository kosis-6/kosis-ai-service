"""칸 지정 → DB에서 값 읽기 → Frame (결정 B1 · B2 · B3 · B4 · B7). LLM을 부르지 않는다. 동기 함수.

칸 지정(CellSpec)은 칸 고르기 노드가 만든다: 표 · 항목 · 축마다 칸(code_key) · 축마다 합칠지(sum)
따로 둘지(each) · 시점 꼴 · 칸 표시(합계/소계/기타).
- 모든 분류 축에 칸이 있어야 한다 (안 정한 축이 있으면 FetchError — 칸 고르기가 다시 고름)
- 합칠 축에 상위 칸과 그 아래 칸이 같이 있으면 겹침 → FetchError (B3)
- 비공개(X) = 값 없음 → 그 칸 못 냄 (B1). 없음(-) = 더할 때 0, 그것만 있으면 '해당 없음' (B2)
- 시점: period.resolve (없는 시점 하나는 가장 가까운 시점 + changed, B4)
- 단위: 천 명 → 명처럼 기본 단위로 (B7)
"""

from __future__ import annotations

import itertools
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date

from app.askflow.exec import catalog, units
from app.askflow.exec.frame import Frame, Key
from app.askflow.plan import period as P
from app.core.stats_db import rows

GRAIN_SE = {"year": ("A", "F"), "month": ("M",), "quarter": ("Q",)}


class FetchError(ValueError):
    """칸 지정이 잘못됨 — 칸 고르기에 이유를 돌려준다"""


@dataclass
class CellSpec:
    table: str
    item: int  # 항목 code_key
    axes: dict[int, list[int]]  # 축 번호 → code_key 목록
    period: dict  # 시점 꼴
    kind: str = "count"
    each: set[int] | None = None  # 칸을 따로 둘 축. None = 지역 축만 따로, 빈 집합 = 모두 더함
    roles: dict[int, str] = field(default_factory=dict)  # code_key → total|subtotal|other|detail
    # 표 메타에 단위가 없을 때 칸 고르기 LLM 이 항목 · 칸 이름에서 읽은 단위 (12/07, 코드가 이름을
    # 잘라 읽지 않음). 메타에 단위가 있으면 메타가 먼저
    unit: str | None = None
    # 항목 축의 칸 여럿을 따로 볼 때(종교별 · 이혼 사유별처럼 분류가 항목 축에 있는 표)의 항목
    # code_key 들. item 은 첫 항목 (12/07 세진: 항목 하나만 읽어 순위가 '1위' 하나로 나옴)
    items: tuple[int, ...] = ()


@dataclass
class Fetched:
    frame: Frame
    resolved: P.Resolved
    prd_se: str


def check(spec: CellSpec) -> list[str]:
    """실행 전에 칸 지정을 본다 (값은 안 읽고, 칸에 값이 있는지만 본다).
    항목이 여럿이면 항목마다 본다"""
    if len(spec.items) > 1:
        return list(dict.fromkeys(e for one in _per_item(spec) for e in check(one)))
    ax = {a.dim: a for a in catalog.axes(spec.table)}
    if not ax:
        return [f"표 {spec.table}: 적재되지 않았거나 칸 정보 없음"]
    errors = []
    items = {c.key for c in ax[0].codes} if 0 in ax else set()
    if spec.item not in items:
        errors.append(f"항목 {spec.item}: 이 표의 항목이 아님")
    for dim, a in ax.items():
        if dim == 0:
            continue
        chosen = spec.axes.get(dim) or []
        if not chosen:
            errors.append(f"축 '{a.name}': 칸을 정하지 않음 (합계면 합계 칸을 고를 것)")
            continue
        known = {c.key: c for c in a.codes}
        bad = [k for k in chosen if k not in known]
        if bad:
            errors.append(f"축 '{a.name}': 이 축에 없는 칸 {bad}")
            continue
        have = catalog.cells_with_values(spec.table, spec.item, dim)
        empty = [k for k in chosen if have and k not in have]  # 값을 못 읽었으면(빈 집합) 보지 않음
        if empty and len(empty) == len(
            chosen
        ):  # 고른 칸이 모두 비어 있음 (일부만 비면 빠진 칸으로 알림)
            kids = {
                known[k].name: [c.name for c in a.codes if c.path.startswith(known[k].path + " > ")]
                for k in empty
            }
            hint = "; ".join(f"'{n}' 아래 칸 {v[:8]}" for n, v in kids.items() if v)
            errors.append(
                f"축 '{a.name}': 고른 칸 {[known[k].name for k in empty]}에는 값이 없음"
                + (f" — 값은 아래 칸에 있음 ({hint}) · 아래 칸들을 고를 것" if hint else "")
            )
            continue
        if dim not in _each(spec, ax):
            paths = [known[k].path for k in chosen]
            for p in paths:
                inner = [q for q in paths if q != p and q.startswith(p + " > ")]
                if inner:
                    errors.append(f"축 '{a.name}': '{p}'와 그 아래 칸 {inner}를 같이 더하면 겹침")
    return errors


def _each(spec: CellSpec, ax: dict) -> set[int]:
    if spec.each is not None:
        return spec.each
    return {d for d, a in ax.items() if a.is_region}


ITEM_READERS = 4  # 항목 여럿을 동시에 읽는 스레드 수 (DB 연결 풀 안)
LATEST_FALLBACK_STEPS = 3  # 최신 시점 값이 비었을 때 거슬러 올라갈 시점 수


def _per_item(spec: CellSpec) -> list[CellSpec]:
    return [replace(spec, item=k, items=()) for k in dict.fromkeys(spec.items)]


def fetch(spec: CellSpec, today: date | None = None) -> Fetched:
    """칸 값을 읽는다. 항목이 여럿이면 항목마다 읽어 칸 이름에 항목 이름을 붙여 합친다"""
    if len(spec.items) > 1:
        return _fetch_items(spec, today)
    return _fetch_latest(spec, today)


def _fetch_items(spec: CellSpec, today: date | None) -> Fetched:
    """항목마다 따로 읽은 값을 한 Frame 으로 (12/07 세진). 값은 고치지 않는다 — 칸 이름에 항목
    이름을 붙여 순위 · 합 같은 연산이 항목끼리 계산하게 할 뿐. 단위가 다른 항목은 합치지 않는다"""
    ax = {a.dim: a for a in catalog.axes(spec.table)}
    names = {c.key: c.name for c in ax[0].codes} if 0 in ax else {}
    one = _per_item(spec)
    # 항목마다 DB 읽기를 동시에 (이미 작업 스레드 안이라 작은 스레드 묶음으로). 순서는 항목 순서
    with ThreadPoolExecutor(max_workers=min(ITEM_READERS, len(one))) as pool:
        read = list(pool.map(lambda k: _fetch_latest(k, today), one))
    parts = [(k.item, got) for k, got in zip(one, read, strict=True)]
    base = parts[0][1]
    cells: dict[Key, float | None] = {}
    missing: list[str] = []
    source: list[str] = []
    changed: list[str] = []
    for item, got in parts:
        name = names.get(item, str(item))
        if got.frame.unit != base.frame.unit:
            missing.append(
                f"{name}: 단위({got.frame.unit})가 다른 항목({base.frame.unit})과 달라 뺌"
            )
            continue
        for k, v in got.frame.cells.items():
            cells[Key(k.region, k.period, " · ".join(x for x in (k.label, name) if x))] = v
        missing += [f"{name}: {m}" for m in got.frame.missing]
        source += [x for x in got.frame.source if x not in source]
        if got.resolved.changed:
            changed.append(f"{name}: {got.resolved.changed}")
    frame = Frame(
        cells,
        kind=base.frame.kind,
        unit=base.frame.unit,
        digits=max(g.frame.digits or 0 for _, g in parts),
        roles=base.frame.roles,
        missing=missing,
        source=source,
    )
    periods = sorted({k.period for k in cells})
    resolved = P.Resolved(
        base.resolved.grain,
        periods or base.resolved.periods,
        missing=base.resolved.missing,
        note=base.resolved.note,
        changed=" / ".join(dict.fromkeys(changed)) or None,
    )
    return Fetched(frame, resolved, base.prd_se)


def _fetch_latest(spec: CellSpec, today: date | None = None) -> Fetched:
    """칸 값을 읽는다. '최신'(latest)을 물었는데 최신 시점 값이 모두 비어 있으면
    (아직 공표 전 '-' · 비공개 · 줄 없음) 직전 시점으로 내려가 다시 읽고 changed 에 밝힌다 (12/06).
    사용자가 말한 시점(year · last_year 등)은 내려가지 않는다 — 그 시점이 없다는 것을 그대로 알린다."""
    got = _fetch_once(spec, today)
    if spec.period.get("kind") != "latest" or not got.resolved.periods or _has_value(got):
        return got
    first = got.resolved.periods[0]
    have = catalog.periods(spec.table, spec.item).get(got.prd_se) or []
    for p in sorted((x for x in have if x < first), reverse=True)[:LATEST_FALLBACK_STEPS]:
        older = _fetch_once(replace(spec, period=_exact(p, got.resolved.grain)), today)
        if _has_value(older):
            older.resolved.changed = (
                f"최신 시점 {first} 값이 아직 없어(해당 없음 · 비공개 · 미공표) 직전 시점 {p} 값"
            )
            older.resolved.missing = [first]
            return older
    # 월 값이 몇 달째 비어 있으면(예: 주민등록 '전라남도'는 2026년 7월 광주와 통합돼 6월에 끝남)
    # 연간 최신 값으로 한 번 더 (12/07 세진). 바꾼 것은 changed 에 밝힌다
    if got.resolved.grain == "month":
        annual = _fetch_once(replace(spec, period={"kind": "latest", "grain": "year"}), today)
        if annual.resolved.grain == "year" and _has_value(annual):
            year = annual.resolved.periods[0] if annual.resolved.periods else None
            annual.resolved.changed = (
                f"최신 달 {first} 값이 없어(해당 없음 · 비공개 · 미공표) 연간 최신 {year}년 값"
            )
            annual.resolved.missing = [first]
            return annual
    return got


def _has_value(got: Fetched) -> bool:
    return any(v is not None for v in got.frame.cells.values())


def _exact(p: int, grain: str) -> dict:
    """시점 하나를 정확히 가리키는 꼴 (연간 2024 · 월별 202410)"""
    if grain == "month":
        return {"kind": "month", "year": p // 100, "month": p % 100}
    return {"kind": "year", "year": p}


def _fetch_once(spec: CellSpec, today: date | None = None) -> Fetched:
    if errors := check(spec):
        raise FetchError("; ".join(errors))
    today = today or date.today()
    ax = {a.dim: a for a in catalog.axes(spec.table)}
    have = {se: list(ps) for se, ps in catalog.periods(spec.table, spec.item).items()}
    res = P.resolve(spec.period, have, today)
    se = next((s for s in GRAIN_SE.get(res.grain, ("A",)) if have.get(s)), "A")
    names = {c.key: c for a in ax.values() for c in a.codes}
    each = _each(spec, ax)
    label = _labels(spec, ax, names, each)
    where = ["tbl_key = ?", "item_key = ?", "prd_se = ?", "period = any(?)"]
    params: list = [catalog.tbl_key(spec.table), spec.item, se, list(res.periods)]
    for dim, keys in sorted(spec.axes.items()):
        where.append(f"c{dim} = any(?)")
        params.append(list(keys))
    got = (
        rows(
            "select period, value, flag, c1, c2, c3, c4, c5 from raw.stat_value where "
            + " and ".join(where),
            params,
        )
        if res.periods
        else []
    )

    item_name = names[spec.item].name
    factor, unit = units.to_base(catalog.units(spec.table).get(item_name, "") or spec.unit or "")
    acc: dict[Key, dict] = {}
    for r in got:
        key = _key(r, each, label, ax)
        a = acc.setdefault(key, {"sum": 0.0, "n": 0, "x": 0, "dash": 0, "digits": 0})
        if r["flag"] == "X" or (r["value"] is None and r["flag"] != "-"):
            a["x"] += 1
        elif r["flag"] == "-":
            a["dash"] += 1
        else:
            a["sum"] += float(r["value"]) * factor
            a["n"] += 1
            a["digits"] = max(a["digits"], _decimals(r["value"]))
    cells: dict[Key, float | None] = {}
    missing = [f"{p}: 표에 없는 시점" for p in res.missing if not res.changed]
    # 더할 칸 수 = 합치는 축마다 고른 칸 수의 곱. 일부만 있으면 그 합은 틀린 값 → 못 냄 (12/05 점검)
    expected = 1
    for dim, keys in spec.axes.items():
        if dim not in each:
            expected *= len(keys)
    for k, a in sorted(acc.items()):
        seen = a["n"] + a["dash"] + a["x"]
        if a["x"]:
            cells[k] = None
            missing.append(f"{_name(k)}: 비공개(X) 칸 {a['x']}개가 있어 값을 낼 수 없음")
        elif a["n"] == 0:
            cells[k] = None
            missing.append(f"{_name(k)}: 해당 없음(-)")
        elif seen < expected:
            cells[k] = None
            missing.append(f"{_name(k)}: 더할 칸 {expected}개 중 {seen}개만 있어 값을 낼 수 없음")
        else:
            cells[k] = a["sum"]
    for k in _expected_keys(spec, each, label, res.periods, ax):
        if k not in acc:  # 고른 칸인데 그 시점에 줄이 아예 없음 — 조용히 빠지지 않게
            cells[k] = None
            missing.append(f"{_name(k)}: 표에 값이 없음")
    digits = max((a["digits"] for a in acc.values()), default=0) if factor == 1 else 0
    roles = {
        label.get(k) or _label_of(names[k], ax): r for k, r in spec.roles.items() if k in names
    }
    frame = Frame(
        cells,
        kind=spec.kind,
        unit=unit,
        digits=digits,
        roles=roles,
        missing=missing,
        source=[_source(spec, ax, names, res, se)],
    )
    return Fetched(frame, res, se)


def _labels(spec: CellSpec, ax: dict, names: dict, each: set[int]) -> dict[int, str]:
    """따로 둘 칸의 이름. 지역은 표준 이름(표마다 다른 이름을 맞춤, 12/05 점검), 겹치면 경로"""
    std = catalog.region_names(spec.table)
    out: dict[int, str] = {}
    for dim in each:
        if dim not in ax:
            continue
        keys = [k for k in spec.axes.get(dim) or [] if k in names]
        if ax[dim].is_region:
            first = {
                k: std.get(k) or (names[k].path if _dup(names[k], ax[dim]) else names[k].name)
                for k in keys
            }
            counts: dict[str, int] = {}
            for v in first.values():
                counts[v] = counts.get(v, 0) + 1
            out.update({k: (names[k].path if counts[v] > 1 else v) for k, v in first.items()})
        else:
            out.update({k: names[k].name for k in keys})
    return out


def _key(r: dict, each: set[int], label: dict[int, str], ax: dict) -> Key:
    region, labels = "", []
    for dim in sorted(d for d in ax if d):
        if dim not in each:
            continue
        name = label.get(r.get(f"c{dim}"))
        if name is None:
            continue
        if ax[dim].is_region and not region:
            region = name
        else:
            labels.append(name)
    return Key(region, int(r["period"]), " · ".join(labels))


def _expected_keys(spec: CellSpec, each: set[int], label: dict[int, str], periods, ax) -> list[Key]:
    """고른 칸 × 시점마다 있어야 할 Key (_key 와 같은 규칙: 첫 지역 축 + 나머지 따로 축의 조합)"""
    dims = sorted(d for d in each if d in ax and spec.axes.get(d))
    region_dim = next((d for d in dims if ax[d].is_region), None)
    others = [d for d in dims if d != region_dim]
    regions = [label.get(k, "") for k in spec.axes[region_dim]] if region_dim else [""]
    combos = [
        " · ".join(c)
        for c in itertools.product(*([label.get(k, "") for k in spec.axes[d]] for d in others))
    ]
    return [Key(r, int(p), o) for r in regions for p in periods for o in combos or [""]]


def _dup(code: catalog.Code, axis: catalog.Axis) -> bool:
    return sum(1 for c in axis.codes if c.name == code.name) > 1


def _label_of(code: catalog.Code, ax: dict) -> str:
    axis = next((a for a in ax.values() if code in a.codes), None)
    return code.path if axis and axis.is_region and _dup(code, axis) else code.name


def _decimals(v) -> int:
    text = f"{v}"
    return len(text.split(".")[1].rstrip("0")) if "." in text else 0


def _name(k: Key) -> str:
    return " · ".join(str(x) for x in (k.region, k.period or "", k.label) if x)


def _source(spec, ax, names, res, se) -> str:
    parts = [f"{spec.table} · {names[spec.item].name}"]
    for dim, keys in sorted(spec.axes.items()):
        shown = ", ".join(names[k].name for k in keys[:6]) + (" …" if len(keys) > 6 else "")
        how = "따로" if dim in _each(spec, ax) else "합"
        parts.append(f"{ax[dim].name}: {shown} ({how})" if dim in ax else shown)
    when = (
        f"{res.periods[0]}~{res.periods[-1]}"
        if len(res.periods) > 1
        else (str(res.periods[0]) if res.periods else "없음")
    )
    parts.append(f"시점 {when} ({se})" + (f" — {res.changed}" if res.changed else ""))
    return " / ".join(parts)
