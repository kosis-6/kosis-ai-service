import re
import threading
import time
from contextvars import ContextVar
from functools import lru_cache
from math import prod

from app.core.stats_db import StatsNotLoadedError, StatsTableMissing
from app.core.stats_db import rows as _rows
from app.services.calculation import analysis
from app.services.language import monthref
from app.services.language.josa import josa
from app.services.statistics import indicators as ind_mod
from app.services.statistics import partial_table
from pipeline.region_map import find_region_dim

LEVELS = {"전국": 0, "시도": 1, "시군구": 2}
REGION_LEVEL = {"전국": "전국", "시도": "시도", "시군구": "시군구", "일반구": "시군구"}
DIFF_UNIT = {"count": None, "ratio": "%p", "index": "포인트"}
YEARLY = "prd_se in ('A', 'F')"
MONTHLY = "prd_se = 'M'"  # 달 묶음 합(month_sum)에서만 읽는다. 시점은 202501처럼 연도 × 100 + 달
SEX_WORDS = {"남": "남자", "여": "여자"}
AGE_NAMES = [
    (re.compile(r"(\d+)\s*세?\s*[-~]\s*만?\s*(\d+)\s*세"), lambda m: (int(m[1]), int(m[2]))),
    (re.compile(r"(\d+)\s*세\s*미만"), lambda m: (0, int(m[1]) - 1)),
    (re.compile(r"(\d+)\s*세\s*이상"), lambda m: (int(m[1]), None)),
    (re.compile(r"(\d+)\s*세\s*이하"), lambda m: (0, int(m[1]))),
    (re.compile(r"(\d+)\s*대\s*이상"), lambda m: (int(m[1]), None)),
    (re.compile(r"(\d+)\s*대\s*이하"), lambda m: (0, int(m[1]) + 9)),
    (re.compile(r"(\d+)\s*대"), lambda m: (int(m[1]), int(m[1]) + 9)),
    (re.compile(r"^\s*만?\s*(\d+)\s*세\s*$"), lambda m: (int(m[1]), int(m[1]))),
    (re.compile(r"^\s*(\d+)\s*[-~]\s*(\d+)\s*$"), lambda m: (int(m[1]), int(m[2]))),
]


class AgeMismatch(Exception):
    pass


def kind_of(spec):
    if spec.get("kind"):
        return spec["kind"]
    return {"명": "count", "건": "count", "%": "ratio"}.get(spec["unit"], "value")


def diff_unit(spec):
    k = kind_of(spec)
    return spec.get("diff_unit") or DIFF_UNIT.get(k) or spec["unit"]


def needs_split(spec, sex):
    return sex in (None, "", "계") and any(
        s.get("by_sex") and "계" not in s["by_sex"] for s in spec["sources"]
    )


def _effective(src, sex):
    by_sex = src.get("by_sex")
    if not by_sex:
        return src
    over = by_sex.get(sex or "계")
    if over is None:
        return None
    merged = {**src, **{k: v for k, v in over.items() if k != "filters"}}
    merged["filters"] = {**src.get("filters", {}), **over.get("filters", {})}
    return merged


def _sources_for_sex(spec, sex):
    sources = spec["sources"]
    if sex in SEX_WORDS and any(src.get("by_sex") for src in sources):
        return [src for src in sources if sex in src.get("by_sex", {})]
    return sources


@lru_cache
def _table(tbl_id):
    c = _rows("select tbl_nm, org_nm, start_year, end_year from catalog where tbl_id = ?", [tbl_id])
    if not c:
        c = _rows(
            "select table_name as tbl_nm, organization as org_nm, start_year, end_year"
            " from table_meta where tbl_id = ?",
            [tbl_id],
        )
    c = c[0] if c else {"tbl_nm": tbl_id, "org_nm": "", "start_year": None, "end_year": None}
    basis = ind_mod._catalog_rows(
        "select survey, reference_date from table_notes where tbl_id = ?", [tbl_id]
    )
    b = basis[0] if basis else {}
    return {
        **c,
        "basis": ", ".join(x for x in (b.get("survey"), b.get("reference_date")) if x),
    }


@lru_cache
def _tbl_key(tbl_id):
    r = _rows(
        "select t.tbl_key from stat_table t join stat_load l using (tbl_key) where t.tbl_id = ?",
        [tbl_id],
    )
    if not r:
        raise StatsTableMissing(f"{tbl_id} 수치가 raw.stat_value에 적재되지 않았습니다", tbl_id)
    return r[0]["tbl_key"]


def _codes(tbl_id, dim_no):
    if (part := partial_table.active(tbl_id)) is not None:
        return partial_table.codes(part, dim_no)
    return _codes_db(tbl_id, dim_no)


@lru_cache
def _codes_db(tbl_id, dim_no):
    return {
        r["code"]: (r["code_key"], r["name"])
        for r in _rows(
            "select code, code_key, name from stat_code where tbl_key = ? and dim_no = ?",
            [_tbl_key(tbl_id), dim_no],
        )
    }


def _dim_no(col):
    return 0 if col.startswith("item") else int(col[1])


def _in(column, tbl_id, dim_no, codes):
    known = _codes(tbl_id, dim_no)
    keys = [known[c][0] for c in codes if c in known]
    if not keys:
        return "false", []
    return f"{column} in ({', '.join('?' for _ in keys)})", keys


@lru_cache
def _projection(tbl_id):
    # 사전 지표의 추계 출처(projection_sources)로 적은 표는 catalog 에 추계표 표시가 없어도 추계표다
    # (장래 인구변동요인 표 등). 추계표는 추계 당시 행정구역 기준이라 지역 유효 연도를 보지 않는다
    if tbl_id in _spec_projection_tables():
        return True
    r = _rows("select is_projection_table from catalog where tbl_id = ?", [tbl_id])
    return bool(r and r[0]["is_projection_table"])


@lru_cache
def _spec_projection_tables():
    return frozenset(
        src["table"]
        for spec in ind_mod.specs().values()
        for src in spec.get("projection_sources") or []
    )


def _region_dim(tbl_id):
    if (part := partial_table.active(tbl_id)) is not None:
        return part.region_dim
    return _region_dim_db(tbl_id)


@lru_cache
def _region_dim_db(tbl_id):
    r = _rows("select min(src_dim) as d from region_code_map where tbl_id = ?", [tbl_id])
    if r[0]["d"] is not None:
        return r[0]["d"]
    dims = _rows(
        "select dim_no, name from stat_dimension where tbl_key = ? and dim_no > 0",
        [_tbl_key(tbl_id)],
    )
    return find_region_dim(tbl_id, [(d["dim_no"], d["name"]) for d in dims])


