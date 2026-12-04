"""통계표를 패밀리로 묶는다(table_meta에서 table_families와 family_axes).

표를 합치지 않고 패밀리, 멤버, 판의 관계만 기록한다. 검색은 표 단위로 하고, 결과를 패밀리로 접은 뒤
멤버와 판을 고를 때 이 테이블을 쓴다.

묶는 규칙:

- 판: 같은 조사에서 연도와 신구 표기를 지운 표명이 같은 표다. 띄어쓰기, 기호,
  '및', '의', '별'만 다른 표명도 같다고 본다. 수록 기간이 똑같고 분류 구성이 다르면
  다른 표로 나눈다. edition_order 1은 가장 최신 연도를 담은 판이다.
- 멤버: 표명 끝의 (계), (남), (여)로 성별을, 그 앞의 '-대상'으로 대상을 나눈다.
- 대상 분할: 성별 표기가 없어도 같은 조사, 같은 분류 구성, 같은 '-' 앞부분인 표가
  둘 이상이면 '-' 뒤를 대상으로 본다. '-' 뒤가 지역 단위면 대상이 아니다.
- 지역 분할: 같은 조사, 폴더, 수록 기간, 분류와 항목 구성에서 시도 이름만 다르면
  지역 멤버로 보고 지역 이름을 target에 넣는다.
- 후속판: 표 ID가 옛 표 ID에 '_A'를 붙인 것이고 조사와 분류 ID 구성이 같으면 옛 표의
  멤버에 판으로 붙인다. 인구총조사 표본의 2025년 표는 2020년 표와 번호로 잇는다.
  분류 구성이나 집계 나이가 바뀐 표는 잇지 않는다.

'-시도'와 '-시군구'처럼 지역 수준만 다른 표는 다른 패밀리로 둔다.

만드는 테이블:

- table_families: 표마다 family_id, family_name, target, sex, edition_order, edition,
  renamed_from(이름이 바뀌기 전 표 ID)을 담는다.
- family_axes: 패밀리를 가르는 축(target, sex, edition)과 선택지를 담는다. 선택지가
  둘 이상인 축만 둔다.

두 테이블 모두 table_meta에서 다시 만들 수 있으므로 실행할 때마다 새로 만든다.

Examples:
    docker compose exec api python -m pipeline.build_families
    docker compose exec api python -m pipeline.build_families --dry-run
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
    """이미 있던 패밀리는 저장된 번호를 그대로 쓴다.

    되묻기 중인 대화가 번호로 패밀리를 찾는다.
    """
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
    """테이블을 새로 만들지 않고 바뀐 줄만 고친다.

    서버가 읽는 중에도 잠그지 않는다.
    """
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
