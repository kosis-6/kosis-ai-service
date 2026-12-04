"""원본 통계 지역명을 행정구역 코드로 변환한다."""

import pandas as pd

from pipeline.region_map import REGION_COLUMN, RegionIndex, Source, map_rows

SIDO_ALIASES = {
    "00": ["전국", "전체", "계", "합계"],
    "11": ["서울", "서울시"],
    "26": ["부산", "부산시"],
    "27": ["대구", "대구시"],
    "28": ["인천", "인천시"],
    "29": ["광주"],
    "30": ["대전", "대전시"],
    "31": ["울산", "울산시"],
    "36": ["세종", "세종시"],
    "41": ["경기"],
    "43": ["충북"],
    "44": ["충남"],
    "46": ["전남"],
    "47": ["경북"],
    "48": ["경남"],
    "50": ["제주", "제주도"],
    "51": ["강원", "강원도"],
    "52": ["전북", "전라북도"],
    "12": ["전남광주", "광주전남"],
}


REGION_CHANGES = [
    (2010, "경남 창원시·마산시·진해시가 창원시로 통합", "48110,48160,48190,48120"),
    (2012, "세종특별자치시 출범 (충남 연기군 폐지)", "36,36110,44730"),
    (2012, "충남 당진군이 당진시로 전환", "44830,44270"),
    (2013, "경기 여주군이 여주시로 전환", "41730,41670"),
    (2014, "충북 청주시·청원군 통합", "43710"),
    (2016, "경기 부천시 일반구(원미·소사·오정) 폐지", "41195,41197,41199"),
    (2018, "인천 남구가 미추홀구로 명칭 변경", "28170,28177"),
    (2023, "경북 군위군이 대구광역시로 편입", "47720,27720"),
    (2023, "강원도가 강원특별자치도로 전환", "51"),
    (2024, "전라북도가 전북특별자치도로 전환", "52"),
    (2024, "경기 부천시 일반구(원미·소사·오정) 재설치", "41192,41194,41196"),
    (2026, "경기 화성시 일반구 신설 (2026-02-01)", "41590,41592,41594,41591,41593,41595,41597"),
    (
        2026,
        "광주광역시와 전라남도가 전남광주통합특별시로 통합 (2026-07-01 출범)",
        "29,46,12,"
        "29110,29140,29155,29170,29200,"
        "46110,46130,46150,46170,46230,46710,46720,46730,46770,46780,46790,"
        "46800,46810,46820,46830,46840,46860,46870,46880,46890,46900,46910,"
        "12110,12130,12150,12170,12190,12210,12240,12270,12300,12330,"
        "12710,12720,12730,12740,12750,12760,12770,12780,12790,"
        "12800,12810,12820,12830,12840,12850,12860,12870",
    ),
    (
        2026,
        "인천 행정구역 개편 (2026-07-01): 중구·동구 → 제물포구·영종구, 서구 → 서해구·검단구",
        "28110,28140,28260,28125,28155,28275,28290",
    ),
]


REGION_LAST_YEAR = {
    "29": 2025,
    "46": 2025,
    "29110": 2025,
    "29140": 2025,
    "29155": 2025,
    "29170": 2025,
    "29200": 2025,
    "46110": 2025,
    "46130": 2025,
    "46150": 2025,
    "46170": 2025,
    "46230": 2025,
    "46710": 2025,
    "46720": 2025,
    "46730": 2025,
    "46770": 2025,
    "46780": 2025,
    "46790": 2025,
    "46800": 2025,
    "46810": 2025,
    "46820": 2025,
    "46830": 2025,
    "46840": 2025,
    "46860": 2025,
    "46870": 2025,
    "46880": 2025,
    "46890": 2025,
    "46900": 2025,
    "46910": 2025,
    "41592": 2025,
    "41594": 2025,
    "28110": 2025,
    "28114": 2025,
    "28118": 2025,
    "28140": 2025,
    "28260": 2025,
    "28265": 2025,
}


NEW_REGIONS = [
    ("12", "전남광주통합특별시", "시도", 2026),
    ("28125", "제물포구", "시군구", 2026),
    ("28155", "영종구", "시군구", 2026),
    ("28275", "서해구", "시군구", 2026),
    ("28290", "검단구", "시군구", 2026),
    ("41591", "만세구", "일반구", 2026),
    ("41593", "효행구", "일반구", 2026),
    ("41595", "병점구", "일반구", 2026),
    ("41597", "동탄구", "일반구", 2026),
    ("12110", "목포시", "시군구", 2026),
    ("12130", "여수시", "시군구", 2026),
    ("12150", "순천시", "시군구", 2026),
    ("12170", "나주시", "시군구", 2026),
    ("12190", "광양시", "시군구", 2026),
    ("12210", "동구", "시군구", 2026),
    ("12240", "서구", "시군구", 2026),
    ("12270", "남구", "시군구", 2026),
    ("12300", "북구", "시군구", 2026),
    ("12330", "광산구", "시군구", 2026),
    ("12710", "담양군", "시군구", 2026),
    ("12720", "곡성군", "시군구", 2026),
    ("12730", "구례군", "시군구", 2026),
    ("12740", "고흥군", "시군구", 2026),
    ("12750", "보성군", "시군구", 2026),
    ("12760", "화순군", "시군구", 2026),
    ("12770", "장흥군", "시군구", 2026),
    ("12780", "강진군", "시군구", 2026),
    ("12790", "해남군", "시군구", 2026),
    ("12800", "영암군", "시군구", 2026),
    ("12810", "무안군", "시군구", 2026),
    ("12820", "함평군", "시군구", 2026),
    ("12830", "영광군", "시군구", 2026),
    ("12840", "장성군", "시군구", 2026),
    ("12850", "완도군", "시군구", 2026),
    ("12860", "진도군", "시군구", 2026),
    ("12870", "신안군", "시군구", 2026),
]