def _item_years(tbl_id, item_ids):
    if (part := partial_table.active(tbl_id)) is not None:
        return partial_table.item_years(part, item_ids)
    return _item_years_db(tbl_id, item_ids)


@lru_cache
def _item_years_db(tbl_id, item_ids):
    cond, keys = _in("item_key", tbl_id, 0, item_ids)
    r = _rows(
        "select min(period) as lo, max(period) as hi from stat_value"
        f" where tbl_key = ? and {YEARLY} and {cond}",
        [_tbl_key(tbl_id), *keys],
    )[0]
    return r["lo"], r["hi"]


def _items(src):
    v = src.get("item_id")
    return tuple(v) if isinstance(v, list) else (v,)


def _years(src):
    if src.get("years"):
        lo, hi = src["years"]
        return lo, hi
    if (months := MONTHS.get()) is not None:
        lo, hi = _month_range(src["table"], _items(src))
        if lo is None:
            return None, None
        last = hi // 100 if hi % 100 >= months[1] else hi // 100 - 1
        return lo // 100, last
    return _item_years(src["table"], _items(src))


def parse_age(text):
    if "청년" in text:
        return None
    for pattern, to_band in AGE_NAMES:
        if m := pattern.search(text):
            return to_band(m)
    return None


def _dim_labels(tbl_id, dim):
    if partial_table.active(tbl_id) is not None:
        return _dim_labels_db.__wrapped__(tbl_id, dim)
    return _dim_labels_db(tbl_id, dim)


@lru_cache
def _dim_labels_db(tbl_id, dim):
    return tuple(sorted((code, name) for code, (_, name) in _codes(tbl_id, _dim_no(dim)).items()))


def _age_codes(src, band):
    lo, hi = band
    if hi is None and lo <= src.get("age_min", 0) and src.get("age_total"):
        return [src["age_total"]]
    starts = {}
    for code, name in _dim_labels(src["table"], src["age_dim"]):
        b = parse_age(name)
        if b and b[0] >= lo and (hi is None or (b[1] is not None and b[1] <= hi)):
            starts.setdefault(b[0], []).append((b, code))
    codes, pos = [], lo
    while True:
        cands = starts.get(pos)
        if not cands:
            raise AgeMismatch
        b, code = max(cands, key=lambda bc: float("inf") if bc[0][1] is None else bc[0][1])
        codes.append(code)
        if b[1] is None or b[1] == hi:
            break
        pos = b[1] + 1
    if b[1] != hi:
        raise AgeMismatch
    return codes


def _cell_filters(src, item_key, filters, age_codes):
    age_dim = _dim_no(src["age_dim"]) if src.get("age_dim") and age_codes is not None else None
    pairs = []
    if age_dim != 0:
        pairs.append(("v.item_key", 0, src.get(item_key) or src.get("item_id")))
    for col, val in filters.items():
        dim = _dim_no(col)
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
        cond, keys = _in(column, tbl, dim_no, codes)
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
    sql = f"v.{MONTHLY if monthly else YEARLY} and v.period between ? and ?{extra}"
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
            part, src, codes, y0, y1, item_key, filters, age_codes, group_dim, _projection(tbl),
            marks,
        )  # fmt: skip
        if flags is not None:
            national = part.region_dim is None or src.get("national_only")
            places = ("00",) if national else codes
            flags += marks + _absent_marks({(k[0], str(k[1])) for k in got}, y0, y1, False, places)
        return got
    period_sql, year_sql, period_params = _period_where(y0, y1, monthly)
    conds, params = _conds(src, item_key, filters, age_codes)
    complete_dims = set(src.get("complete_dims") or [])
    if group_dim:
        complete_dims.discard(_dim_no(group_dim))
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
    region_dim = _region_dim(tbl)
    if region_dim is None:
        region_sql, region_params, rc = "", [], "'00'"
    else:
        if src.get("national_only"):
            codes = ("00",)
        region_year = "v.period / 100" if monthly else year_sql
        valid = (
            "true"
            if _projection(tbl)
            else f"(m.valid_from is null or {region_year} >= m.valid_from)"
            f" and (m.valid_to is null or {region_year} <= m.valid_to)"
        )
        region_sql = f"""
        join stat_code k on k.code_key = v.c{region_dim}
        join region_code_map m on m.tbl_id = ? and m.src_dim = ? and m.src_code = k.code
              and m.region_code in ({", ".join("?" for _ in codes)}) and {valid}"""
        region_params, rc = [tbl, region_dim, *codes], "m.region_code"
    part = f", v.c{_dim_no(group_dim)} as part" if group_dim else ""
    groups = "1, 2, 3" if group_dim else "1, 2"
    flags = EMPTY_FLAGS.get()
    flag_sql = ", max(v.flag) filter (where v.value is null) as flag" if flags is not None else ""
    rows = _rows(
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
        [*region_params, _tbl_key(tbl), *period_params, *params],
    )
    if group_dim:
        code_of = {key: code for code, (key, _) in _codes(tbl, _dim_no(group_dim)).items()}

    def key(r):
        return (r["year"], r["rc"], code_of[r["part"]]) if group_dim else (r["year"], r["rc"])

    if flags is not None:
        flags += _empty_marks(rows, y0, y1, monthly, ("00",) if region_dim is None else codes)
    got = {key(r): (r["v"] if r["n"] and not r["hidden"] else None) for r in rows}
    if src.get("additive") and region_dim is not None and not _projection(tbl):
        args = (y0, y1, item_key, filters, age_codes, group_dim, monthly)
        _fill_cities(got, src, codes, *args)
        if src.get("national_sum") and "00" in map(str, codes):
            _fill_nation(got, src, *args)
    return got


@lru_cache
def _districts():
    """시 코드 → 그 시의 일반구 [(코드, 시작 연도, 끝 연도)]. 일반구 코드의 앞 네 자리에 0을 붙이면
    그 시의 코드다 (장안구 41111 → 수원시 41110, 의창구 48121 → 창원시 48120)"""
    try:
        rows = _rows("select region_code, valid_from, valid_to from regions where kind = '일반구'")
    except Exception:
        return {}
    out: dict[str, list] = {}
    for r in rows:
        code = str(r["region_code"])
        out.setdefault(code[:4] + "0", []).append((code, r["valid_from"], r["valid_to"]))
    return out


