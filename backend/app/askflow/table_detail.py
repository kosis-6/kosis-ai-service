"""계산 계획 LLM에 보여 줄 표 자세한 설명 (12/05).

tables.describe 는 표 고르기용 짧은 설명이라 지역 이름 6개 · 분류 칸 40개만 보여 준다. 계획은 칸을
정확히 짚어야 하므로 DB가 가진 것을 그대로 보여 준다:
- 분류 축의 모든 칸을 **상위 → 하위 단계째로** (catalog.stat_code.path)
  — 부산 중구 · 서울 중구 구분, 안산시 아래 단원구 · 상록구, 국적의 대륙 소계 같은 관계가 보이게
- 실제 적재된 시점 (raw.stat_value) — 연간 · 월별 최신
- 성별 구분이 없는 표는 없다고 밝힘 (catalog.table_meta.sex_*)
- 비공개(X) · 없음(-) 칸 수와 X 칸 예
- 표 메모 · 시계열 단절 · 지역 경계 메모 (catalog.table_notes · series_breaks · region_notes)
- 주석 1,500자까지

규칙으로 칸을 고르거나 지우지 않는다 — 보여 주기만 하고 판단은 LLM이 한다.
적재되지 않은 표(stat_code 없음)는 tables.describe 로 돌아간다.
"""

from collections import defaultdict
from functools import lru_cache

from app.askflow import tables
from app.core.stats_db import rows

MAX_AXIS = 500  # 한 축에 이보다 많으면 가장 아래 단계는 개수만
COMMENT_CHARS = 1500
X_EXAMPLES = 6
SEX_TEXT = {
    "none": "이 표에는 성별 구분이 없음",
    "female_only": "여자만 있는 표",
    "male_only": "남자만 있는 표",
    "total_only": "성별 계만 있는 표",
}


@lru_cache(maxsize=1024)
def detail(tbl_id: str, focus: tuple[str, ...] | None = None) -> str | None:
    """focus: 12/09 — 칸 고르기가 줄 때만. 칸이 많은 지역 축은 시도 · 시군구까지만 보이고, 그 아래는
    focus 에 든 지역 아래만 펼친다 (DT_1B04005 설명 3만 7천 자 · 입력 약 2만 9천 토큰으로 Qwen 32k 에서
    답 쓸 자리가 3천 토큰 남짓이라 출력 한도에서 잘리던 것). None 이면 지금처럼 맨 아래 단계만 숨김"""
    key = rows("select tbl_key from catalog.stat_table where tbl_id = ?", (tbl_id,))
    meta = rows(
        "select table_name, organization, survey_name, region_levels, sex_coverage, items,"
        " left(coalesce(comment_text, ''), ?) as comment from catalog.table_meta where tbl_id = ?",
        (COMMENT_CHARS, tbl_id),
    )
    if not key or not meta:
        return tables.describe(tbl_id)
    tbl_key, m = key[0]["tbl_key"], meta[0]
    codes = rows(
        "select dim_no, code_key, name, level, path from catalog.stat_code"
        " where tbl_key = ? order by dim_no, code_key",
        (tbl_key,),
    )
    if not codes:
        return tables.describe(tbl_id)
    dims = {
        r["dim_no"]: r["name"]
        for r in rows(
            "select dim_no, name from catalog.stat_dimension where tbl_key = ?", (tbl_key,)
        )
    }
    by_dim: dict[int, list[dict]] = defaultdict(list)
    for c in codes:
        by_dim[c["dim_no"]].append(c)
    _nest_general_gu(tbl_id, codes)

    lines = [
        f"표 이름: {m['table_name']}",
        f"기관 · 조사: {m['organization']} · {m['survey_name']}",
        "적재된 시점: " + _periods(tbl_key, by_dim),
        f"지역 단위: {', '.join(m['region_levels'] or []) or '없음'}",
    ]
    if sex := SEX_TEXT.get(m["sex_coverage"]):
        lines.append(f"성별: {sex}")
    units = {i["name"]: i.get("unit") or "" for i in tables._json(m["items"])}
    lines.append("항목(단위): " + _axis(by_dim.get(0, []), units))
    for dim_no in sorted(d for d in by_dim if d):
        lines.append(f"분류 축 '{dims.get(dim_no, dim_no)}': " + _axis(by_dim[dim_no], focus=focus))
    lines += _flags(tbl_key, by_dim)
    lines += _notes(tbl_id)
    if m["comment"]:
        lines.append("주석: " + m["comment"].replace("\n", " "))
    return "\n".join(lines)


