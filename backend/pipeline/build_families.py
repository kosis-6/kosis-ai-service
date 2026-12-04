"""통계표 패밀리 묶기: table_meta → table_families, family_axes

실전 2 기능 정의서 F-19 ③④ (검색 규칙 1장). 표를 합치지 않고 패밀리 → 멤버 → 판 관계만 기록한다.
검색은 표 단위로 하고, 결과를 패밀리로 접은 뒤 멤버·판을 고를 때(F-18) 이 테이블을 쓴다.

묶는 규칙
  판      같은 조사 + 이름 속 연도·신구 표기를 지운 표명이 같은 표.
          '시도별 외국인주민 현황(2007~2015)' / '(2006)' / 연도 없는 표 → 판 3개.
          띄어쓰기·기호만 다른 표명도 같은 표로 본다 (name_key, 팀원 검색 실험 10/31).
          '성별 외국인 - 시군구' / '성별 외국인-시군구', '통근ㆍ통학' / '통근 통학' (52묶음).
          '및'·'의'·'별'만 다른 표명도 같은 표다 (규칙 1.1 ②, scripts/family_check.py R1).
          '성, 연령 및 직업별 인구'(2010) / '성별/연령별/직업별 인구'(2020)
          단, 이름이 같아도 수록 기간이 똑같고 분류 구성이 다른 표는 판이 아니라 다른 표로 나눈다
          ('시도/산업,직업/성별 취업자' / '시도/산업/직업/성별 취업자', 둘 다 1975)
          보여 줄 이름은 최신 판의 표기를 쓴다
          수록 기간으로 구분하고, edition_order 1이 기본 판이다
          (가장 최신 연도를 담은 판 → 그중 기간이 긴 판, 규칙 2.4)
  멤버    표명 끝의 (계)/(남)/(여)로 성별 멤버, 그 앞의 '-대상'으로 대상 멤버를 나눈다.
          '한국국적을 취득한 자-혼인 귀화자(남)' → 패밀리 '한국국적을 취득한 자',
          대상 '혼인 귀화자', 성별 '남'. '-대상'이 없으면 대상 '전체'.
  대상 분할  성별 표기가 없어도 같은 조사 + 같은 분류명 구성 + '-' 앞부분이 같은 표가 둘 이상이면
          '-' 뒤를 대상으로 본다 (규칙 1.2 ②, scripts/family_check.py R2).
          '차별 받은 경험 - 병원 및 복지기관' / '- 가게 및 식당' → 패밀리 '차별 받은 경험'
          '-' 뒤가 지역 단위(시도·시군구·읍면동)면 대상이 아니다
  지역 분할  같은 조사 + 같은 폴더 + 같은 수록 기간 + 같은 분류명·항목명 구성이고 표명이 시도 이름만
          다르면 지역 멤버로 본다 (규칙 1.2 ①, family_check.py R3). 지역 이름은 target에 넣는다.
          '통근통학 인구(서울, 인천, 경기)-시군구' / '(강원)-시군구'
            → 대상 '서울·인천·경기' / '강원'
          같은 폴더·구조라도 이름이 시도 이름 말고 다르면('혼인상태별' / '교육정도별') 묶지 않는다
  '-시도'·'-시군구'처럼 지역 수준만 다른 표는 다른 패밀리로 둔다 (table_meta.region_levels로 판정)
  후속판  이름이 바뀌어 이어지는 표. 표 ID가 옛 표 ID + '_A'이고 같은 조사, 분류 ID 구성이
          같으면 옛 표의 멤버에 판으로 붙인다. 대상 이름은 최신 표 기준.
          'TX_11025_A017 한국국적을 취득한 자(계)(2006~2015)'
            → 'TX_11025_A017_A 이전국적별 한국국적을 취득한 자(계)(2015~2024)'
          'TX_11025_A008 …-국제결혼 이주자(계)' → 'TX_11025_A008_A …-결혼이민자(계)'
          ID는 맞는데 분류 구성이 다른 표는 붙이지 않고 보고에 '확인 필요'로 남긴다
          인구총조사 표본의 2025년 표는 2020년 표와 번호가 같아 번호로 잇는다
          'DT_1PA2003 성별/연령별/이용 교통 수단별 통근 통학 인구(12세 이상)-시군구'
            → 'DT_1PA2503 성별/연령별/통근·통학별/이용 교통수단별 인구(12세 이상)-시군구'
          축의 수나 집계 나이('15세이상' → '19~49세')가 바뀐 표는 잇지 않는다

출력
  table_families  표마다 family_id, family_name, target, sex, edition_order, edition,
                  renamed_from(후속판이면 이름이 바뀌기 전 표 ID)
  family_axes     패밀리를 가르는 축(target / sex / edition)과 선택지. 선택지가 2개 이상인 축만
                  (F-14가 질문에 없는 축만 골라 되묻는다)
  두 테이블 모두 table_meta에서 다시 만들 수 있으므로 실행할 때마다 새로 만든다.

실행 (table_meta 적재 후, 서버 컨테이너 안)
  docker compose exec api python -m pipeline.build_families            # 묶기 + 보고
  docker compose exec api python -m pipeline.build_families --dry-run  # DB 없이 카탈로그로 보고만
"""