@lru_cache
def _provinces():
    """시도 [(코드, 시작 연도, 끝 연도)]"""
    try:
        rows = _rows("select region_code, valid_from, valid_to from regions where kind = '시도'")
    except Exception:
        return []
    return [(str(r["region_code"]), r["valid_from"], r["valid_to"]) for r in rows]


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
            for code, start, end in _provinces()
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
        rows = _sum(plain, codes, y0, y1, item_key, filters, age_codes, group_dim, monthly)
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
    kids = _districts()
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
        rows = _sum(plain, child_codes, y0, y1, item_key, filters, age_codes, group_dim, monthly)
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
    num = _sum(src, codes, y0, y1, "item_id", src.get("filters", {}), age_codes)
    if not src.get("den_item_id"):
        return num
    den_filters = src.get("den_filters") or src.get("filters", {})
    den = _sum(src, codes, y0, y1, "den_item_id", den_filters, age_codes)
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

    if not _additive(spec, src):
        return ind_mod.MERGED, region.name, {}
    if not parts:
        return ind_mod.MERGED, region.name, total(vals)
    num, den = total(parts["num"]), total(parts["den"])
    parts.update(num=num, den=den)
    scale = src.get("den_scale", 100)
    merged = {k: analysis.share(v, den[k]) * scale / 100 for k, v in num.items() if den.get(k)}
    return ind_mod.MERGED, region.name, merged


def _not_additive(spec, region):
    """지역끼리 더할 수 없는 지표를 묶음으로 물었다 (합계출산율 · 조출생률 · 평균 연령)"""
    return {
        "status": "not_additive",
        "indicator": spec["name"],
        "region": region.name,
        "reason": f"{josa(spec['name'], '은는')} 지역끼리 더하거나 평균할 수 없는 값입니다.",
    }


def _diff(base, current, spec):
    fn = analysis.point_change if kind_of(spec) == "ratio" else analysis.change
    return fn(base, current)


def _round(v, spec):
    if v is None:
        return None
    if kind_of(spec) == "count":
        return int(round(v))
    return round(v, 3 if abs(v) < 10 and kind_of(spec) == "value" else 2)


def _resolve(spec, names, year):
    sigungu = any(s["level"] == "시군구" for s in spec["sources"])
    regs = []
    for name in names:
        reg = ind_mod.resolve_region(name, year, sigungu=sigungu)
        if reg["status"] != "ok":
            return {**reg, "indicator": spec["name"]}
        if (bad := ind_mod.not_yet_founded(reg, year, spec["name"])) is not None:
            return bad
        regs.append(ind_mod.in_year(reg, year))
    return regs


def _additive(spec, src):
    """이 출처의 칸을 지역끼리 더해도 되는가: 지표가 건수이거나 분자 · 분모 칸으로 계산하는 비율
    (분자 · 분모가 각각 건수라 더한 뒤 나눠도 맞다). 공표된 비율 · 평균 칸은 더하면 안 된다"""
    return spec.get("unit") in OPERAND_UNITS or bool(src.get("den_item_id"))


def _pick(spec, level, y0, y1, sex):
    fits = []
    for s in _sources_for_sex(spec, sex):
        if s.get("national_only") and level != "전국":
            continue
        if LEVELS[s["level"]] < LEVELS[level]:
            continue
        eff = _effective(s, sex)
        if eff is not None:
            fits.append({**eff, "additive": _additive(spec, eff)})
    if not fits:
        top = max((s["level"] for s in spec["sources"]), key=LEVELS.get)
        return None, {
            "status": "no_region_level",
            "indicator": spec["name"],
            "reason": f"{josa(spec['name'], '은는')} {top} 단위까지만 자료가 있습니다.",
            "level": top,
        }
    spans = [(s, _years(s)) for s in fits]
    spans = [(s, span) for s, span in spans if None not in span]
    if not spans:
        return None, {
            "status": "missing_data",
            "indicator": spec["name"],
            "reason": f"{josa(spec['name'], '은는')} 이 표에 값이 없습니다.",
        }
    for s, (lo, hi) in spans:
        if lo <= y0 and y1 <= hi:
            return s, None
    lo, hi = min(a for _, (a, _) in spans), max(b for _, (_, b) in spans)
    if MONTHS.get() is not None and (latest := _latest_month(s for s, _ in spans)):
        # 월을 물었다: 그달이 아직 공표되지 않았으면 연간 범위가 아니라 마지막 달을 알린다
        y, m = divmod(latest, 100)
        return None, {
            "status": "out_of_range",
            "indicator": spec["name"],
            "reason": f"{spec['name']} 월별 자료는 {y}년 {m}월까지 있습니다.",
            "available_years": [lo, hi],
            "latest_month": [y, m],
        }
    out = {
        "status": "out_of_range",
        "indicator": spec["name"],
        "reason": f"{spec['name']} 자료는 {lo}~{hi}년만 있습니다.",
        "available_years": [lo, hi],
    }
    if y0 == y1 > hi and kind_of(spec) == "count" and (m := _ytd_month(spec, level, y1, sex)):
        # 연간 자료가 아직 없는 해: 월별 자료가 공표된 달 (대안 답변이 1월~그달 합으로 답한다)
        out["latest_month"] = [y1, m]
    return None, out


def _ytd_month(spec, level, year, sex) -> int | None:
    """그해 월별 자료가 공표된 마지막 달. 그해 월별 값이 없거나 월별 출처가 없으면 None"""
    src = _pick_monthly(spec, level, sex)
    if src is None:
        return None
    try:
        _, last = _month_range(src["table"], _items(src))
    except (StatsTableMissing, StatsNotLoadedError):
        return None  # 월별 표가 적재되지 않음: 연간 범위 안내만
    return last % 100 if last and last // 100 == year else None


def _latest_month(sources) -> int | None:
    """월별 출처들의 마지막 시점 (202609꼴). 월별 행이 없으면 None"""
    found = [_month_range(s["table"], _items(s))[1] for s in sources]
    return max((v for v in found if v), default=None)


def _level(regs):
    return max((REGION_LEVEL.get(r["kind"], "시군구") for r in regs), key=LEVELS.get)


def _ages(src, ages):
    if not ages:
        if src.get("age_default"):
            return list(src["age_default"]), "", []
        if src.get("age_dim") and not src.get("age_total"):
            raise AgeMismatch  # 전 연령 칸이 없는 표('연령별 출산율'): 연령 구간을 말해야 한다
        return (([src["age_total"]] if src.get("age_dim") else None), "", [])
    if not src.get("age_dim"):
        raise AgeMismatch
    band = tuple(ages[0])
    codes = _age_codes(src, band)
    if src.get("age_single") and len(codes) != 1:
        raise AgeMismatch  # 비율 칸('연령별 출산율')은 연령 칸 여럿을 더할 수 없다
    notes = []
    if src.get("age_total") and codes == [src["age_total"]]:
        age = src["age_min"]
        notes.append(f"표에 {age}세 미만이 없어 {age}세 이상 전체로 계산했습니다")
        return codes, "", notes
    return codes, ind_mod.age_label(band) + " ", notes


