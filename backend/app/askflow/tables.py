"""표 정보: 표 고르기 · 계산 계획 LLM에 보여 줄 표 구조 설명과, 표의 수록 시점.

catalog.table_meta(표 2,585개)를 읽기만 한다. 사전 · 지표 정의는 쓰지 않는다.
"""

import json
import re
from functools import lru_cache

from app.core.stats_db import rows

REGION_AXIS = re.compile(r"행정구역|시도|시군구|읍면동|지역")
MAX_VALUES = 40  # 분류 축마다 보여 줄 칸 수


@lru_cache(maxsize=4096)
def describe(tbl_id: str) -> str | None:
    """표 이름 · 기관 · 수록 기간 · 지역 단위 · 분류 축과 칸 · 항목(단위) · 주석 앞부분"""
    got = rows(
        "select table_name, organization, survey_name, start_year, end_year, cycles,"
        " region_levels, classifications, items, left(coalesce(comment_text, ''), 500) as comment"
        " from catalog.table_meta where tbl_id = ?",
        (tbl_id,),
    )
    if not got:
        return None
    t = got[0]
    classes = _json(t["classifications"])
    items = _json(t["items"])
    lines = [
        f"표 이름: {t['table_name']}",
        f"기관 · 조사: {t['organization']} · {t['survey_name']}",
        f"수록 기간: {t['start_year']}~{t['end_year']} ({', '.join(t['cycles'] or [])})",
        f"지역 단위: {', '.join(t['region_levels'] or []) or '없음'}",
    ]
    for c in classes:
        values = c.get("values") or []
        name = c.get("name") or ""
        if REGION_AXIS.search(name):
            lines.append(f"분류 축 '{name}': 지역 {len(values)}개 (예: {', '.join(values[:6])} …)")
        else:
            more = f" … 외 {len(values) - MAX_VALUES}개" if len(values) > MAX_VALUES else ""
            lines.append(f"분류 축 '{name}': {', '.join(values[:MAX_VALUES])}{more}")
    shown = items[:MAX_VALUES]
    lines.append("항목: " + ", ".join(f"{i['name']}({i.get('unit') or ''})" for i in shown))
    if t["comment"]:
        lines.append("주석 앞부분: " + t["comment"].replace("\n", " "))
    return "\n".join(lines)


@lru_cache(maxsize=4096)
def brief(tbl_id: str) -> str | None:
    """다음 후보 표용 짧은 설명 (계획 입력이 길어지지 않게).
    이름 · 기관 · 기간 · 지역 단위 · 축 이름 · 항목"""
    got = rows(
        "select table_name, organization, start_year, end_year, cycles, region_levels,"
        " classifications, items from catalog.table_meta where tbl_id = ?",
        (tbl_id,),
    )
    if not got:
        return None
    t = got[0]
    axes = ", ".join(
        f"{c.get('name')}({len(c.get('values') or [])}칸)" for c in _json(t["classifications"])
    )
    items = [i["name"] for i in _json(t["items"])]
    more = f" 외 {len(items) - 15}개" if len(items) > 15 else ""
    return (
        f"{t['table_name']} · {t['organization']} · {t['start_year']}~{t['end_year']}"
        f" ({', '.join(t['cycles'] or [])})"
        f" · 지역 단위 {', '.join(t['region_levels'] or []) or '없음'}"
        f"\n  분류 축: {axes or '없음'}\n  항목: {', '.join(items[:15])}{more}"
    )


KOSIS_URL = "https://kosis.kr/statHtml/statHtml.do?orgId={org_id}&tblId={tbl_id}"


@lru_cache(maxsize=4096)
def meta(tbl_id: str) -> dict | None:
    """출처 표시용: 표 이름 · 기관 · 조사 · KOSIS 주소"""
    got = rows(
        "select table_name, organization, survey_name, org_id from catalog.table_meta"
        " where tbl_id = ?",
        (tbl_id,),
    )
    if not got:
        return None
    t = got[0]
    return {
        "tbl_id": tbl_id,
        "name": t["table_name"],
        "org": t["organization"],
        "survey": t["survey_name"],
        "url": KOSIS_URL.format(org_id=t["org_id"], tbl_id=tbl_id),
    }


def _json(value):
    return value if isinstance(value, list) else json.loads(value or "[]")
