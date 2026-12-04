"""통계표의 단위와 원본 통계값을 정규화한다."""

import json
import os
import re
from pathlib import Path

import pandas as pd

from pipeline.preprocessing import preprocess_regions
from pipeline.region_map import REGION_COLUMN

RAW_DIR = Path(__file__).resolve().parents[2] / os.environ.get(
    "KOSIS_RAW_DIR", "data/raw/kosis_zip/processed"
)


ORG_NAMES = {"101": "국가데이터처 (구 통계청)", "110": "행정안전부"}


PROJECTION_TABLES = {"DT_1BPB002", "DT_1BPB003", "DT_1BPB101"}


PROJECTION_BASE_YEAR = 2022


LABEL_COLUMN = {
    "INH_1B8000F_01": "c1_nm",
    "DT_1BPB002": "c3_nm",
    "DT_1BPB003": "c3_nm",
    "DT_1BPB101": "c3_nm",
}


AGE_UNIT = {
    "DT_1B04006": "1세",
    "DT_1BPB101": "1세",
    "DT_1B26002": "5세",
    "DT_1B81A12": "5세",
    "DT_1MR2060": "5세",
}


MISSING_REASONS = {
    "-": "해당 자료 없음",
    "*": "비밀보호 (5 미만)",
    "x": "비밀보호",
    "X": "비밀보호",
    "…": "미상",
}


TABLE_MISSING_REASON = {"DT_1MR2060": "비밀보호 (개인정보 보호를 위해 5 미만 값 비공개)"}


UNIT_OVERRIDES = {
    ("DT_1B81A21", "T1"): "가임여성 1명당 명",
    **{("DT_1B81A21", f"T{i}"): "해당 연령 여자인구 1천 명당 명" for i in range(2, 9)},
    ("DT_1B81A23", "T1"): "명",
}


LABEL_UNIT_RULES = [
    ("합계출산율", "가임여성 1명당 명"),
    ("TFR", "가임여성 1명당 명"),
    ("출생성비", "여아 100명당 남아 수"),
    ("(?<!구)성비", "여자 100명당 남자 수"),
    ("부양비", "생산연령인구 100명당 명"),
    ("노령화지수", "유소년인구 100명당 명"),
]


UNIT_IN_PARENS = re.compile(r"\((명|천명|건|%|천명당|세)\)")


TABLE_DEFAULT_UNIT = {"DT_1BPB101": "여자 1명당 명", "TX_11025_A000_A": "명"}


def resolve_unit(tbl_id, item_id, label, raw_unit):
    if (tbl_id, item_id) in UNIT_OVERRIDES:
        return UNIT_OVERRIDES[(tbl_id, item_id)]
    for pattern, unit in LABEL_UNIT_RULES:
        if re.search(pattern, label):
            return unit
    m = UNIT_IN_PARENS.search(label)
    if m:
        return m.group(1)
    if raw_unit:
        return raw_unit
    return TABLE_DEFAULT_UNIT.get(tbl_id)