def _band_mismatch(spec, src, ages):
    name = spec["name"]
    if not src.get("age_dim"):
        return {
            "status": "unknown_indicator",
            "indicator": name,
            "reason": f"{josa(name, '은는')} 연령으로 나눈 자료가 없습니다.",
        }
    bands = sorted(
        {
            b
            for _, n in _dim_labels(src["table"], src["age_dim"])
            if (b := parse_age(n)) and b[0] >= src.get("age_min", 0)
        },
        key=lambda b: b[0],
    )
    if not ages:
        labels = [ind_mod.age_label(b) for b in bands]
        return {
            "status": "band_mismatch",
            "indicator": name,
            "reason": f"{josa(name, '은는')} 연령 구간마다 값이 있어 볼 연령 구간을 말해 "
            "주셔야 합니다.",
            "available_bands": labels,
            "available_band_ranges": [list(b) for b in bands],
            "alternative": f"볼 수 있는 구간: {', '.join(labels)}",
        }
    lo, hi = ages[0]
    top = hi if hi is not None else lo + 10
    near = [b for b in bands if b[0] <= top + 5 and (b[1] is None or b[1] >= lo - 5)]
    labels = [ind_mod.age_label(b) for b in (near or bands)]
    asked = ind_mod.age_label(tuple(ages[0]))
    return {
        "status": "band_mismatch",
        "indicator": name,
        "reason": f"{josa(name, '은는')} 표의 연령 구간이 질문한 {asked} 구간과 맞지 않아 "
        "그 값을 낼 수 없습니다.",
        "available_bands": labels,
        "available_band_ranges": [list(b) for b in bands],
        "alternative": f"대신 볼 수 있는 구간: {', '.join(labels)}",
    }


def _band_mismatch_any(spec, sex, ages):
    for s in spec["sources"]:
        eff = _effective(s, sex)
        if eff is None or not eff.get("age_dim"):
            continue
        try:
            _ages(eff, ages)
        except AgeMismatch:
            return _band_mismatch(spec, eff, ages)
        return None
    return None


def _base(spec, src, status="ok", label="", **extra):
    tbl = _table(src["table"])
    name = label + spec["name"] + (f"({src['label']})" if src.get("label") else "")
    notes = [spec["note"]] if spec.get("note") else []
    if src.get("note"):
        notes.append(src["note"])
    if src.get("national_only") and not src.get("years"):
        notes.append("전국 장기 추이 표(지역 구분 없음) 기준입니다")
    out = {
        "status": status,
        "indicator": name,
        "kind": kind_of(spec),
        "unit": spec["unit"],
        "formula": spec.get("formula") or f"KOSIS 공표 값 ({tbl['tbl_nm']})",
        "source": f"{tbl['org_nm']}, {tbl['tbl_nm']} ({src['table']})",
        "basis": tbl["basis"] or spec.get("survey") or "KOSIS 공표 값",
        "tbl_id": src["table"],
        "url": ind_mod.kosis_url(src["table"]),
        "notes": notes,
    }
    if spec.get("answer_note"):
        out["answer_note"] = spec["answer_note"]
    if survey := spec.get("survey"):
        out["survey"] = survey
    if spec.get("future_after") is not None:
        out["is_projection"] = True
    out.update({k: v for k, v in extra.items() if k != "notes"})
    out["notes"] = out["notes"] + extra.get("notes", [])
    return out


def _prepare(spec, names, y0, y1, sex, ages):
    regs = _resolve(spec, names, y1)
    if isinstance(regs, dict):
        return regs
    src, err = _pick(spec, _level(regs), y0, y1, sex)
    if err:
        if ages and (band := _band_mismatch_any(spec, sex, ages)):
            return band
        return {**err, "region": ", ".join(r["display"] for r in regs)}
    try:
        age_codes, label, notes = _ages(src, ages)
    except AgeMismatch:
        return _band_mismatch(spec, src, ages)
    notes += [r["note"] for r in regs if r.get("note")]
    return regs, src, age_codes, label, notes


# ---- 공개 함수 -------------------------------------------------------------------


OPERAND_UNITS = {"명", "천명", "건", "가구", "천가구", "세대", "개", "쌍", "호"}
TOTAL_CELLS = {"계", "합계", "총계", "소계", "전체"}
NAME_UNIT = re.compile(r"\s*\(([^()]*)\)\s*$")
# 항목 이름 안의 구분 기호 ('내국인_미혼' · '내국인-미혼'). 숫자 사이('15-64세')는 그대로 둔다
NAME_JOINER = re.compile(r"(?<=\D)[_-](?=\D)")
FORMULA_TAIL = re.compile(r"\s*×\s*[\d,]+\s*$")


def _formula_names(formula):
    """지표 계산식의 분자 · 분모 이름 ('미혼 인구 ÷ 18세 이상 내국인 인구 × 100'
    → '미혼 인구' · '18세 이상 내국인 인구'). 나누기가 하나가 아니면 쓰지 않는다"""
    if not formula or formula.count("÷") != 1:
        return None, None
    num, den = (FORMULA_TAIL.sub("", NAME_UNIT.sub("", p)).strip() for p in formula.split("÷"))
    return (num, den) if num and den else (None, None)


def _cell_names(tbl_id, dim_no, codes):
    known = _codes(tbl_id, dim_no)
    codes = codes if isinstance(codes, list) else [codes]
    return [known[str(c)][1] if str(c) in known else str(c) for c in codes]


def _operand_name(name):
    """표의 항목 이름을 답에 쓸 이름 · 단위로 ('이혼건수 (건)' → '이혼건수' · 건,
    '내국인(18세이상)_계' → '내국인(18세이상)', '총계' → '전체')"""
    unit = None
    if (m := NAME_UNIT.search(name)) and m[1].strip() in OPERAND_UNITS:
        unit, name = m[1].strip(), name[: m.start()]
    words = NAME_JOINER.sub(" ", name).split()
    if len(words) > 1 and words[-1] in TOTAL_CELLS:
        words = words[:-1]
    text = " ".join(words)
    return ("전체" if text in TOTAL_CELLS else text), unit


