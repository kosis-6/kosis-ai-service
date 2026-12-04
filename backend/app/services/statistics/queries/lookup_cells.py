"""통계 셀을 조회하고 지역 집계와 결측을 처리한다."""

from __future__ import annotations

from contextvars import ContextVar
from math import prod

from app.services.calculation import analysis
from app.services.statistics import indicators as ind_mod
from app.services.statistics import lookup, partial_table
from app.services.statistics.queries import lookup_metadata, lookup_prepare


def _age_codes(src, band):
    lo, hi = band
    if hi is None and lo <= src.get("age_min", 0) and src.get("age_total"):
        return [src["age_total"]]
    starts = {}
    for code, name in lookup._dim_labels(src["table"], src["age_dim"]):
        b = lookup_metadata.parse_age(name)
        if b and b[0] >= lo and (hi is None or (b[1] is not None and b[1] <= hi)):
            starts.setdefault(b[0], []).append((b, code))
    codes, pos = [], lo
    while True:
        cands = starts.get(pos)
        if not cands:
            raise lookup.AgeMismatch
        b, code = max(cands, key=lambda bc: float("inf") if bc[0][1] is None else bc[0][1])
        codes.append(code)
        if b[1] is None or b[1] == hi:
            break
        pos = b[1] + 1
    if b[1] != hi:
        raise lookup.AgeMismatch
    return codes


def _cell_filters(src, item_key, filters, age_codes):
    age_dim = (
        lookup_metadata._dim_no(src["age_dim"])
        if src.get("age_dim") and age_codes is not None
        else None
    )
    pairs = []
    if age_dim != 0:
        pairs.append(("v.item_key", 0, src.get(item_key) or src.get("item_id")))
    for col, val in filters.items():
        dim = lookup_metadata._dim_no(col)
        pairs.append((f"v.c{dim}", dim, val))
    if age_dim is not None:
        # 연령이 항목 칸인 표('모의 연령별출산율:15-19세' · '20-24세')는 항목 열로 거른다
        column = "v.item_key" if age_dim == 0 else f"v.c{age_dim}"
        pairs.append((column, age_dim, age_codes))
    return [(column, dim, val if isinstance(val, list) else [val]) for column, dim, val in pairs]


def _conds(src, item_key, filters, age_codes):
    tbl = src["table"]
    conds, params = [], []
    for column, dim_no, codes in _cell_filters(src, item_key, filters, age_codes):
        cond, keys = lookup._in(column, tbl, dim_no, codes)
        conds.append(cond)
        params += keys
    return conds, params


EMPTY_FLAGS: ContextVar[list | None] = ContextVar("empty_flags", default=None)


HIDDEN = partial_table.HIDDEN


MONTHS: ContextVar[tuple[int, int] | None] = ContextVar("months", default=None)


def _period_where(y0, y1, monthly=False):
    params, year_sql, extra = [y0, y1], "v.period", ""
    if not monthly and (months := MONTHS.get()) is not None:
        m0, m1 = months
        monthly = True
        params = [y0 * 100 + m0, y1 * 100 + m1, m0, m1]
        year_sql, extra = "(v.period / 100)", " and v.period % 100 between ? and ?"
    sql = f"v.{lookup.MONTHLY if monthly else lookup.YEARLY} and v.period between ? and ?{extra}"
    return sql, year_sql, params


def _source_cell(src, region_code, start, end, age_codes, *, monthly=False):
    """값에 실제 적용한 표·지역·기간·항목·분류 코드."""
    _, _, periods = _period_where(start, end, monthly)
    filters: dict[str, set[str]] = {}
    for column, _, values in _cell_filters(src, "item_id", src.get("filters", {}), age_codes):
        key = column.removeprefix("v.")
        codes = set(map(str, values))
        filters[key] = filters[key] & codes if key in filters else codes
    return {
        "table": src["table"],
        "region_code": "00" if src.get("national_only") else str(region_code),
        "periods": periods,
        "monthly": monthly or MONTHS.get() is not None,
        "filters": {dim: sorted(codes) for dim, codes in filters.items()},
    }