def _nest_general_gu(tbl_id: str, codes: list[dict]) -> None:
    """일반구(안산시 상록구 · 단원구 등)를 그 시 아래로 옮긴다.
    stat_code.path 는 '경기도 > 단원구'로 평평하다. 표마다 지역 코드가 달라
    (41273 · 31092 · AC…) mart.region_code_map 으로 표준 코드로 바꾼 뒤,
    일반구(mart.regions.kind)의 시는 표준 코드 앞 네 자리 + '0' (행정구역 코드 체계).
    """
    got = rows(
        "select m.src_dim, m.src_code, m.region_code, r.kind"
        " from mart.region_code_map m join mart.regions r using (region_code)"
        " where m.tbl_id = ? and r.kind in ('시군구', '일반구')",
        (tbl_id,),
    )
    if not any(g["kind"] == "일반구" for g in got):
        return
    code_of = rows(
        "select c.dim_no, c.code, c.code_key from catalog.stat_code c"
        " join catalog.stat_table t using (tbl_key) where t.tbl_id = ?",
        (tbl_id,),
    )
    key_of = {(r["dim_no"], r["code"]): r["code_key"] for r in code_of}
    std_key = {
        (g["src_dim"], g["region_code"]): key_of.get((g["src_dim"], g["src_code"])) for g in got
    }
    by_key = {c["code_key"]: c for c in codes}
    for g in got:
        if g["kind"] != "일반구":
            continue
        child = by_key.get(key_of.get((g["src_dim"], g["src_code"])))
        parent = by_key.get(std_key.get((g["src_dim"], g["region_code"][:4] + "0")))
        if child and parent and parent["path"]:
            child["path"] = f"{parent['path']} > {child['name']}"


COMPACT_CELLS = 30  # 중간 설명: 축마다 보여 줄 칸 수


@lru_cache(maxsize=1024)
def compact(tbl_id: str) -> str | None:
    """중간 설명 (계획에 다음 후보 표의 칸도 보여 주는 실험, 12/05).

    표 이름 · 기관 · 적재된 시점 · 항목(단위) · 축마다 칸 이름 최대 30개
    (지역 축은 맨 위 단계 + 전체 칸 수). 표 메모 · 주석은 뺀다.
    """
    from app.askflow.exec import catalog  # 순환 import 피함

    axes = catalog.axes(tbl_id)
    meta = rows(
        "select table_name, organization from catalog.table_meta where tbl_id = ?", (tbl_id,)
    )
    if not axes or not meta:
        return tables.brief(tbl_id)
    unit = catalog.units(tbl_id)
    have = catalog.periods(tbl_id)
    when = "; ".join(f"{se} {ps[0]}~{ps[-1]}" for se, ps in have.items() if ps)
    lines = [f"{meta[0]['table_name']} · {meta[0]['organization']} · 적재 {when or '없음'}"]
    for a in axes:
        if a.dim == 0:
            names = [f"{c.name}({unit[c.name]})" if unit.get(c.name) else c.name for c in a.codes]
            lines.append("  항목: " + ", ".join(names[:COMPACT_CELLS]))
        elif a.is_region:
            top = ", ".join(c.name for c in a.codes if c.level == 1)
            lines.append(f"  {a.name}: {top} (아래 단계 포함 {len(a.codes)}칸)")
        else:
            n = len(a.codes)
            more = f" … 외 {n - COMPACT_CELLS}칸" if n > COMPACT_CELLS else ""
            shown = ", ".join(c.name for c in a.codes[:COMPACT_CELLS])
            lines.append(f"  {a.name}: {shown}{more}")
    return "\n".join(lines)


def _axis(
    codes: list[dict], units: dict[str, str] | None = None, focus: tuple[str, ...] | None = None
) -> str:
    """한 축의 칸을 단계째로: 맨 위 단계는 한 줄, 아래 단계는 '상위 > : 하위들' 줄로"""

    def label(c):
        unit = (units or {}).get(c["name"])
        return f"{c['name']}({unit})" if unit else c["name"]

    if not codes:
        return "(없음)"
    deepest = max((c["level"] or 1) for c in codes)
    hidden = 0
    if focus is not None and len(codes) > MAX_AXIS and deepest > 2:
        # 시도 · 시군구까지 + focus 지역(시군구 이하 단계에서 이름이 같은 칸) 아래만
        opened = [
            c["path"] or c["name"]
            for c in codes
            if c["name"] in focus and (c["level"] or 1) >= 2
        ]
        keep = [
            c
            for c in codes
            if (c["level"] or 1) <= 2
            or any((c["path"] or "").startswith(o + " > ") for o in opened)
        ]
        hidden = len(codes) - len(keep)
        codes = keep
    elif len(codes) > MAX_AXIS and deepest > 1:
        hidden = sum(1 for c in codes if (c["level"] or 1) == deepest)
        codes = [c for c in codes if (c["level"] or 1) < deepest]
    children: dict[str, list[str]] = defaultdict(list)
    for c in codes:
        parts = (c["path"] or c["name"]).split(" > ")
        siblings = children[" > ".join(parts[:-1])]
        if label(c) not in siblings:  # 코드가 바뀐 같은 이름(옛 코드 · 새 코드)은 한 번만
            siblings.append(label(c))
    top = children.pop("", [])
    if not children:
        out = ", ".join(top)
    else:
        out = (", ".join(top) or "") + "".join(
            f"\n    {parent} 아래: {', '.join(names)}" for parent, names in children.items()
        )
    if hidden:
        out += f"\n    (가장 아래 단계 {hidden}칸은 이름이 많아 생략 — 이름으로 적으면 찾음)"
    return out