import argparse
import re
import sys
from collections import Counter, defaultdict
from importlib import import_module
from typing import Any

from pipeline.families import family_members, family_timelines

EDITION_YEAR = re.compile(r"\s*\(\s*~?\s*\d{4}\s*년?\s*(?:~\s*(?:\d{4}\s*년?)?)?\s*\)")


EDITION_REVISION = re.compile(r"\((?:신|구)\)")


SEX_MEMBER = re.compile(r"\((계|남|여)\)")


SUCCESSOR_ID = re.compile(r"(.+)_A")


# 인구총조사 표본 표: 2025년 표는 2020년 표와 글자·끝 두 자리 번호가 같다 (DT_1PA2003 → DT_1PA2503)
CENSUS_2025_ID = re.compile(r"(DT_1P[A-Z])25(\d\d)")


AGE_BASE = re.compile(r"\d+\s*(?:~\s*\d+\s*)?세(?:\s*이상)?")


TOTAL_TARGET = "전체"


REGION_LEVEL_SUFFIX = re.compile(r"^\s*(시도|시군구|읍면동)\s*$")


SIDO = re.compile(
    "서울특별시|부산광역시|대구광역시|인천광역시|광주광역시|대전광역시|울산광역시|세종특별자치시|"
    "경기도|강원특별자치도|강원도|충청북도|충청남도|전북특별자치도|전라북도|전라남도|경상북도|"
    "경상남도|제주특별자치도|제주도|서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|"
    "전북|전남|경북|경남|제주"
)


DDL = """
CREATE SCHEMA IF NOT EXISTS catalog;
DROP TABLE IF EXISTS catalog.table_families CASCADE;
CREATE TABLE catalog.table_families (
    tbl_id         text PRIMARY KEY REFERENCES catalog.table_meta (tbl_id) ON DELETE CASCADE,
    family_id      text NOT NULL,
    family_name    text NOT NULL,
    target         text,
    sex            text,
    edition_order  int NOT NULL,
    edition        text NOT NULL,
    renamed_from   text
);
CREATE INDEX table_families_family_idx ON catalog.table_families (family_id);
CREATE VIEW catalog.family_axes AS
WITH options AS (
    SELECT family_id, 'target' AS axis, target AS option, min(edition_order) AS sort_key
    FROM catalog.table_families WHERE target IS NOT NULL GROUP BY family_id, target
    UNION ALL
    SELECT family_id, 'sex', sex, min(edition_order)
    FROM catalog.table_families WHERE sex IS NOT NULL GROUP BY family_id, sex
    UNION ALL
    -- 판은 최신 연도를 담은 판 → 기간이 긴 판 순
    SELECT f.family_id, 'edition', f.edition, min(s.start_year - s.end_year * 10000)
    FROM catalog.table_families f JOIN catalog.table_meta s USING (tbl_id)
    GROUP BY f.family_id, f.edition
)
SELECT family_id, axis, array_agg(option ORDER BY option <> '전체', sort_key, option) AS options
FROM options
GROUP BY family_id, axis
HAVING count(*) > 1;
"""


def report(rows: list[dict[str, Any]], unsure: list[tuple[str, str]] | None = None) -> str:
    size = Counter(r["family_id"] for r in rows)
    multi = {f for f, n in size.items() if n > 1}
    member_families = {
        r["family_id"] for r in rows if r["sex"] or r["target"] not in (None, TOTAL_TARGET)
    }
    edition_groups = Counter((r["family_id"], r["target"], r["sex"]) for r in rows)
    names = {r["family_id"]: r["family_name"] for r in rows}
    lines = [
        f"표 {len(rows)}개 → 패밀리 {len(size)}개 (표 2개 이상 {len(multi)}개,"
        f" {sum(size[f] for f in multi)}개 표)",
        f"판이 2개 이상인 멤버: {sum(n > 1 for n in edition_groups.values())}개"
        f" ({sum(n for n in edition_groups.values() if n > 1)}개 표)",
        f"대상·성별·지역 멤버로 나뉜 패밀리: {len(member_families)}개"
        f" ({sum(size[f] for f in member_families)}개 표)",
        "표가 많은 패밀리: " + ", ".join(f"{names[f]} {n}" for f, n in size.most_common(5)),
        f"이름이 바뀐 후속판 연결: {sum(r['renamed_from'] is not None for r in rows)}개 표",
    ]
    if unsure:
        lines.append(f"후속판 확인 필요 (ID는 맞는데 분류 구성이 다름): {unsure}")
    return "\n".join(lines)