def _sum(src, codes, y0, y1, item_key, filters, age_codes, group_dim=None, monthly=False):
    """조건에 맞는 행의 합 {(연도, 지역 코드[, 분류 코드]): 값}. 모두 결측이면 None
    monthly: 월별 행(prd_se M)을 읽는다. 그때 y0 · y1은 202501처럼 연도 × 100 + 달이고
    키의 연도 자리도 그 값이다

    지역 코드는 region_code_map으로 맞춘다. 같은 원래 코드가 연도에 따라 다른 기준 코드가 되므로
    (예: 부천 원미구 2015년 41195, 2024년 41192) 그 연도에 유효한 대응만 쓴다.
    장래추계는 추계 당시 행정구역 기준이라 유효 연도를 보지 않는다.
    더하는 칸 중 하나라도 비공개(X)면 그 합은 None 이다: X 는 값이 있는데 감춘 칸이라 빼고 더하면
    실제보다 작은 값이 정확한 값처럼 나간다.
    이 질문에서 칸만 받은 표면 받은 행으로 같은 계산을 한다 (partial_table.sum_rows)"""
    tbl = src["table"]
    if (part := partial_table.active(tbl)) is not None:
        flags = EMPTY_FLAGS.get()
        marks: list | None = [] if flags is not None else None
        got = partial_table.sum_rows(
            part,
            src,
            codes,
            y0,
            y1,
            item_key,
            filters,
            age_codes,
            group_dim,
            lookup._projection(tbl),
            marks,
        )
        if flags is not None:
            national = part.region_dim is None or src.get("national_only")
            places = ("00",) if national else codes
            flags += marks + _absent_marks({(k[0], str(k[1])) for k in got}, y0, y1, False, places)
        return got
    period_sql, year_sql, period_params = _period_where(y0, y1, monthly)
    conds, params = lookup._conds(src, item_key, filters, age_codes)
    complete_dims = set(src.get("complete_dims") or [])
    if group_dim:
        complete_dims.discard(lookup_metadata._dim_no(group_dim))
    requested: dict[str, set[str]] = {}
    if complete_dims:
        for col, dim, cell_codes in _cell_filters(src, item_key, filters, age_codes):
            if dim in complete_dims:
                cells = set(map(str, cell_codes))
                requested[col] = requested[col] & cells if col in requested else cells
    completeness_sql = ""
    if requested:
        # 제외 조건은 선택한 구간의 모든 값이 있어야 완전하다.
        columns = list(requested)
        expected = prod(map(len, requested.values()))
        if not monthly and (months := MONTHS.get()) is not None:
            columns.append("v.period")
            expected *= months[1] - months[0] + 1
        completeness_sql = (
            f" having count(distinct ({', '.join(columns)})) filter (where v.value is not null) = ?"
        )
        params.append(expected)
    region_dim = lookup._region_dim(tbl)
    if region_dim is None:
        region_sql, region_params, rc = "", [], "'00'"
    else:
        if src.get("national_only"):
            codes = ("00",)
        region_year = "v.period / 100" if monthly else year_sql
        valid = (
            "true"
            if lookup._projection(tbl)
            else f"(m.valid_from is null or {region_year} >= m.valid_from)"
            f" and (m.valid_to is null or {region_year} <= m.valid_to)"
        )
        region_sql = f"""
        join stat_code k on k.code_key = v.c{region_dim}
        join region_code_map m on m.tbl_id = ? and m.src_dim = ? and m.src_code = k.code
              and m.region_code in ({", ".join("?" for _ in codes)}) and {valid}"""
        region_params, rc = [tbl, region_dim, *codes], "m.region_code"
    part = f", v.c{lookup_metadata._dim_no(group_dim)} as part" if group_dim else ""
    groups = "1, 2, 3" if group_dim else "1, 2"
    flags = EMPTY_FLAGS.get()
    flag_sql = ", max(v.flag) filter (where v.value is null) as flag" if flags is not None else ""
    rows = lookup._rows(
        f"""
        select {year_sql} as year, {rc} as rc{part}, sum(v.value)::float8 as v, count(v.value) as n,
               count(*) filter (where v.value is null and v.flag = '{HIDDEN}') as hidden
               {flag_sql}
        from stat_value v{region_sql}
        where v.tbl_key = ? and {period_sql}
              and {" and ".join(conds)}
        group by {groups}{completeness_sql}
        order by {groups}
    """,
        [*region_params, lookup._tbl_key(tbl), *period_params, *params],
    )
    if group_dim:
        code_of = {
            key: code
            for code, (key, _) in lookup._codes(tbl, lookup_metadata._dim_no(group_dim)).items()
        }

    def key(r):
        return (r["year"], r["rc"], code_of[r["part"]]) if group_dim else (r["year"], r["rc"])

    if flags is not None:
        flags += _empty_marks(rows, y0, y1, monthly, ("00",) if region_dim is None else codes)
    got = {key(r): (r["v"] if r["n"] and not r["hidden"] else None) for r in rows}
    if src.get("additive") and region_dim is not None and not lookup._projection(tbl):
        args = (y0, y1, item_key, filters, age_codes, group_dim, monthly)
        _fill_cities(got, src, codes, *args)
        if src.get("national_sum") and "00" in map(str, codes):
            _fill_nation(got, src, *args)
    return got