def _operand_side(src, item_key, filters, other_filters):
    """분자 또는 분모 한쪽의 이름 · 단위. 항목 이름에, 다른 쪽과 다르게 고정한 분류 칸이 있으면
    그 칸 이름을 괄호로 붙인다 (같은 '총인구' 항목을 65세 이상 ÷ 계로 나눈 표). 항목이 합계뿐이면
    칸 이름만 쓴다 ('전체(3아, 4아)' 대신 '3아, 4아')"""
    tbl = src["table"]
    items = [_operand_name(n) for n in _cell_names(tbl, 0, src[item_key])]
    name = " + ".join(n for n, _ in items)
    unit = next((u for _, u in items if u), None)
    narrowed = [
        n
        for col, codes in filters.items()
        if other_filters.get(col) != codes
        for n in _cell_names(tbl, _dim_no(col), codes)
        if n not in TOTAL_CELLS
    ]
    if not narrowed:
        return name, unit
    return (", ".join(narrowed) if name == "전체" else f"{name}({', '.join(narrowed)})"), unit


def _operands(src, num, den, formula=None):
    """두 칸을 나눈 사전 지표의 분자 · 분모 (qa._body가 "계산: A ÷ B × 100" 줄로 보여 준다).
    이름은 출처의 num_label · den_label → 지표 계산식(formula) → 표의 항목 이름 순으로 정한다.
    단위는 operand_unit, 없으면 항목 이름의 단위('이혼건수 (건)'). 항목 코드('T2 ÷ T1')를 그대로
    보이면 사용자가 무엇을 나눴는지 알 수 없다"""
    num_filters = src.get("filters", {})
    den_filters = src.get("den_filters") or num_filters
    given_unit = src.get("operand_unit")
    written = _formula_names(formula)

    def side(label, item_key, mine, other):
        if label and given_unit:
            return label, given_unit
        try:
            name, unit = _operand_side(src, item_key, mine, other)
        except StatsTableMissing:
            name, unit = str(src.get(item_key)), None
        return label or name, given_unit or unit or "명"

    (num_label, num_unit), (den_label, den_unit) = (
        side(src.get("num_label") or written[0], "item_id", num_filters, den_filters),
        side(src.get("den_label") or written[1], "den_item_id", den_filters, num_filters),
    )
    return [
        {"label": num_label, "value": ind_mod._operand(num), "unit": num_unit},
        {"label": den_label, "value": ind_mod._operand(den), "unit": den_unit},
    ]


def value(spec, region, year, sex="계", ages=None):
    prep = _prepare(spec, ind_mod.member_names(region), year, year, sex, ages)
    if isinstance(prep, dict):
        return prep
    regs, src, age_codes, label, notes = prep
    if isinstance(region, ind_mod.RegionSet) and not _additive(spec, src):
        return _not_additive(spec, region)
    parts: dict = {}
    codes = [r["region_code"] for r in regs]
    vals = _fetch(src, codes, year, year, age_codes, parts)
    code, shown, vals = _as_one(spec, src, region, regs, vals, parts)
    key = (year, code)
    v = vals.get(key)
    extra = {}
    if v is not None and parts:  # 분자 ÷ 분모 지표 (den_item_id): 나눈 두 값을 답에 보여 준다
        num, den = parts["num"].get(key), parts["den"].get(key)
        # 계산식은 첫 출처 기준으로 적혀 있다 (미혼 비율: 18세 이상 표). 옛 연도 표(15세 이상)는
        # 표의 항목 이름으로 부른다
        first = (spec.get("sources") or [{}])[0].get("table")
        formula = spec.get("formula") if src.get("table") == first else None
        extra["operands"] = _operands(src, num, den, formula)
        extra["scale"] = src.get("den_scale", 100)
    elif v is not None and code != ind_mod.MERGED:
        extra["source_cell"] = _source_cell(src, code, year, year, age_codes)
    return _base(
        spec,
        src,
        label=label,
        region=shown,
        year=year,
        sex="계" if src.get("label") else sex,
        value=_round(v, spec),
        notes=notes,
        **extra,
    )


def _spans(spec, level, y0, y1, sex):
    spans, covered = [], set()
    for s in _sources_for_sex(spec, sex):
        if s.get("national_only") and level != "전국":
            continue
        if LEVELS[s["level"]] < LEVELS[level]:
            continue
        eff = _effective(s, sex)
        if eff is None:
            continue
        lo, hi = _years(eff)
        if lo is None or hi is None:
            continue
        years = [y for y in range(max(lo, y0), min(hi, y1) + 1) if y not in covered]
        if years:
            spans.append((eff, min(years), max(years)))
            covered.update(years)
    return spans


def _source_info(src):
    tbl = _table(src["table"])
    return {
        "source": f"{tbl['org_nm']}, {tbl['tbl_nm']} ({src['table']})",
        "basis": tbl["basis"] or "KOSIS 공표 값",
        "tbl_id": src["table"],
        "url": ind_mod.kosis_url(src["table"]),
    }


def _trend_series(spec, regs, start_year, end_year, sex, ages, out_of_range, whole=None):
    """whole: 한 지역처럼 묶어 계산할 지역들 (RegionSet)"""
    spans = _spans(spec, _level(regs), start_year, end_year, sex)
    codes = [r["region_code"] for r in regs]
    if len(spans) < 2:
        return {**out_of_range, "region": ", ".join(r["display"] for r in regs)}
    if whole and not all(_additive(spec, s) for s, _, _ in spans):
        return _not_additive(spec, whole)
    spans.sort(key=lambda s: s[1])
    vals, notes, label = {}, [], ""
    by_note = {}
    for src, a, b in spans:
        try:
            age_codes, label, age_notes = _ages(src, ages)
        except AgeMismatch:
            return {
                "status": "unknown_indicator",
                "indicator": spec["name"],
                "reason": josa(spec["name"], "은는")
                + " 질문한 연령 구간으로 나눈 자료가 없습니다.",
            }
        parts: dict = {}
        got = _fetch(src, codes, a, b, age_codes, parts)
        if whole:
            _, _, got = _as_one(spec, src, whole, regs, got, parts)
        vals.update({k: v for k, v in got.items() if k not in vals})
        notes += [n for n in age_notes if n not in notes]
        if src.get("note") and src is not spans[-1][0]:
            lo, hi = by_note.get(src["note"], (a, b))
            by_note[src["note"]] = (min(lo, a), max(hi, b))
    notes += [f"{a}~{b}년: {n}" if a != b else f"{a}년: {n}" for n, (a, b) in by_note.items()]
    last = spans[-1][0]
    earlier = [_source_info(s) for s, _, _ in spans[:-1]]
    return last, label, notes, vals, earlier