PLACEHOLDER_REGIONS = {
    "12": (
        "전남광주통합특별시",
        2026,
        "통합특별시 출범(2026-07-01) 전 기간의 자리값으로 실제 자료 아님",
    ),
}


def build_regions(con):
    con.sql("""
        create temp table r0 as
        select c1_id as region_code, any_value(c1_nm) as region_name,
               any_value(c1_level)::int as lvl,
               min(period)::int as first_year, max(period)::int as last_year
        from raw where tbl_id = 'DT_1B04006'
        group by c1_id
    """)
    con.sql("""
        create table regions as
        select r.region_code, r.region_name,
               case when r.region_code = '00' then '전국'
                    when r.lvl = 1 then '시도'
                    when r.region_name like '%출장소' then '출장소'
                    when exists (
                        select 1 from r0 c
                        where c.lvl = 2 and c.region_code <> r.region_code
                          and c.region_code like '%0' and c.region_name like '%시%'
                          and left(c.region_code, 4) = left(r.region_code, 4)
                    ) then '일반구'
                    else '시군구' end as kind,
               case when r.lvl = 1 then null else left(r.region_code, 2) end as sido_code,
               r.first_year, r.last_year
        from r0 r
    """)
    con.sql("""
        alter table regions add column sido_name varchar;
        update regions set sido_name = s.region_name
        from regions s where s.region_code = regions.sido_code;
        alter table regions add column is_basic boolean;
        update regions set is_basic = (kind = '시군구');
        alter table regions add column path varchar;
        update regions set path = case when sido_name is null then region_name
                                       else sido_name || ' > ' || region_name end;
    """)
    con.sql("""
        alter table regions add column valid_from int;
        alter table regions add column valid_to int;
        update regions set
            valid_from = case when first_year = (select min(first_year) from regions)
                              then null else first_year end,
            valid_to   = case when last_year  = (select max(last_year)  from regions)
                              then null else last_year  end;
    """)
    for code, last in REGION_LAST_YEAR.items():
        con.execute("update regions set valid_to = ? where region_code = ?", [last, code])
    for code, name, kind, valid_from in NEW_REGIONS:
        sido_code = None if kind == "시도" else code[:2]
        sido_name = None
        if sido_code:
            rows = con.execute(
                "select region_name from regions where region_code = ?", [sido_code]
            ).fetchall()
            if not rows:
                raise ValueError(
                    f"NEW_REGIONS: {code} {name}의 시도({sido_code})가 regions에 없습니다. "
                    "시도를 시군구보다 먼저 적어 주세요"
                )
            sido_name = rows[0][0]
        path = f"{sido_name} > {name}" if sido_name else name
        con.execute(
            """
            insert into regions
                (region_code, region_name, kind, sido_code, sido_name, is_basic, path, valid_from)
            values (?, ?, ?, ?, ?, ?, ?, ?)
        """,
            [code, name, kind, sido_code, sido_name, kind == "시군구", path, valid_from],
        )

    alias_rows = [(a, code) for code, names in SIDO_ALIASES.items() for a in names]
    alias_rows += con.sql(
        "select region_name, region_code from regions "
        "where sido_name is null or region_name != sido_name"
    ).fetchall()
    con.register("alias_df", pd.DataFrame(alias_rows, columns=["alias", "region_code"]))
    con.sql("create table region_aliases as select distinct alias, region_code from alias_df")
    con.unregister("alias_df")

    con.register(
        "chg_df", pd.DataFrame(REGION_CHANGES, columns=["year", "description", "region_codes"])
    )
    con.sql("create table region_changes as select * from chg_df")
    con.unregister("chg_df")


def build_region_map(con):
    parts = []
    for (tbl_id,) in con.sql("select distinct tbl_id from raw").fetchall():
        col = REGION_COLUMN.get(tbl_id, "c1")
        if col is None:
            continue
        parts.append(f"""
            select distinct tbl_id, org_id, {col[1:]}::smallint as src_dim,
                   {col}_id as src_code, {col}_nm as src_name,
                   {col}_level as src_level, {col}_path as src_path
            from raw where tbl_id = '{tbl_id}'
        """)
    src = con.sql(" union all ".join(parts)).df()
    regions = con.sql("select region_code, region_name, kind, path from regions").fetchall()
    idx = RegionIndex(regions)

    rows = []
    for row in src.itertuples():
        source = Source(row.src_code, row.src_name, row.src_level, row.src_path)
        rows += map_rows(idx, row.tbl_id, row.org_id, row.src_dim, [source])

    con.register("map_df", pd.DataFrame(rows))
    con.sql("""
        create table region_code_map as
        select m.*, g.valid_from, g.valid_to
        from map_df m left join regions g using (region_code)
    """)
    con.unregister("map_df")