def _fill_nation(got, src, y0, y1, item_key, filters, age_codes, group_dim, monthly):
    """전국 행이 기준 지역에 연결되지 않은 표(출처에 national_sum 표시)는 그 해 시도들의 합을 전국
    값으로 채운다. 시도 가운데 하나라도 값이 없으면 채우지 않는다"""
    periods = _asked_periods(y0, y1, monthly)
    present = {(k[0], str(k[1])) for k in got}
    wanted = {}
    for p in periods:
        year = p // 100 if monthly else p
        here = [
            code
            for code, start, end in lookup._provinces()
            if (start is None or year >= start) and (end is None or year <= end)
        ]
        if here and (p, "00") not in present:
            wanted[p] = here
    if not wanted:
        return
    codes = sorted({c for here in wanted.values() for c in here})
    plain = {k: v for k, v in src.items() if k not in ("additive", "national_sum")}
    quiet = EMPTY_FLAGS.set(None)
    try:
        rows = lookup._sum(plain, codes, y0, y1, item_key, filters, age_codes, group_dim, monthly)
    finally:
        EMPTY_FLAGS.reset(quiet)
    parts = {k[2] for k in rows} if group_dim else {None}
    for p, here in wanted.items():
        for part in parts:
            values = [rows.get((p, c, part) if group_dim else (p, c)) for c in here]
            if all(v is not None for v in values):
                got[(p, "00", part) if group_dim else (p, "00")] = sum(values)


def _fill_cities(got, src, codes, y0, y1, item_key, filters, age_codes, group_dim, monthly):
    """표에 시 행이 없고 일반구 행만 있는 시점(통합 창원시 · 안산시처럼)은 그 해 일반구들의 합을 시
    값으로 채운다. 더해도 되는 칸(_additive)일 때만 부른다. 그 해의 일반구 가운데 하나라도 행이
    없거나 값이 없으면(비공개 X 포함) 채우지 않는다"""
    kids = lookup._districts()
    periods = _asked_periods(y0, y1, monthly)
    present = {(k[0], str(k[1])) for k in got}
    wanted = {}
    for city in map(str, codes):
        for p in periods:
            year = p // 100 if monthly else p
            here = [
                code
                for code, start, end in kids.get(city, [])
                if (start is None or year >= start) and (end is None or year <= end)
            ]
            if here and (p, city) not in present:
                wanted[(p, city)] = here
    if not wanted:
        return
    child_codes = sorted({c for here in wanted.values() for c in here})
    plain = {k: v for k, v in src.items() if k != "additive"}
    quiet = EMPTY_FLAGS.set(None)  # 일반구의 빈 칸 표시는 시의 비공개 판단에 넣지 않는다
    try:
        rows = lookup._sum(
            plain, child_codes, y0, y1, item_key, filters, age_codes, group_dim, monthly
        )
    finally:
        EMPTY_FLAGS.reset(quiet)
    parts = {k[2] for k in rows} if group_dim else {None}
    for (p, city), here in wanted.items():
        for part in parts:
            values = [rows.get((p, c, part) if group_dim else (p, c)) for c in here]
            if all(v is not None for v in values):
                got[(p, city, part) if group_dim else (p, city)] = sum(values)