def trend(spec, region, start_year, end_year, sex="계", ages=None):
    names = ind_mod.member_names(region)
    prep = _prepare(spec, names, start_year, end_year, sex, ages)
    earlier = []
    if isinstance(prep, dict):
        if prep.get("status") != "out_of_range":
            return prep
        regs = _resolve(spec, names, end_year)
        if isinstance(regs, dict):
            return regs
        whole = region if isinstance(region, ind_mod.RegionSet) else None
        joined = _trend_series(spec, regs, start_year, end_year, sex, ages, prep, whole)
        if isinstance(joined, dict):
            return joined
        src, label, notes, vals, earlier = joined
        notes += [r["note"] for r in regs if r.get("note")]
        shown = region.name if isinstance(region, ind_mod.RegionSet) else regs[0]["display"]
    else:
        regs, src, age_codes, label, notes = prep
        if isinstance(region, ind_mod.RegionSet) and not _additive(spec, src):
            return _not_additive(spec, region)
        parts: dict = {}
        vals = _fetch(src, [r["region_code"] for r in regs], start_year, end_year, age_codes, parts)
        _, shown, vals = _as_one(spec, src, region, regs, vals, parts)
    series = [
        {"year": y, "value": _round(v, spec)} for (y, _), v in sorted(vals.items()) if v is not None
    ]
    if len(series) < 2:
        return _base(
            spec,
            src,
            "missing_data",
            label=label,
            region=shown,
            reason=f"{shown} {start_year}~{end_year}년 {spec['name']} 자료가 부족합니다.",
        )
    raw = [v for (_, _), v in sorted(vals.items()) if v is not None]
    first, last = raw[0], raw[-1]
    k = kind_of(spec)
    change = {
        "from_year": series[0]["year"],
        "to_year": series[-1]["year"],
        "diff": _round(_diff(first, last, spec), spec),
        "diff_unit": diff_unit(spec),
    }
    if k == "count" and first:
        change["rate"] = round(analysis.growth_rate(first, last), 2)
        change["rate_unit"] = "%"
    elif k in ("value", "ratio") and first:
        change["rate"] = round(analysis.growth_rate(first, last), 2)
        change["rate_unit"] = "%"
    years = series[-1]["year"] - series[0]["year"]
    if "rate" in change and change["diff_unit"] != "%p" and years and first > 0 and last > 0:
        change["cagr"] = round(((last / first) ** (1 / years) - 1) * 100, 1)
    return _base(
        spec,
        src,
        label=label,
        region=shown,
        sex="계" if src.get("label") else sex,
        series=series,
        change=change,
        notes=notes
        + list(
            dict.fromkeys(
                n
                for r in regs
                for n in ind_mod._change_notes(r["region_code"], start_year, end_year)
            )
        ),
        **({"extra_sources": earlier} if earlier else {}),
    )


def compare(spec, regions, year, sex="계", ages=None):
    prep = _prepare(spec, regions, year, year, sex, ages)
    if isinstance(prep, dict):
        return prep
    regs, src, age_codes, label, notes = prep
    vals = _fetch(src, [r["region_code"] for r in regs], year, year, age_codes)
    values = [
        {"region": r["display"], "value": _round(vals.get((year, r["region_code"])), spec)}
        for r in regs
    ]
    raw = {r["display"]: vals.get((year, r["region_code"])) for r in regs}
    in_order = [raw[r["display"]] for r in regs]
    values.sort(key=lambda x: (raw[x["region"]] is None, -(raw[x["region"]] or 0)))
    valid = [x for x in values if x["value"] is not None]
    gap = (
        _diff(raw[valid[-1]["region"]], raw[valid[0]["region"]], spec) if len(valid) >= 2 else None
    )
    out = _base(
        spec,
        src,
        label=label,
        year=year,
        sex="계" if src.get("label") else sex,
        values=values,
        highest=valid[0]["region"] if valid else None,
        lowest=valid[-1]["region"] if valid else None,
        gap=_round(gap, spec),
        gap_unit=diff_unit(spec),
        notes=notes,
    )
    if len(in_order) == 2 and None not in in_order and in_order[1]:
        out["ratio"] = {
            "a": regs[0]["display"],
            "b": regs[1]["display"],
            "value": round(analysis.times(in_order[0], in_order[1]), 2),
        }
    return out


def rank(
    spec,
    year,
    level="시도",
    sido=None,
    top=None,
    ascending=False,
    sex="계",
    ages=None,
    target=None,
    within=None,
):
    sido_source = ind_mod.sido_level(level) and not sido
    src, err = _pick(spec, "시도" if sido_source else "시군구", year, year, sex)
    if err:
        return err
    try:
        age_codes, label, notes = _ages(src, ages)
    except AgeMismatch:
        return {
            "status": "unknown_indicator",
            "indicator": spec["name"],
            "reason": f"{josa(spec['name'], '은는')} 질문한 연령 구간으로 나눈 자료가 없습니다.",
        }
    cond = ind_mod.rank_where(level, sido, within)
    if isinstance(cond, dict):
        return {**cond, "indicator": spec["name"]}
    where, params, scope = cond
    regs = _rows(
        f"""
        select distinct r.region_code, r.region_name, r.kind, r.sido_name
        from regions r where {where}
          and (r.valid_from is null or r.valid_from <= ?)
          and (r.valid_to is null or r.valid_to >= ?)
        order by r.region_code
    """,
        [*params, year, year],
    )
    if not regs:
        return {
            "status": "missing_data",
            "indicator": spec["name"],
            "reason": f"{year}년 {scope or level} 순위를 매길 지역이 없습니다.",
        }
    vals = _fetch(src, [r["region_code"] for r in regs], year, year, age_codes)
    items = []
    for reg in regs:
        v = vals.get((year, reg["region_code"]))
        if v is not None:
            items.append({"region": ind_mod._display(reg), "value": _round(v, spec)})
    items = analysis.rank_rows(items, descending=not ascending)
    out = _base(
        spec,
        src,
        label=label,
        year=year,
        sex="계" if src.get("label") else sex,
        level=scope,
        order="낮은 순" if ascending else "높은 순",
        total_regions=len(items),
        ranking=items[:top] if top else items,
        notes=notes,
    )
    if target:
        t = ind_mod.resolve_region(target, year)
        if t["status"] == "ok":
            hit = next((it for it in items if it["region"] == t["display"]), None)
            out["target"] = {
                "region": t["display"],
                "rank": hit["rank"] if hit else None,
                "value": hit["value"] if hit else None,
            }
    return out