FAMILY_COLUMNS = (
    "tbl_id",
    "family_id",
    "family_name",
    "target",
    "sex",
    "edition_order",
    "edition",
    "renamed_from",
)


def load(rows: list[dict[str, Any]], url: str) -> int:
    import psycopg

    with psycopg.connect(url) as conn:
        conn.execute(DDL)
        copy_sql = f"COPY catalog.table_families ({', '.join(FAMILY_COLUMNS)}) FROM STDIN"
        with conn.cursor().copy(copy_sql) as copy:
            for r in rows:
                copy.write_row(tuple(r[c] for c in FAMILY_COLUMNS))
        return conn.execute("SELECT count(*) FROM catalog.family_axes").fetchone()[0]


def keep_ids(rows: list[dict[str, Any]], old: dict[str, str]) -> None:
    """이미 있던 패밀리는 저장된 번호를 그대로 쓴다. 되묻기 중인 대화가 번호로 패밀리를 찾는다"""
    members: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        members[r["family_id"]].append(r["tbl_id"])
    votes = [
        (n, family_id, old_id)
        for family_id, tables in members.items()
        for old_id, n in Counter(old[t] for t in tables if t in old).items()
    ]
    kept: dict[str, str] = {}
    used: set[str] = set()
    for _, family_id, old_id in sorted(votes, key=lambda v: (-v[0], v[2], v[1])):
        if family_id not in kept and old_id not in used:
            kept[family_id] = old_id
            used.add(old_id)
    last = max((int(i.removeprefix("FAM_")) for i in old.values()), default=0)
    for family_id in sorted(set(members) - set(kept)):
        last += 1
        kept[family_id] = f"FAM_{last:04d}"
    for r in rows:
        r["family_id"] = kept[r["family_id"]]


def update(conn: Any, rows: list[dict[str, Any]]) -> int:
    """테이블을 새로 만들지 않고 바뀐 줄만 고친다. 서버가 읽는 중에도 잠그지 않는다"""
    old = dict(conn.execute("SELECT tbl_id, family_id FROM catalog.table_families").fetchall())
    keep_ids(rows, old)
    cols = ", ".join(FAMILY_COLUMNS)
    values = FAMILY_COLUMNS[1:]
    changed = 0
    with conn.cursor() as cur:
        for r in rows:
            cur.execute(
                f"INSERT INTO catalog.table_families AS f ({cols})"
                f" VALUES ({', '.join(['%s'] * len(FAMILY_COLUMNS))})"
                f" ON CONFLICT (tbl_id) DO UPDATE SET"
                f" {', '.join(f'{c} = EXCLUDED.{c}' for c in values)}"
                f" WHERE ({', '.join(f'f.{c}' for c in values)})"
                f" IS DISTINCT FROM ({', '.join(f'EXCLUDED.{c}' for c in values)})",
                [r[c] for c in FAMILY_COLUMNS],
            )
            changed += cur.rowcount
    return changed


def fetch_tables(conn: Any) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT tbl_id, survey_name, table_name, start_year, end_year, classifications,"
            " items, path_texts"
            " FROM catalog.table_meta"
        ).fetchall()


def read_tables(url: str) -> list[dict[str, Any]]:
    import psycopg

    with psycopg.connect(url) as conn:
        return fetch_tables(conn)


def main() -> int:
    from pipeline.load_catalog import database_url, read_catalog

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="DB 없이 카탈로그로 묶기·보고만")
    args = parser.parse_args()

    if args.dry_run:
        tables = read_catalog()
        rows = family_timelines.build(tables)
        print(report(rows, family_members.successors(tables)[1]))
        print("\n--dry-run: DB에는 넣지 않음")
        return 0
    url = database_url()
    tables = read_tables(url)
    if not tables:
        print("table_meta가 비어 있음. pipeline.load_catalog를 먼저 실행", file=sys.stderr)
        return 1
    rows = family_timelines.build(tables)
    print(report(rows, family_members.successors(tables)[1]))
    axes = load(rows, url)
    print(f"\ntable_families 적재 완료: {len(rows)}행 · family_axes {axes}행")
    return 0


_MOVED = {
    "age_base": "pipeline.families.family_members",
    "build": "pipeline.families.family_timelines",
    "edition_name": "pipeline.families.family_members",
    "member_of": "pipeline.families.family_members",
    "name_key": "pipeline.families.family_members",
    "region_label": "pipeline.families.family_members",
    "strip_region": "pipeline.families.family_members",
    "successors": "pipeline.families.family_members",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    sys.exit(main())
