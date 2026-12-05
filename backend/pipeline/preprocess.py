import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.preprocessing import preprocess_facts, preprocess_regions  # noqa: E402
from pipeline.stats_build import Build  # noqa: E402


def load_raw(con):
    files = sorted(preprocess_facts.RAW_DIR.glob("*.csv"))
    headers = {}
    for path in files:
        with path.open(encoding="utf-8-sig", newline="") as f:
            headers[path] = next(csv.reader(f))
    columns = list(dict.fromkeys(c for header in headers.values() for c in header))
    con.sql(f"create temp table raw ({', '.join(f'{c} text' for c in columns)})")
    for path in files:
        with path.open(encoding="utf-8-sig", newline="") as f:
            con.copy_csv("raw", headers[path], f)
    label_sql = " ".join(
        f"when '{t}' then {col}" for t, col in preprocess_facts.LABEL_COLUMN.items()
    )
    con.sql("alter table raw add column label varchar")
    con.sql(f"update raw set label = case tbl_id {label_sql} else item_nm end")


def print_summary(con):
    print("\n[테이블 행 수]")
    for t in [
        "catalog",
        "regions",
        "region_aliases",
        "region_changes",
        "region_code_map",
        "facts",
        "population",
    ]:
        print(f"  {t:16s} {con.sql(f'select count(*) from {t}').fetchall()[0][0]:>10,}")

    print("\n[지역 종류]")
    print(
        con.sql("select kind, count(*) n from regions group by 1 order by 1")
        .df()
        .to_string(index=False)
    )

    print("\n[지역 연결 방식] (원본 지역 코드 기준)")
    print(
        con.sql("""
        select coalesce(match_method, '연결 안 함') as method, count(*) as n
        from region_code_map group by 1 order by 2 desc
    """)
        .df()
        .to_string(index=False)
    )

    print("\n[연결하지 않은 지역 사유]")
    print(
        con.sql("""
        select unmatched_reason, count(*) as n, string_agg(distinct tbl_id, ', ') as tables
        from region_code_map where region_code is null group by 1 order by 2 desc
    """)
        .df()
        .to_string(index=False)
    )

    print("\n[지역 연결 검증] 모두 0이어야 정상")
    projection_tables = ", ".join(f"'{t}'" for t in preprocess_facts.PROJECTION_TABLES)
    checks = {
        "코드는 연결됐지만 이름이 다른 행": """
            select count(*) from region_code_map m join regions r using (region_code)
            where m.match_method = 'code'
              and regexp_replace(m.src_name, '\\s', '', 'g')
                  <> regexp_replace(r.region_name, '\\s', '', 'g')""",
        "연결 과정에서 늘어난/줄어든 행 수": (
            "select (select count(*) from facts) - (select count(*) from raw)"
        ),
        "같은 표·연도·지역에 원본 코드가 2개 이상 (합산 시 중복)": """
            select count(*) from (
                select tbl_id, year, region_code, c1_id, c2_id, c3_id, item_id
                from facts where region_code is not null
                group by 1, 2, 3, 4, 5, 6, 7 having count(*) > 1) d""",
        "유효 기간 밖 연도에 연결된 행 (장래추계 제외)": f"""
            select count(*) from facts f join regions r using (region_code)
            where f.tbl_id not in ({projection_tables})
              and ((r.valid_from is not null and f.year < r.valid_from)
                   or (r.valid_to is not null and f.year > r.valid_to))""",
    }
    for title, sql in checks.items():
        print(f"  {title}: {con.sql(sql).fetchall()[0][0]}")

    print("\n[단위가 정해지지 않은 지표]")
    print(
        con.sql("""
        select distinct tbl_id, item_id, label from facts where unit is null order by 1, 2
    """)
        .df()
        .to_string(index=False)
        or "  없음"
    )

    print("\n[결측] (표별)")
    print(
        con.sql("""
        select tbl_id, count(*) filter (where is_missing) as missing,
               string_agg(distinct missing_reason, ', ') as reasons
        from facts group by 1 having count(*) filter (where is_missing) > 0 order by 1
    """)
        .df()
        .to_string(index=False)
    )

    bad = con.sql("select count(*) from facts where not is_missing and value is null").fetchall()[
        0
    ][0]
    print(f"\n[숫자 변환 실패] {bad}건")


def main():
    if not preprocess_facts.RAW_DIR.exists():
        raise SystemExit(f"원본 폴더가 없습니다: {preprocess_facts.RAW_DIR}")
    con = Build()
    con.reset()
    print("1/5 catalog")
    preprocess_facts.build_catalog(con)
    print("2/5 raw 읽기")
    load_raw(con)
    print("3/5 regions")
    preprocess_regions.build_regions(con)
    preprocess_regions.build_region_map(con)
    print("4/5 facts")
    preprocess_facts.build_facts(con)
    print("5/5 population")
    preprocess_facts.build_population(con)
    print_summary(con)
    con.close()
    print("\n완료: build 스키마")


if __name__ == "__main__":
    main()