def composition(spec, region, year, sex="계", ages=None, top=None):
    prep = _prepare(spec, [region], year, year, sex, ages)
    if isinstance(prep, dict):
        return prep
    (reg,), src, age_codes, label, notes = prep
    if "parts_dim" not in src:
        return _base(
            spec,
            src,
            "missing_data",
            label=label,
            region=reg["display"],
            reason=f"{reg['display']} {year}년 {spec['name']}의 구성 자료가 없습니다.",
        )
    dim = src["parts_dim"]
    code = reg["region_code"]
    filters = {k: v for k, v in src.get("filters", {}).items() if k != f"{dim}_id"}
    rows = _sum(src, [code], year, year, "item_id", filters, age_codes, group_dim=dim)
    by_code = {part: v for (_, _, part), v in rows.items()}
    names = dict(_dim_labels(src["table"], dim))
    total = by_code.get(src["parts_total"])
    if src.get("parts"):
        groups = {lbl: codes for lbl, codes in src["parts"].items()}
    else:
        codes = [c for c in names if c != src["parts_total"]]
        if src.get("leaf_only"):
            codes = [c for c in codes if not any(o != c and o.startswith(c) for o in codes)]
        skip = set(src.get("exclude_labels", []))
        groups = {names[c]: [c] for c in codes if names[c] not in skip}
    parts = []
    for lbl, codes in groups.items():
        vals = [by_code.get(c) for c in codes if by_code.get(c) is not None]
        if vals:
            parts.append({"label": lbl, "count": int(sum(vals))})
    if not total or not parts:
        return _base(
            spec,
            src,
            "missing_data",
            label=label,
            region=reg["display"],
            reason=f"{reg['display']} {year}년 {spec['name']} 자료가 없습니다.",
        )
    shares = analysis.composition({p["label"]: p["count"] for p in parts}, total)
    for p in parts:
        p["share"] = round(shares[p["label"]], 2)
    if not src.get("parts"):
        parts.sort(key=lambda p: -p["count"])
    item_cond, item_keys = _in("v.item_key", src["table"], 0, [_items(src)[0]])
    unit = _rows(
        "select mode() within group (order by u.name) as u"
        " from stat_value v join stat_unit u using (unit_key)"
        f" where v.tbl_key = ? and v.{YEARLY} and {item_cond}",
        [_tbl_key(src["table"]), *item_keys],
    )[0]["u"]
    subject = label + re.sub(r"\s*구성$", "", spec["name"])
    return _base(
        spec,
        src,
        label=label,
        region=reg["display"],
        year=year,
        sex=sex,
        by=subject,
        subject=subject,
        count_unit=unit or "명",
        total=int(total),
        parts=parts[:top] if top else parts,
        notes=notes,
    )


TERM_SUFFIX = re.compile(r"(수|율|률|비율|비중|건수|인구|현황|통계)$")
TERM_STOP = {"인구", "통계", "비율", "비중", "수", "명", "건", "얼마", "몇"}


@lru_cache
def _labels():
    rows = _rows(
        """
        select distinct t.tbl_id, c.tbl_nm, k.name as label
        from stat_code k
        join stat_table t using (tbl_key)
        join catalog c using (tbl_id)
        where k.dim_no in (0, 2, 3)
        union select tbl_id, tbl_nm, tbl_nm from catalog
    """
    )
    return tuple((r["tbl_id"], r["tbl_nm"], ind_mod._norm(r["label"])) for r in rows)


# ---- 캐시 갱신 -----------------------------------------------------------------------------


# 표가 다시 적재되면 바뀔 수 있는 캐시 (지표 사전 파일을 읽는 indicators.specs는 해당 없음)
@lru_cache
def _month_range(tbl_id, item_ids):
    """월별 행의 수록 범위 (시점 202501꼴의 최소 · 최대). 없으면 (None, None)"""
    cond, keys = _in("item_key", tbl_id, 0, item_ids)
    r = _rows(
        "select min(period) as lo, max(period) as hi from stat_value"
        f" where tbl_key = ? and {MONTHLY} and {cond}",
        [_tbl_key(tbl_id), *keys],
    )[0]
    return r["lo"], r["hi"]


TABLE_CACHES = (
    _districts,
    _provinces,
    _table,
    _tbl_key,
    _codes_db,
    _projection,
    _spec_projection_tables,
    _region_dim_db,
    _item_years_db,
    _dim_labels_db,
    _labels,
    _month_range,
)
CHECK_EVERY = 30.0
_reload = {"checked_at": None, "version": None}
_reload_lock = threading.Lock()


def _load_version():
    r = _rows(
        """
        select (select count(*) from stat_load) as n,
               (select max(loaded_at) from stat_load) as loaded_at,
               (select max(finished_at) from app.load_jobs where status = 'done') as job_done_at,
               (select max(loaded_at) from catalog.table_meta) as catalog_at
    """
    )[0]
    return r["n"], r["loaded_at"], r["job_done_at"], r["catalog_at"]


def _forget_search_tables():
    from app.services.retrieval import search

    search.mark_periods_stale()


def clear_table_caches():
    for cached in TABLE_CACHES:
        cached.cache_clear()
    _forget_search_tables()


def refresh_if_reloaded(now=None):
    now = time.monotonic() if now is None else now
    with _reload_lock:
        last = _reload["checked_at"]
        if last is not None and now - last < CHECK_EVERY:
            return False
        _reload["checked_at"] = now
    try:
        version = _load_version()
    except StatsNotLoadedError:
        return False
    with _reload_lock:
        changed = _reload["version"] is not None and version != _reload["version"]
        _reload["version"] = version
    if changed:
        for cached in TABLE_CACHES:
            cached.cache_clear()
        _forget_search_tables()
    return changed


def data_gap(term):
    words = []
    for w in re.findall(r"[가-힣A-Za-z0-9]+", str(term or "")):
        w = TERM_SUFFIX.sub("", w)
        if len(w) >= 2 and w not in TERM_STOP and not re.fullmatch(r"\d+(년|대|세)?", w):
            words.append(w)
    if not words:
        return {"gap": "not_collected"}
    related = {}
    for tbl_id, tbl_nm, label in _labels():
        if all(w in label for w in words):
            related[tbl_id] = f"{tbl_nm} ({tbl_id})"
    if related:
        return {"gap": "not_implemented", "related": sorted(related.values())[:3]}
    return {"gap": "not_collected"}


# ---- 달 묶음 합 (월별 자료) --------------------------------------------------------


def _pick_monthly(spec, level, sex):
    """요청한 지역 수준과 성별을 조회할 수 있는 월별 출처를 고른다."""
    for s in spec.get("monthly_sources") or []:
        if LEVELS[s["level"]] < LEVELS[level] or (sex in SEX_WORDS and not s.get("by_sex")):
            continue
        if (src := _effective(s, sex)) is not None:
            return src
    return None


