"""표의 항목·지역·기간 메타데이터와 캐시 버전을 확인한다."""

from __future__ import annotations

import re
from functools import lru_cache

from app.core.stats_db import StatsTableMissing
from app.services.statistics import indicators as ind_mod
from app.services.statistics import lookup, partial_table
from app.services.statistics.queries import lookup_cells
from pipeline.region_map import find_region_dim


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
    if sex in lookup.SEX_WORDS and any(src.get("by_sex") for src in sources):
        return [src for src in sources if sex in src.get("by_sex", {})]
    return sources


@lru_cache
def _table(tbl_id):
    c = lookup._rows(
        "select tbl_nm, org_nm, start_year, end_year from catalog where tbl_id = ?", [tbl_id]
    )
    if not c:
        c = lookup._rows(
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
    r = lookup._rows(
        "select t.tbl_key from stat_table t join stat_load l using (tbl_key) where t.tbl_id = ?",
        [tbl_id],
    )
    if not r:
        raise StatsTableMissing(f"{tbl_id} 수치가 raw.stat_value에 적재되지 않았습니다", tbl_id)
    return r[0]["tbl_key"]


def _codes(tbl_id, dim_no):
    if (part := partial_table.active(tbl_id)) is not None:
        return partial_table.codes(part, dim_no)
    return lookup._codes_db(tbl_id, dim_no)


@lru_cache
def _codes_db(tbl_id, dim_no):
    return {
        r["code"]: (r["code_key"], r["name"])
        for r in lookup._rows(
            "select code, code_key, name from stat_code where tbl_key = ? and dim_no = ?",
            [lookup._tbl_key(tbl_id), dim_no],
        )
    }


def _dim_no(col):
    return 0 if col.startswith("item") else int(col[1])


def _in(column, tbl_id, dim_no, codes):
    known = lookup._codes(tbl_id, dim_no)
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
    r = lookup._rows("select is_projection_table from catalog where tbl_id = ?", [tbl_id])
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
    return lookup._region_dim_db(tbl_id)


@lru_cache
def _region_dim_db(tbl_id):
    r = lookup._rows("select min(src_dim) as d from region_code_map where tbl_id = ?", [tbl_id])
    if r[0]["d"] is not None:
        return r[0]["d"]
    dims = lookup._rows(
        "select dim_no, name from stat_dimension where tbl_key = ? and dim_no > 0",
        [lookup._tbl_key(tbl_id)],
    )
    return find_region_dim(tbl_id, [(d["dim_no"], d["name"]) for d in dims])


def _item_years(tbl_id, item_ids):
    if (part := partial_table.active(tbl_id)) is not None:
        return partial_table.item_years(part, item_ids)
    return lookup._item_years_db(tbl_id, item_ids)


@lru_cache
def _item_years_db(tbl_id, item_ids):
    cond, keys = lookup._in("item_key", tbl_id, 0, item_ids)
    r = lookup._rows(
        "select min(period) as lo, max(period) as hi from stat_value"
        f" where tbl_key = ? and {lookup.YEARLY} and {cond}",
        [lookup._tbl_key(tbl_id), *keys],
    )[0]
    return r["lo"], r["hi"]


def _items(src):
    v = src.get("item_id")
    return tuple(v) if isinstance(v, list) else (v,)


def _years(src):
    if src.get("years"):
        lo, hi = src["years"]
        return lo, hi
    if (months := lookup_cells.MONTHS.get()) is not None:
        lo, hi = _month_range(src["table"], _items(src))
        if lo is None:
            return None, None
        last = hi // 100 if hi % 100 >= months[1] else hi // 100 - 1
        return lo // 100, last
    return lookup._item_years(src["table"], _items(src))


def parse_age(text):
    if "청년" in text:
        return None
    for pattern, to_band in lookup.AGE_NAMES:
        if m := pattern.search(text):
            return to_band(m)
    return None


def _dim_labels(tbl_id, dim):
    if partial_table.active(tbl_id) is not None:
        return _dim_labels_db.__wrapped__(tbl_id, dim)
    return _dim_labels_db(tbl_id, dim)


@lru_cache
def _dim_labels_db(tbl_id, dim):
    return tuple(
        sorted((code, name) for code, (_, name) in lookup._codes(tbl_id, _dim_no(dim)).items())
    )


@lru_cache
def _districts():
    """시 코드 → 그 시의 일반구 [(코드, 시작 연도, 끝 연도)]. 일반구 코드의 앞 네 자리에 0을 붙이면
    그 시의 코드다 (장안구 41111 → 수원시 41110, 의창구 48121 → 창원시 48120)"""
    try:
        rows = lookup._rows(
            "select region_code, valid_from, valid_to from regions where kind = '일반구'"
        )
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
        rows = lookup._rows(
            "select region_code, valid_from, valid_to from regions where kind = '시도'"
        )
    except Exception:
        return []
    return [(str(r["region_code"]), r["valid_from"], r["valid_to"]) for r in rows]


TERM_SUFFIX = re.compile(r"(수|율|률|비율|비중|건수|인구|현황|통계)$")


TERM_STOP = {"인구", "통계", "비율", "비중", "수", "명", "건", "얼마", "몇"}


@lru_cache
def _labels():
    rows = lookup._rows(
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
    cond, keys = lookup._in("item_key", tbl_id, 0, item_ids)
    r = lookup._rows(
        "select min(period) as lo, max(period) as hi from stat_value"
        f" where tbl_key = ? and {lookup.MONTHLY} and {cond}",
        [lookup._tbl_key(tbl_id), *keys],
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