def _asked_periods(y0, y1, monthly):
    """_sum 이 물은 시점들. monthly 면 202511 → 202512 → 202601 처럼 달을 센다"""
    if not monthly:
        return list(range(y0, y1 + 1))
    out, (y, m) = [], divmod(y0, 100)
    while y * 100 + m <= y1:
        out.append(y * 100 + m)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _empty_marks(rows, y0, y1, monthly, codes):
    """값이 없는 칸마다 그 표시: 빈 행은 flag(X 등, 없으면 None), 더한 칸 중 X 가 있어 합을 못 낸
    행은 X, 물었는데 행이 아예 없는 (시점, 지역)은 None. 비공개 안내(qa._suppressed)는 이것이 모두
    X 일 때만 낸다: 여러 칸을 나눠 계산할 때 X 칸과 그냥 빈 칸 · 없는 칸이 섞여도 전체를 비공개로
    보지 않게"""
    marks = [
        HIDDEN if r.get("hidden") else r.get("flag") for r in rows if not r["n"] or r.get("hidden")
    ]
    present = {(r["year"], str(r["rc"])) for r in rows}
    return marks + _absent_marks(present, y0, y1, monthly, codes)


def _absent_marks(present, y0, y1, monthly, codes):
    """물었는데 행이 아예 없는 (시점, 지역)마다 None"""
    asked = [(p, str(c)) for p in _asked_periods(y0, y1, monthly) for c in codes]
    return [None for k in asked if k not in present]


def _fetch(src, codes, y0, y1, age_codes=None, parts=None):
    """{(연도, 지역 코드): 값}. 분모가 있으면 비율(%). parts(dict)를 주면 분자 · 분모 값도 담는다"""
    num = lookup._sum(src, codes, y0, y1, "item_id", src.get("filters", {}), age_codes)
    if not src.get("den_item_id"):
        return num
    den_filters = src.get("den_filters") or src.get("filters", {})
    den = lookup._sum(src, codes, y0, y1, "den_item_id", den_filters, age_codes)
    if parts is not None:
        parts["num"], parts["den"] = num, den
    # den_scale 1: 비율이 아니라 평균 (가구원 ÷ 가구 = 가구당 평균 가구원 수)
    scale = src.get("den_scale", 100)
    return {
        k: (analysis.share(v, den[k]) * scale / 100 if v is not None and den.get(k) else None)
        for k, v in num.items()
    }


def _as_one(spec, src, region, regs, vals, parts):
    """계산할 지역 하나: (코드, 보일 이름, {(연도, 코드): 값}). 묶음(RegionSet)이면 건수는 더하고,
    두 칸을 나눈 비율은 분자끼리 · 분모끼리 더해 다시 나눈다 (parts에도 더한 두 값을 담는다).
    공표된 비율 · 평균은 지역끼리 더할 수 없어 빈 값"""
    if not isinstance(region, ind_mod.RegionSet):
        return regs[0]["region_code"], regs[0]["display"], vals
    codes = [r["region_code"] for r in regs]

    def total(cells):
        years = {y for y, _ in cells}
        each = {y: [cells.get((y, c)) for c in codes] for y in years}
        return {(y, ind_mod.MERGED): sum(v) for y, v in each.items() if None not in v}

    if not lookup_prepare._additive(spec, src):
        return ind_mod.MERGED, region.name, {}
    if not parts:
        return ind_mod.MERGED, region.name, total(vals)
    num, den = total(parts["num"]), total(parts["den"])
    parts.update(num=num, den=den)
    scale = src.get("den_scale", 100)
    merged = {k: analysis.share(v, den[k]) * scale / 100 for k, v in num.items() if den.get(k)}
    return ind_mod.MERGED, region.name, merged