def month_sum(spec, region, year, m0, m1, sex="계", *, ages=None, end_year=None):
    """한 지역의 시작 연월부터 종료 연월까지의 값을 더한다."""
    if not (sources := spec.get("monthly_sources")):
        return None
    end_year = year if end_year is None else end_year
    p0, p1 = year * 100 + m0, end_year * 100 + m1
    if not (1 <= m0 <= 12 and 1 <= m1 <= 12 and p0 <= p1):
        return {"status": "out_of_range", "reason": "시작 연월과 종료 연월을 확인해 주세요."}

    regs = _resolve(spec, [region], end_year)
    if isinstance(regs, dict):
        return regs
    (reg,) = regs
    name, code = reg["display"], reg["region_code"]
    level = _level(regs)
    src = _pick_monthly(spec, level, sex)
    if src is None:
        top = max((s["level"] for s in sources), key=LEVELS.get)
        if LEVELS[top] >= LEVELS[level]:
            return {
                "status": "band_mismatch",
                "indicator": spec["name"],
                "region": name,
                "reason": f"{josa(spec['name'], '은는')} 월별 자료에서 요청하신 성별을 "
                "구분해 계산할 수 없습니다.",
            }
        return {
            "status": "no_region_level",
            "indicator": spec["name"],
            "reason": f"{josa(spec['name'], '은는')} 월별 자료가 {top} 단위까지만 있습니다.",
            "level": top,
            "region": name,
        }
    if ages and not src.get("age_dim"):
        age = ind_mod.age_label(ages[0])
        result = {
            "status": "band_mismatch",
            "indicator": spec["name"],
            "region": name,
            "reason": f"{josa(spec['name'], '은는')} 월별 자료에 연령 구분이 없어 "
            f"{age}의 값을 계산할 수 없습니다.",
        }
        if table := spec.get("annual_age_table"):
            result.update(_source_info({"table": table}))
            result["alternative"] = "연간 연령별 자료는 아래 KOSIS 통계표에서 확인할 수 있습니다"
        return result
    try:
        age_codes, label, notes = _ages(src, ages)
    except AgeMismatch:
        return _band_mismatch(spec, src, ages)

    lo, hi = _month_range(src["table"], _items(src))
    if lo is None or p0 < lo or p1 > hi:
        shown = f"{lo // 100}년 {lo % 100}월~{hi // 100}년 {hi % 100}월" if lo else "없음"
        return {
            "status": "out_of_range",
            "indicator": spec["name"],
            "reason": f"{spec['name']} 월별 자료는 {shown}만 있습니다.",
            "available_years": [lo // 100, hi // 100] if lo else None,
            "region": name,
        }
    got = _sum(src, [code], p0, p1, "item_id", src.get("filters", {}), age_codes, monthly=True)
    periods = [
        y * 100 + month
        for y in range(year, end_year + 1)
        for month in range(m0 if y == year else 1, (m1 if y == end_year else 12) + 1)
    ]
    same_year = year == end_year
    month_names = {p: f"{p % 100}월" if same_year else f"{p // 100}년 {p % 100}월" for p in periods}
    if missing := [month_names[p] for p in periods if got.get((p, code)) is None]:
        missing = ", ".join(missing)
        if same_year:
            missing = f"{year}년 {missing}"
        return {
            "status": "missing_data",
            "indicator": spec["name"],
            "reason": f"{missing} 값이 없습니다.",
            "region": name,
        }
    span = (
        f"{year}년 {monthref.label(m0, m1)}"
        if same_year
        else f"{month_names[p0]}~{month_names[p1]}"
    )
    return _base(
        spec,
        src,
        label=label,
        year=end_year,
        region=name,
        sex=sex,
        value=_round(sum(got[p, code] for p in periods), spec),
        members=[{"region": month_names[p], "value": _round(got[p, code], spec)} for p in periods],
        months=[m0, m1],
        as_of=span,
        period_label=span,
        source_cell=_source_cell(src, code, p0, p1, age_codes, monthly=True),
        formula=f"{span} 월별 값의 합",
        notes=[*notes, f"{span} 합계입니다 (월별 자료)"],
    )


def year_to_date(spec, region, year, sex="계", ages=None):
    """그해 1월부터 월별 자료의 마지막 달까지의 합과 전년 같은 기간의 합 (건수 지표).
    연간 자료가 아직 없는 올해 값을 기간 추이에 따로 붙일 때 쓴다 (qa._period_tail).
    월별 출처가 없거나 그해 월별 값이 아직 없으면 None"""
    if kind_of(spec) != "count" or not spec.get("monthly_sources"):
        return None
    regs = _resolve(spec, [region], year)
    if isinstance(regs, dict):
        return None
    src = _pick_monthly(spec, _level(regs), sex)
    if src is None:
        return None
    _, last = _month_range(src["table"], _items(src))
    if last is None or last // 100 != year:
        return None
    m = last % 100
    cur = month_sum(spec, region, year, 1, m, sex, ages=ages)
    if not cur or cur.get("status") != "ok":
        return None
    out = {
        "year": year,
        "months": [1, m],
        "label": cur["period_label"],
        "value": cur["value"],
        **{k: cur[k] for k in ("source", "basis", "tbl_id", "url") if cur.get(k)},
    }
    prev = month_sum(spec, region, year - 1, 1, m, sex, ages=ages)
    if prev and prev.get("status") == "ok" and prev.get("value"):
        out["prev_value"] = prev["value"]
        out["diff"] = _round(cur["value"] - prev["value"], spec)
        out["rate"] = round(analysis.growth_rate(prev["value"], cur["value"]), 2)
    return out


def projection_values(spec, region, y0, y1):
    """사전 지표의 장래추계 값 (projection_sources). {"values": {연도: 값}, 시나리오 · 출처}.
    추계 출처가 없거나 그 지역 단위의 추계표가 없으면 None. 추계표가 천 명 단위면 scale 로 명으로"""
    sources = spec.get("projection_sources") or []
    if not sources:
        return None
    regs = _resolve(spec, [region], y0)
    if isinstance(regs, dict):
        return None
    level, code = _level(regs), regs[0]["region_code"]
    for src in sources:
        if src.get("national_only") and level != "전국":
            continue
        if LEVELS[src["level"]] < LEVELS[level]:
            continue
        got = _fetch(src, [code], y0, y1)
        scale = src.get("scale", 1)
        values = {y: _round(v * scale, spec) for (y, _), v in sorted(got.items()) if v is not None}
        if values:
            info = _source_info(src)
            if src.get("basis"):
                info["basis"] = src["basis"]
            return {
                "values": values,
                "scenario": src.get("scenario") or "중위 추계",
                "rounded": src.get("rounded"),
                **info,
            }
    return None
