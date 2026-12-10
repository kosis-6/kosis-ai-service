from __future__ import annotations

import re
import threading
import time
from importlib import import_module

from app.core.stats_db import StatsNotLoadedError
from app.core.stats_db import StatsTableMissing as StatsTableMissing
from app.core.stats_db import rows as _rows  # noqa: F401
from app.services.statistics import indicators as ind_mod
from app.services.statistics import lookup
from app.services.statistics.queries import lookup_cells, lookup_metadata, lookup_prepare

LEVELS = {"전국": 0, "시도": 1, "시군구": 2}


REGION_LEVEL = {"전국": "전국", "시도": "시도", "시군구": "시군구", "일반구": "시군구"}


DIFF_UNIT = {"count": None, "ratio": "%p", "index": "포인트"}


YEARLY = "prd_se in ('A', 'F')"


MONTHLY = "prd_se = 'M'"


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


def value(spec, region, year, sex="계", ages=None):
    prep = lookup._prepare(spec, ind_mod.member_names(region), year, year, sex, ages)
    if isinstance(prep, dict):
        return prep
    regs, src, age_codes, label, notes = prep
    if isinstance(region, ind_mod.RegionSet) and not lookup_prepare._additive(spec, src):
        return lookup_prepare._not_additive(spec, region)
    parts: dict = {}
    codes = [r["region_code"] for r in regs]
    vals = lookup._fetch(src, codes, year, year, age_codes, parts)
    code, shown, vals = lookup_cells._as_one(spec, src, region, regs, vals, parts)
    key = (year, code)
    v = vals.get(key)
    extra = {}
    if v is not None and parts:
        num, den = parts["num"].get(key), parts["den"].get(key)
        first = (spec.get("sources") or [{}])[0].get("table")
        formula = spec.get("formula") if src.get("table") == first else None
        extra["operands"] = lookup_prepare._operands(src, num, den, formula)
        extra["scale"] = src.get("den_scale", 100)
    elif v is not None and code != ind_mod.MERGED:
        extra["source_cell"] = lookup_cells._source_cell(src, code, year, year, age_codes)
    return lookup._base(
        spec,
        src,
        label=label,
        region=shown,
        year=year,
        sex="계" if src.get("label") else sex,
        value=lookup_prepare._round(v, spec),
        notes=notes,
        **extra,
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


_also_clear: list = []


def on_table_change(clear):
    """표가 새로 적재돼 표 캐시를 비울 때 함께 부를 함수를 등록한다.

    다른 엔진(askflow)이 가진 표 캐시도 같은 때 비우게 한다. 이 프로세스에서 받은 표는
    clear_table_caches 가, 작업기 등 다른 프로세스가 적재한 표는 refresh_if_reloaded 가 부른다.

    Args:
        clear: 인자 없이 부를 캐시 비우기 함수.

    Returns:
        받은 함수 그대로.
    """
    if clear not in _also_clear:
        _also_clear.append(clear)
    return clear


def clear_table_caches():
    for cached in lookup.TABLE_CACHES:
        cached.cache_clear()
    for clear in _also_clear:
        clear()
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
        clear_table_caches()
    return changed


def data_gap(term):
    words = []
    for w in re.findall(r"[가-힣A-Za-z0-9]+", str(term or "")):
        w = lookup_metadata.TERM_SUFFIX.sub("", w)
        if (
            len(w) >= 2
            and w not in lookup_metadata.TERM_STOP
            and not re.fullmatch(r"\d+(년|대|세)?", w)
        ):
            words.append(w)
    if not words:
        return {"gap": "not_collected"}
    related = {}
    for tbl_id, tbl_nm, label in lookup_metadata._labels():
        if all(w in label for w in words):
            related[tbl_id] = f"{tbl_nm} ({tbl_id})"
    if related:
        return {"gap": "not_implemented", "related": sorted(related.values())[:3]}
    return {"gap": "not_collected"}


_MOVED = {
    "EMPTY_FLAGS": "app.services.statistics.queries.lookup_cells",
    "HIDDEN": "app.services.statistics.queries.lookup_cells",
    "MONTHS": "app.services.statistics.queries.lookup_cells",
    "TABLE_CACHES": "app.services.statistics.queries.lookup_metadata",
    "_additive": "app.services.statistics.queries.lookup_prepare",
    "_age_codes": "app.services.statistics.queries.lookup_cells",
    "_ages": "app.services.statistics.queries.lookup_prepare",
    "_asked_periods": "app.services.statistics.queries.lookup_cells",
    "_band_mismatch": "app.services.statistics.queries.lookup_prepare",
    "_base": "app.services.statistics.queries.lookup_prepare",
    "_codes": "app.services.statistics.queries.lookup_metadata",
    "_codes_db": "app.services.statistics.queries.lookup_metadata",
    "_conds": "app.services.statistics.queries.lookup_cells",
    "_dim_labels": "app.services.statistics.queries.lookup_metadata",
    "_dim_no": "app.services.statistics.queries.lookup_metadata",
    "_districts": "app.services.statistics.queries.lookup_metadata",
    "_effective": "app.services.statistics.queries.lookup_metadata",
    "_fetch": "app.services.statistics.queries.lookup_cells",
    "_fill_cities": "app.services.statistics.queries.lookup_cells",
    "_fill_nation": "app.services.statistics.queries.lookup_cells",
    "_formula_names": "app.services.statistics.queries.lookup_prepare",
    "_in": "app.services.statistics.queries.lookup_metadata",
    "_item_years": "app.services.statistics.queries.lookup_metadata",
    "_item_years_db": "app.services.statistics.queries.lookup_metadata",
    "_items": "app.services.statistics.queries.lookup_metadata",
    "_month_range": "app.services.statistics.queries.lookup_metadata",
    "_operands": "app.services.statistics.queries.lookup_prepare",
    "_pick": "app.services.statistics.queries.lookup_prepare",
    "_prepare": "app.services.statistics.queries.lookup_prepare",
    "_projection": "app.services.statistics.queries.lookup_metadata",
    "_provinces": "app.services.statistics.queries.lookup_metadata",
    "_region_dim": "app.services.statistics.queries.lookup_metadata",
    "_region_dim_db": "app.services.statistics.queries.lookup_metadata",
    "_resolve": "app.services.statistics.queries.lookup_prepare",
    "_sources_for_sex": "app.services.statistics.queries.lookup_metadata",
    "_spans": "app.services.statistics.queries.lookup_series",
    "_sum": "app.services.statistics.queries.lookup_cells",
    "_table": "app.services.statistics.queries.lookup_metadata",
    "_tbl_key": "app.services.statistics.queries.lookup_metadata",
    "_trend_series": "app.services.statistics.queries.lookup_series",
    "_years": "app.services.statistics.queries.lookup_metadata",
    "compare": "app.services.statistics.queries.lookup_series",
    "composition": "app.services.statistics.queries.lookup_series",
    "month_sum": "app.services.statistics.queries.lookup_monthly",
    "parse_age": "app.services.statistics.queries.lookup_metadata",
    "projection_values": "app.services.statistics.queries.lookup_monthly",
    "rank": "app.services.statistics.queries.lookup_series",
    "trend": "app.services.statistics.queries.lookup_series",
    "year_to_date": "app.services.statistics.queries.lookup_monthly",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