PRD_NAMES = {"A": "연간", "M": "월별", "Q": "분기", "H": "반기", "F": "다년 주기", "IR": "부정기"}


def _periods(tbl_key: int, by_dim: dict[int, list[dict]]) -> str:
    """실제 적재된 시점 (첫 항목 기준). 주기마다 서로 다른 시점만 색인으로 건너뛰며 센다.
    표 전체를 훑지 않고, 분류의 첫 칸에 기대지도 않는다 (첫 칸이 옛 지역이면 그 해만
    나오던 버그, 12/05). 주기를 나눠 세는 것은 분기 197101 과 월 197101 이 같은 숫자라서."""
    item = by_dim.get(0, [{}])[0].get("code_key")
    if item is None:
        return "(알 수 없음)"
    step = "select period from raw.stat_value where tbl_key = ? and item_key = ? and prd_se = ?"
    out = []
    for se, label in PRD_NAMES.items():
        got = rows(
            f"with recursive p as (({step} order by period limit 1) union all"
            f" select n.period from p, lateral ({step} and period > p.period"
            " order by period limit 1) n)"
            " select min(period) lo, max(period) hi, count(*) n from p",
            (tbl_key, item, se, tbl_key, item, se),
        )
        if got and got[0]["n"]:
            r = got[0]
            out.append(f"{label} {r['lo']}~{r['hi']} ({r['n']}개 시점)")
    return "; ".join(out) or "(없음)"


def _flags(tbl_key: int, by_dim: dict[int, list[dict]]) -> list[str]:
    got = {
        r["flag"]: r["n"]
        for r in rows(
            "select flag, count(*) n from raw.stat_value"
            " where tbl_key = ? and flag is not null group by flag",
            (tbl_key,),
        )
    }
    out = []
    if got.get("X"):
        names = {c["code_key"]: c["name"] for cs in by_dim.values() for c in cs}
        ex = rows(
            "select period, item_key, c1, c2, c3, c4, c5 from raw.stat_value"
            " where tbl_key = ? and flag = 'X' order by period desc limit ?",
            (tbl_key, X_EXAMPLES),
        )
        cells = [
            f"{r['period']} "
            + " · ".join(
                names.get(r[k], "?") for k in ("item_key", "c1", "c2", "c3", "c4", "c5") if r[k]
            )
            for r in ex
        ]
        out.append(
            f"비공개(X) 칸 {got['X']}개 — 값이 없으므로 더하거나 계산에 쓸 수 없음. 예: "
            + " / ".join(cells)
        )
    if got.get("-"):
        out.append(f"없음(-) 칸 {got['-']}개 (해당 없음 또는 0 — 값이 비어 있음)")
    return out


def _notes(tbl_id: str) -> list[str]:
    out = []
    for n in rows(
        "select survey, reference_date, scope, note, source_coverage, latest_available"
        " from catalog.table_notes where tbl_id = ?",
        (tbl_id,),
    ):
        parts = [
            f"{label}: {n[k]}"
            for k, label in (
                ("reference_date", "기준 시점"),
                ("scope", "대상"),
                ("source_coverage", "수록"),
                ("latest_available", "원표 최신"),
                ("note", "메모"),
            )
            if n.get(k)
        ]
        if parts:
            out.append("표 메모 — " + " · ".join(parts))
    for b in rows(
        "select year, description from catalog.series_breaks where tbl_id = ? order by year",
        (tbl_id,),
    ):
        out.append(f"시계열 단절 {b['year']}: {b['description']}")
    for r in rows("select year, description from catalog.region_notes where tbl_id = ?", (tbl_id,)):
        year = f"{int(r['year'])}년 " if r["year"] else ""
        out.append(f"지역 메모: {year}{r['description']}")
    return out