def build_catalog(con):
    rows = []
    for path in sorted(RAW_DIR.glob("*.meta.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        tbl_id = meta["tbl_id"]
        rows.append(
            {
                "tbl_id": tbl_id,
                "tbl_nm": meta["tbl_nm"],
                "org_id": meta["org_id"],
                "org_nm": ORG_NAMES.get(meta["org_id"]),
                "start_year": int(meta["start"]),
                "end_year": int(meta["end"]),
                "is_projection_table": tbl_id in PROJECTION_TABLES,
                "age_unit": AGE_UNIT.get(tbl_id),
                "items": json.dumps(meta["items"], ensure_ascii=False),
                "classes": json.dumps(meta["classes"], ensure_ascii=False),
                "rows": meta["rows"],
                "collected_at": meta.get("collected_at"),
            }
        )
    con.register("catalog_df", pd.DataFrame(rows))
    con.sql("create table catalog as select * from catalog_df")
    con.sql(
        "alter table catalog alter column collected_at type timestamp using collected_at::timestamp"
    )
    con.unregister("catalog_df")


def build_facts(con):
    keys = con.sql("select distinct tbl_id, item_id, label, unit from raw").df()
    keys["clean_unit"] = [
        resolve_unit(
            r.tbl_id, r.item_id, r.label or "", r.unit if isinstance(r.unit, str) else None
        )
        for r in keys.itertuples()
    ]
    con.register("unit_df", keys)

    region_sql = " ".join(
        f"when '{t}' then {col}_id" if col else f"when '{t}' then null"
        for t, col in REGION_COLUMN.items()
    )
    region_nm_sql = " ".join(
        f"when '{t}' then {col}_nm" if col else f"when '{t}' then null"
        for t, col in REGION_COLUMN.items()
    )
    src_code = f"case r.tbl_id {region_sql} else r.c1_id end"
    src_name = f"case r.tbl_id {region_nm_sql} else r.c1_nm end"
    placeholder_reason = (
        "case "
        + " ".join(
            f"when {src_code} = '{code}' and {src_name} = '{name}' "
            f"and r.period::int < {year} then '{reason}'"
            for code, (name, year, reason) in preprocess_regions.PLACEHOLDER_REGIONS.items()
        )
        + " end"
    )

    missing_sql = " ".join(f"when '{k}' then '{v}'" for k, v in MISSING_REASONS.items())
    table_missing_sql = " ".join(f"when '{t}' then '{v}'" for t, v in TABLE_MISSING_REASON.items())
    proj_list = ", ".join(f"'{t}'" for t in PROJECTION_TABLES)

    con.sql(f"""
        create table facts as
        select r.tbl_id,
               r.period::int as year,
               r.item_id, r.item_nm, r.label,
               m.region_code, m.match_method as region_match,
               r.c1_id, r.c1_nm, r.c2_id, r.c2_nm, r.c3_id, r.c3_nm,
               case when {placeholder_reason} is null
                         and pg_input_is_valid(r.value, 'double precision')
                    then r.value::double precision end as value,
               u.clean_unit as unit,
               r.value is null or {placeholder_reason} is not null as is_missing,
               r.value_flag as missing_symbol,
               coalesce({placeholder_reason},
                        case when r.value is null
                             then coalesce(case r.value_flag {missing_sql} end,
                                           case r.tbl_id {table_missing_sql} end,
                                           '값 없음') end) as missing_reason,
               case when r.tbl_id in ({proj_list})
                    then trim(split_part(r.c1_nm, '(', 1)) end as scenario,
               r.tbl_id in ({proj_list})
                   and r.period::int > {PROJECTION_BASE_YEAR} as is_projection,
               case when pg_input_is_valid(r.last_changed, 'date')
                    then r.last_changed::date end as last_changed
        from raw r
        left join unit_df u
               on u.tbl_id = r.tbl_id and u.item_id = r.item_id
              and u.label is not distinct from r.label and u.unit is not distinct from r.unit
        left join region_code_map m
               on m.tbl_id = r.tbl_id
              and m.src_code = {src_code}
              -- 그 연도에 유효한 코드만 (예: 부천 원미구 2015년 → 41195, 2024년 → 41192)
              -- 장래추계는 추계 당시(2022년) 행정구역 기준이라 예외 (예: 광주광역시 2030년 추계)
              and (r.tbl_id in ({proj_list}) or (
                   (m.valid_from is null or r.period::int >= m.valid_from)
                   and (m.valid_to is null or r.period::int <= m.valid_to)))
        -- 연 단위 자료만 (월·분기 자료가 섞이면 같은 year에 값이 여러 개 생김,
        -- lookup.py의 YEARLY와 같은 기준)
        where r.prd_se in ('A', 'F')
    """)
    con.unregister("unit_df")


def build_population(con):
    con.sql("""
        create table population as
        select period::int as year,
               c1_id as region_code,
               case item_id when 'T2' then '계' when 'T3' then '남' when 'T4' then '여' end as sex,
               case when c2_nm = '계' then null
                    else substring(c2_nm from '(\\d+)')::int end as age,
               c2_nm like '%이상' as is_open_age,
               c2_nm as age_label,
               value::bigint as population
        from raw where tbl_id = 'DT_1B04006'
    """)
