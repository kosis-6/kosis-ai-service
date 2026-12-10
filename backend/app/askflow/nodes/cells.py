"""칸 고르기 노드 (결정 F1~F3, 설계초안 2-1 '값마다 표 찾기').

계획의 값마다 실제 표 · 칸(DB 코드)을 고른다.
시점은 고르지 않는다 (계획의 시점 꼴을 compute 가 푼다).
  a 값의 힌트 표(계획의 values[].table, 후보 안일 때) 또는 고른 표
  b 남은 값 → 다음 후보 표 5개에 동시에
  c 그래도 남은 값 하나씩 → 그 값만으로 검색어를 다시 써서 검색 → 표 고르기 → 칸 고르기
  d 그래도 남으면 missing (지어내지 않음)
LLM이 고른 칸 이름은 코드로 바꾸고, 목록에 없거나 fetch.check 에 걸리면 이유를 보여 주고 한 번 다시
고르게 한다. 실험: multi_table_resolve.py (27문항, 답 나옴 9 · 일부 12 · 실패 6).
"""

import asyncio
import json
import logging
import re
from datetime import date
from functools import lru_cache
from typing import Any

from app.askflow import prompts, table_detail, tables
from app.askflow.exec import catalog, ondemand
from app.askflow.exec.fetch import CellSpec, check
from app.askflow.llm import chat_json
from app.askflow.plan import period as P
from app.askflow.state import AskState

# 값 하나의 모양을 스키마로 정한다 (12/05: axes 안에 each · roles · why 를 넣어 표를 버린 일).
# 생성 단계에서 지키게 할 뿐, 받은 것을 고치지 않는다
NAMES = {"type": "array", "items": {"type": "string"}}
VALUE_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "found": {"type": "boolean"},
        "why": {"type": "string"},
        "item": {"type": ["string", "array", "null"], "items": {"type": "string"}},
        "each": {"type": ["array", "null"], "items": {"type": "string"}},
        "roles": {"type": "object", "additionalProperties": {"type": "string"}},
        "changed": {"type": ["string", "null"]},
        "unit": {"type": ["string", "null"]},
        "axes": {"type": "object", "additionalProperties": NAMES},  # 긴 목록은 맨 끝
    },
    "required": ["id", "found", "why", "each"],  # each 는 매번 정하게 (빠지면 칸이 더해짐, 12/05)
}
SCHEMA = {
    "type": "object",
    "properties": {"values": {"type": "array", "items": VALUE_SCHEMA}},
    "required": ["values"],
}
REWRITE_SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}
RETRIES = 1  # 칸 이름 · 검사 오류로 다시 고르기
RESEARCH_CONCURRENCY = 3  # c 단계(값마다 다시 검색)를 동시에 돌리는 값 수 (LLM 서버 부담 한도)


def value_text(v: dict) -> str:
    bd = v.get("breakdown") or {}
    region = json.dumps(v.get("region"), ensure_ascii=False)
    # 시점은 보여 주지 않는다: 칸 고르기가 "그 연도가 없다"며 표를 버리던 문제(12/05). 시점 판단은
    # 코드가 한다 — 시점을 바꿔야 하면 임시로 두고 다른 표 먼저(period_gap),
    # 끝까지 없으면 가장 가까운 시점으로 바꾸고 밝힘(period.resolve)
    parts = [
        f"{v.get('id')}: {v.get('measure')}",
        f"종류 {v.get('unit_kind')}",
        f"지역 {region}",
        "시점은 코드가 표에 맞춤 (판단하지 말 것)",
    ]
    if bd:
        parts.append(f"나눔 {json.dumps(bd, ensure_ascii=False)}")
    if v.get("split"):
        parts.append("순위 · 상위를 매길 값 — 나누는 축의 칸은 each 로 칸마다 따로")
    return " · ".join(parts)


def calc_text(plan: dict) -> str:
    """칸 고르기에 보여 줄 계산: 값이 합의 일부 · 분모 등 어느 몫인지 알게 한다
    (질문 전체의 뜻을 값 하나에 덧씌워 맞는 표를 버리던 문제, 12/05)."""
    lines = [
        f"- {m.get('name')} = {m.get('formula')}"
        for m in plan.get("metrics") or []
        if isinstance(m, dict)
    ]
    lines += [
        f"- {s.get('id')} = {s.get('op')}({', '.join(s.get('in') or [])})"
        for s in plan.get("steps") or []
        if isinstance(s, dict)
    ]
    return "\n".join(lines)


LEVELS = {"시도": 1, "시군구": 2, "읍면동": 3}
# 한 단계 전체를 펼칠 때 같은 깊이에 나란히 있는 합계 칸 (12/08 세진: 시도/합계출산율 같은 표는
# '전국'이 시도와 같은 줄에 있어 '@시도'에 딸려 오고, LLM 이 roles 표시를 빠뜨리면 시도별 검정 ·
# 순위에 섞였다)
REGION_TOTALS = {"전국", "계", "합계", "전체", "총계"}


def expanded_totals(axis: catalog.Axis, keys: list[int]) -> list[int]:
    """펼치기로 고른 칸 가운데 합계 칸 — 빼지 않고 roles 에 total 로 표시해
    계산(is_detail)에서만 뺀다"""
    names = {c.key: c.name.replace(" ", "") for c in axis.codes}
    return [k for k in keys if names.get(k) in REGION_TOTALS]


def expand(axis: catalog.Axis, token: str) -> list[int]:
    """'@시군구' · '@시군구:경기도' → 그 단계 칸 전부. 어느 축이든 '@가장아래'(맨 아래 칸 전부) ·
    '@아래:귀화'(그 칸 바로 아래 칸들).

    칸을 하나씩 나열하다 출력 한도에서 잘리던 문제(12/05 실행 13건 중 12건) 때문.
    단계는 경로 깊이로 본다 (일반구는 시 아래 한 단계 더 깊어 빠짐)."""
    level, _, parent = token[1:].partition(":")
    level, parent = level.strip(), parent.strip()
    if level == "가장아래":  # 어느 축이든: 아래 칸이 없는 칸 전부 (국가처럼 소계 아래 개별 칸)
        paths = [c.path for c in axis.codes]
        return [
            c.key
            for c in axis.codes
            if not any(p.startswith(c.path + " > ") for p in paths)
            and (not parent or c.path.startswith(parent + " > "))
        ]
    if level == "아래":  # 어느 축이든: 그 칸 바로 아래 칸들
        depth = next((c.path.count(" > ") for c in axis.codes if c.name == parent), None)
        return (
            [
                c.key
                for c in axis.codes
                if depth is not None
                and c.path.startswith(parent + " > ")
                and c.path.count(" > ") == depth + 1
            ]
            if parent
            else []
        )
    depth = LEVELS.get(level)
    if depth is None:
        return []
    out = []
    for c in axis.codes:
        if c.path.count(" > ") + 1 != depth:
            continue
        if parent and not c.path.startswith(parent.strip() + " > "):
            continue
        out.append(c.key)
    return out


def _near(axis: catalog.Axis, name: str, limit: int = 5) -> list[str]:
    """쓴 이름을 품거나 쓴 이름에 품기는 칸 이름 (띄어쓰기 무시) — 계약 검사 이유에 붙일 후보"""
    key = name.replace(" ", "")
    if len(key) < 2:
        return []
    out = []
    for c in axis.codes:
        n = c.name.replace(" ", "")
        if (key in n or n in key) and c.name not in out:
            out.append(c.name)
    return out[:limit]


def to_spec(tbl_id: str, ans: dict, value: dict) -> tuple[CellSpec | None, list[str]]:
    """LLM 답(이름) → CellSpec(코드). 못 바꾸면 이유 목록"""
    axes = {a.dim: a for a in catalog.axes(tbl_id)}
    by_name = {a.name: a for a in axes.values() if a.dim}
    errors: list[str] = []

    def code(axis: catalog.Axis, name: str) -> int | None:
        name = str(name)
        hits = [c for c in axis.codes if name in (c.path, c.name)]
        if not hits and name.endswith(")") and "(" in name:  # 표 설명이 붙인 단위 "인구(명)"
            bare = name[: name.rindex("(")].strip()
            hits = [c for c in axis.codes if bare in (c.path, c.name)]
        if len(hits) == 1:
            return hits[0].key
        exact = [c for c in hits if c.path == name]
        if len(exact) == 1:
            return exact[0].key
        why = "없음" if not hits else "여럿 — 경로로 쓸 것"
        if not hits and (near := _near(axis, name)):
            # 고치지 않고 표의 실제 이름을 보여 준다 — 고르기는 LLM (12/06: 장래추계 표의
            # '중위 추계(기본 추계: …)'를 '중위 추계'로 써서 두 번 다 못 찾음)
            why += " — 이 축에서 이름이 비슷한 칸(그대로 옮겨 쓸 것): " + ", ".join(
                f"'{n}'" for n in near
            )
        errors.append(f"축 '{axis.name}'의 칸 '{name}': {why}")
        return None

    items = axes.get(0)
    item = None
    item_keys: list[int] = []
    raw_item = ans.get("item")
    if isinstance(raw_item, list) and len(raw_item) == 1:
        raw_item = raw_item[0]
    if isinstance(raw_item, list):
        # 항목 축의 칸 여럿 (종교별 · 이혼 사유별처럼 분류가 항목 축에 있는 표) — 항목마다 따로
        # 읽는다 (12/07 세진: '항목은 하나만'으로 거절해 순위가 '1위' 하나로 나오던 것)
        if not raw_item:
            errors.append("항목(item)을 고르지 않음")
        for x in raw_item if items else []:
            if isinstance(x, str) and x.startswith("@"):
                got = expand(items, x)
                if not got:
                    errors.append(f"항목 '{x}': 그 단계의 칸이 없음")
                item_keys += got
            elif (k := code(items, x)) is not None:
                item_keys.append(k)
        item_keys = list(dict.fromkeys(item_keys))
        item = item_keys[0] if item_keys else None
    elif items:
        item = (
            code(items, raw_item or "") if raw_item or len(items.codes) != 1 else items.codes[0].key
        )
    chosen: dict[int, list[int]] = {}
    totals: list[int] = []  # 펼치기로 딸려 온 합계 칸 (전국 등)
    for name, cells in (ans.get("axes") or {}).items():
        axis = by_name.get(name)
        if axis is None:
            errors.append(f"축 '{name}'은 이 표에 없음 (축: {', '.join(by_name)})")
            continue
        keys: list[int | None] = []
        for c in cells if isinstance(cells, list) else [cells]:
            if isinstance(c, str) and c.startswith("@"):
                got = expand(axis, c)
                if not got:
                    errors.append(f"축 '{axis.name}'의 '{c}': 그 단계의 칸이 없음")
                keys += got
                totals += expanded_totals(axis, got)
            else:
                keys.append(code(axis, c))
        chosen[axis.dim] = [k for k in keys if k is not None]
    each = None
    if isinstance(ans.get("each"), list):
        each = {by_name[n].dim for n in ans["each"] if n in by_name}
    roles = {k: "total" for k in totals}
    for name, role in (ans.get("roles") or {}).items():
        for axis in by_name.values():
            k = next((c.key for c in axis.codes if name in (c.name, c.path)), None)
            if k is not None:
                roles[k] = role
    if not errors and item is not None and ITEM_OK not in str(ans.get("changed") or ""):
        if clash := item_region_clash(items, item, by_name, chosen):
            errors.append(clash)
    if errors or item is None:
        return None, errors or ["항목을 고르지 않음"]
    spec = CellSpec(
        tbl_id,
        item,
        chosen,
        value.get("period") or {"kind": "latest"},
        kind=value.get("unit_kind") or "count",
        each=each,
        roles=roles,
        unit=ans.get("unit")
        if isinstance(ans.get("unit"), str) and ans.get("unit").strip()
        else None,
        items=tuple(item_keys) if len(item_keys) > 1 else (),
    )
    errs = check(spec)
    return (None, errs) if errs else (spec, [])


ITEM_OK = "항목 분류 확인"  # 지역 이름이 든 항목을 정말 그 분류로 고를 때 changed 에 적는 말


def _short(name: str) -> set[str]:
    """지역 칸 이름 → 항목 이름에 쓰일 수 있는 꼴 (서울특별시 → 서울, 전라남도 → 전남)"""
    out = {name}
    for suffix in ("특별자치도", "특별자치시", "특별시", "광역시", "도", "시", "군", "구"):
        if name.endswith(suffix) and len(name) > len(suffix) + 1:
            out.add(name[: -len(suffix)])
            break
    if len(name) == 4 and name.endswith("도"):  # 전라남도 → 전남, 경상북도 → 경북
        out.add(name[0] + name[2])
    return out


def item_region_clash(
    items: catalog.Axis | None,
    item: int,
    by_name: dict[str, catalog.Axis],
    chosen: dict[int, list[int]],
) -> str | None:
    """계약 검사 (12/07): 지역 축이 따로 있는 표에서, 고른 항목 이름이 지역 축에서 고른 지역과 같은
    지역 이름으로 시작하면(전라남도 + '전남-계') 그 항목은 지역이 아니라 표 이름의 다른 분류
    (출생지 · 전입지 등)다 — 이유를 붙여 LLM 이 다시 고르게 한다. 고르기는 LLM, 코드는 표 구조만.
    (전남 노인 비율 분모로 '전남에서 태어나 전남에 사는 사람'을 골라 36.7% 가 나온 일)"""
    if items is None:
        return None
    name = next((c.name for c in items.codes if c.key == item), "")
    head = re.split(r"\s*-\s*", name, maxsplit=1)[0].strip()
    if not head or head == name or head == "전국":
        return None
    for axis in by_name.values():
        if not axis.is_region:
            continue
        picked = [c for c in axis.codes if c.key in set(chosen.get(axis.dim) or [])]
        if any(head in _short(c.name) for c in picked):
            whole = next(
                (c.name for c in items.codes if re.split(r"\s*-\s*", c.name)[0] == "전국"), None
            )
            return (
                f"항목 '{name}'은 지역 축 '{axis.name}'의 지역이 아니라 표 이름이 말하는 다른 "
                "분류(태어난 곳 · 옮겨 오기 전 지역 등)의 칸입니다. 지역은 지역 축에서 이미 "
                "골랐으므로, 질문이 그 분류를 묻지 않으면 항목은 전체"
                + (f"('{whole}')" if whole else "(전국 · 계)")
                + "를 고르세요. 질문이 정말 그 분류를 묻는 값이면 changed 에 "
                f"'{ITEM_OK}'라고 적고 다시 고르세요."
            )
    return None


def period_gap(spec: CellSpec) -> str | None:
    """이 표 · 항목에 값의 시점이 그대로 있나.

    없어서 가까운 시점으로 바꿔야 하면 그 설명 (대안 답변 후보).
    여러 해 범위에서 일부 해가 빠진 것(총조사 5년 주기 등)은 바꿈으로 보지 않는다."""
    have = {se: list(ps) for se, ps in catalog.periods(spec.table, spec.item).items()}
    specs = spec.period if isinstance(spec.period, list) else [spec.period]
    notes = []
    for p in specs:
        if not isinstance(p, dict):
            continue
        try:
            got = P.resolve(p, have, date.today())
        except ValueError:
            continue
        if got.changed:
            notes.append(got.changed)
        elif not got.periods:
            notes.append(f"{p.get('kind')}: 이 표에 시점 없음")
    return "; ".join(notes) or None


MULTI_PERIODS = frozenset({"range", "since", "years_from", "all", "last_n_months", "month_range"})


def wants_many(period: object) -> bool:
    """여러 시점을 원하는 시점 꼴인가 (최근 N년(N≥2) · 범위 · ~부터 · 전체 · 목록)"""
    if isinstance(period, list):
        return len(period) > 1 or any(wants_many(p) for p in period)
    if not isinstance(period, dict):
        return False
    kind = period.get("kind")
    if kind == "last_n_years":
        return int(period.get("n") or 0) > 1
    return kind in MULTI_PERIODS


def narrow_period(spec: CellSpec) -> str | None:
    """12/09: 여러 해를 원했는데 이 표 · 항목에서는 시점이 하나만 풀리면 그 설명.
    ('최근 5년 고령인구 비율'의 65세 이상을 2025년 하나뿐인 고령자 표에서 읽어, 비율 계산이 그 한 해
    값을 5년치 총인구에 나눠 쓴 일) — 임시로 두고 다른 표를 먼저 더 찾는다"""
    if not wants_many(spec.period):
        return None
    have = {se: list(ps) for se, ps in catalog.periods(spec.table, spec.item).items()}
    got: set = set()
    for p in spec.period if isinstance(spec.period, list) else [spec.period]:
        if not isinstance(p, dict):
            continue
        try:
            got.update(P.resolve(p, have, date.today()).periods)
        except ValueError:
            continue
    if len(got) == 1:
        return f"여러 해를 원했는데 이 표에는 {next(iter(got))} 한 시점뿐"
    return None


PICK_OPS = ("top_n", "bottom_n", "top_pct", "argmax", "argmin", "rank")


RATIO_OPS = frozenset({"ratio", "divide"})


def ratio_pairs(plan: dict) -> list[tuple[str, str]]:
    """비율 · 나누기에 바로 들어가는 (분자 값 id, 분모 값 id)"""
    ids = {v.get("id") for v in plan.get("values") or [] if isinstance(v, dict)}
    out = []
    for s in plan.get("steps") or []:
        if not isinstance(s, dict):
            continue
        ins = s.get("in") or []
        if s.get("op") in RATIO_OPS and len(ins) == 2 and all(i in ids for i in ins):
            out.append((ins[0], ins[1]))
    return out


def partners(pairs: list[tuple[str, str]], vid: str) -> list[str]:
    return [b if a == vid else a for a, b in pairs if vid in (a, b) and a != b]


def compare_groups(plan: dict) -> list[list[str]]:
    """같은 지표(measure · unit_kind · 추계 여부가 같음)를 지역 · 시점 · 나눔만 달리 읽는 값 묶음.
    비율의 분자 · 분모 짝은 함께 묶는다 (서울 65세 이상 · 서울 총인구 · 대구 65세 이상 · 대구 총인구
    →
    한 묶음). 12/09: '서울 · 대구 고령인구 비율 비교'가 지역마다 다른 표에서 읽은 일"""
    by_key: dict[tuple, list[str]] = {}
    for v in plan.get("values") or []:
        if isinstance(v, dict) and v.get("id") and v.get("measure"):
            m = re.sub(r"\s+", "", str(v["measure"]))
            by_key.setdefault((m, v.get("unit_kind"), bool(v.get("projection"))), []).append(
                v["id"]
            )
    groups = [set(ids) for ids in by_key.values() if len(ids) > 1]
    pairs = ratio_pairs(plan)
    for g in groups:
        for vid in list(g):
            g.update(partners(pairs, vid))
    merged: list[set[str]] = []
    for g in groups:
        for m in merged:
            if m & g:
                m |= g
                break
        else:
            merged.append(set(g))
    order = [v.get("id") for v in plan.get("values") or [] if isinstance(v, dict)]
    return [sorted(m, key=order.index) for m in merged if len(m) > 1]


def same_table_group(
    ids: list[str],
    found: dict[str, dict],
    seen: dict[str, dict[str, dict]],
    prefer: tuple[str, ...] = (),
) -> list[dict]:
    """묶음의 값을 모두 (시점 그대로) 읽은 표가 있으면 그 표로 맞춘다 (순위 → prefer 순).
    없으면 그대로 두고 '주의'를 남긴다 (같은 표에 없을 수도 있다 — 세진 12/09)"""
    pref = {t: i for i, t in reversed(list(enumerate(prefer))) if t}
    full = [
        (max(_rank(g[i]) for i in ids), pref.get(t, len(prefer)), t)
        for t, g in seen.items()
        if all(i in g and not g[i].get("tentative") for i in ids)
    ]
    best = min(full, key=lambda x: x[:2], default=None)
    before = {i: (found.get(i) or {}).get("table") for i in ids}
    if best is None:
        where = ", ".join(f"{i}({t})" for i, t in before.items() if t)
        note = (
            f"주의: 같은 지표를 지역 · 시점마다 다른 표에서 읽음 — {where}. "
            "한 표에 모두 있지 않아 그대로 썼고, 표마다 조사 · 기준이 다를 수 있음"
        )
        return [{"round": "group", "table": None, "found": [], "notes": [note]}]
    t = best[2]
    moved = [i for i in ids if before.get(i) != t]
    for i in ids:
        found[i] = {**seen[t][i], "round": "group"}
    note = f"같은 지표 값을 {t} 하나로 맞춤"
    return [{"round": "group", "table": t, "found": sorted(moved), "notes": [note]}]


def split_pairs(
    pairs: list[tuple[str, str]], found: dict[str, dict], seen: dict[str, dict[str, dict]]
) -> dict[str, list[tuple[str, str]]]:
    """분자 · 분모를 다른 표에서 읽었고, 둘 다 (시점 그대로) 읽은 표도 없는 짝 → 다시 물을 표.

    두 표 각각에 짝의 두 값을 다 묻는다 (12/09: 제주 노인 비율이 65세 이상은 인구총조사 표,
    총인구는 주민등록 표에서 와 기준이 섞였음 — 한 표에서 둘 다 읽을 수 있는지 물어본 적이 없었다).
    이미 그 표에 둘 다 물어본 짝은 다시 묻지 않는다. {표: [짝, ...]}
    """
    out: dict[str, list[tuple[str, str]]] = {}
    for n, d in pairs:
        cn, cd = found.get(n), found.get(d)
        if not (cn and cd) or cn.get("table") == cd.get("table"):
            continue
        if any(
            n in g and d in g and not (g[n].get("tentative") or g[d].get("tentative"))
            for g in seen.values()
        ):
            continue
        for t in (cd.get("table"), cn.get("table")):
            if t and not (n in seen.get(t, {}) and d in seen.get(t, {})):
                out.setdefault(t, []).append((n, d))
    return out


def named_survey(question: str, seen: dict[str, dict[str, dict]]) -> list[str]:
    """질문(엔진에 넘긴 문장)이 이름으로 말한 조사의 표 — 짝을 맞출 표를 고를 때 먼저 본다.

    셈 기준이 '주민등록인구 기준' · '인구총조사 기준'처럼 문장에 들어온다 (agent/basis.py).
    조사 이름 끝의 '현황'은 떼고 본다 (주민등록인구현황 → 주민등록인구).
    """
    out = []
    for t in seen:
        name = ((tables.meta(t) or {}).get("survey") or "").strip()
        core = name.removesuffix("현황").strip()
        if len(core) >= 3 and core in question:
            out.append(t)
    return out


def same_table_pairs(
    pairs: list[tuple[str, str]],
    found: dict[str, dict],
    seen: dict[str, dict[str, dict]],
    prefer: tuple[str, ...] = (),
) -> list[dict]:
    """같은 비율의 분자 · 분모를 다른 표에서 읽게 됐으면 둘 다 읽은 표로 맞춘다.

    조사 · 기준 · 시점이 같아야 비율이 맞다 (인구총조사 65세 이상 ÷ 출생지별 표 총인구 같은 짝을
    막는다). 시점을 바꿔야 하는 표(임시)로는 옮기지 않는다. 최신 값을 옛 시점으로 끌어내리기
    때문이다. 고친 것은 log 에 남긴다.

    둘 다 읽은 표가 여럿이고 순위가 같으면 prefer 순서(고른 표 → 분모를 읽은 표)를 따른다.
    끝내 다른 표에 남은 짝은 '주의'를 남긴다 (조사 · 기준이 섞였을 수 있음).
    """
    out = []
    for n, d in pairs:
        cn, cd = found.get(n), found.get(d)
        if cn and cd and cn.get("table") == cd.get("table"):
            continue
        order = [*prefer, cd.get("table") if cd else None]

        pref = {t: i for i, t in reversed(list(enumerate(order))) if t}

        both = [
            (max(_rank(g[n]), _rank(g[d])), pref.get(t, len(order)), t)
            for t, g in seen.items()
            if n in g and d in g and not (g[n].get("tentative") or g[d].get("tentative"))
        ]
        best = min(both, key=lambda x: x[:2], default=None)
        if best is None:
            if cn and cd:
                out.append(
                    {
                        "round": "pair",
                        "table": None,
                        "found": [],
                        "notes": [
                            f"주의: {n}({cn.get('table')}) · {d}({cd.get('table')}) "
                            "비율의 분자 · 분모를 다른 표에서 읽음 — 조사 · 기준이 섞였을 수 있음"
                        ],
                    }
                )
            continue
        t = best[2]
        found[n] = {**seen[t][n], "round": "pair"}
        found[d] = {**seen[t][d], "round": "pair"}
        out.append({"round": "pair", "table": t, "found": sorted({n, d}), "notes": []})
    return out


def split_needed(plan: dict) -> set[str]:
    """순위 · 상위를 매기는 연산에 바로 들어가는 값 id (칸마다 따로 있어야 함)"""
    return {
        i
        for s in plan.get("steps") or []
        if isinstance(s, dict) and s.get("op") in PICK_OPS
        for i in s.get("in") or []
    }


def summed_axes(spec: CellSpec) -> list[str]:
    """지역이 아닌 축에서 칸 여러 개를 하나로 더하게 된 축 이름 (계약 검사용)"""
    ax = {a.dim: a for a in catalog.axes(spec.table)}
    each = spec.each if spec.each is not None else {d for d, a in ax.items() if a.is_region}
    return [
        ax[d].name
        for d, codes in spec.axes.items()
        if d in ax and not ax[d].is_region and d not in each and len(codes) > 1
    ]


STALE_YEARS = 3  # 최신을 묻는데 표의 마지막 해가 올해 − 3 보다 이전이면 '잠정' (12/05 세진)
STALE_YEARS_RANGE = 1  # 12/09: 최근 N년 · ~부터 · 전체는 올해 − 1 보다 전에 끝나면 '잠정'
UP_TO_NOW = frozenset({"last_n_years", "since", "all", "last_n_months"})


def stale_last_year(spec: CellSpec, today: date) -> int | None:
    """최신을 묻는데 이 표 · 항목 자료가 오래전에 끝났으면 그 마지막 해.

    버리지 않는다(세진 12/05): 잠정 후보로 두고 다른 표를 먼저 본 뒤, 더 최근 자료가 없으면
    이 값을 쓰고 '가장 최근 자료가 N년'을 밝힌다 (가까운 시점 처리와 같은 방식)."""
    specs = spec.period if isinstance(spec.period, list) else [spec.period]
    kinds = {p.get("kind") for p in specs if isinstance(p, dict)}
    # 12/09: '최근 N년 · ~부터 · 전체'처럼 지금까지를 묻는 여러 해 시점도 본다 (고령인구 비율 '최근
    # 5년'이
    # 2023년에 끝난 연앙인구 표에서 2019~2023 으로 풀려 확정 값이 되던 것). 이때는 올해 − 1 보다 전에
    # 끝나면
    # 임시
    if "latest" in kinds:
        limit = today.year - STALE_YEARS
    elif kinds & UP_TO_NOW:
        limit = today.year - STALE_YEARS_RANGE
    else:
        return None
    have = catalog.periods(spec.table, spec.item)
    years = [p for se in ("A", "F") for p in have.get(se, ())]
    years += [p // 100 for se in ("M", "Q") for p in have.get(se, ())]
    last = max(years, default=None)
    return last if last is not None and last < limit else None


def _rank(x: dict) -> tuple[int, int]:
    return (1 if x.get("tentative") else 0, 1 if x.get("changed") else 0)


SMALL_AREAS = re.compile(r"읍면동|읍 · 면 · 동|[가-힣0-9]+(동|읍|면|리)$")


def region_names(values: list[dict]) -> tuple[str, ...]:
    """값이 말한 지역 이름 (공식 이름 · within) — 표 설명에서 이 지역 아래만 펼친다"""
    names: set[str] = set()
    for v in values:
        r = v.get("region")
        if isinstance(r, dict):
            names.update(n for n in r.get("names") or [] if isinstance(n, str))
            if isinstance(r.get("within"), str):
                names.add(r["within"])
    out: set[str] = set()
    for n in names:  # '서울특별시 종로구' 처럼 이어 적은 이름은 마지막 이름도
        out.add(n)
        out.add(n.split()[-1])
    return tuple(sorted(out))


RESIDENT_SURVEY = "주민등록인구현황"
RESIDENT_RECENT_YEARS = 2  # 올해 − 2 년까지 자료가 있는 표만 후보로
RESIDENT_MAX = 2  # 후보로 넣는 표 수 (값마다 칸 고르기를 한 번씩 더 부르므로)


@lru_cache(maxsize=1)
def resident_tables() -> tuple[str, ...]:
    """기준 조사(주민등록인구현황)의 인구 수 표 — 1세별 → 5세별 → 성별 인구수 순 (세대수 표 빼고)"""
    from app.core.stats_db import rows

    got = rows(
        "select m.tbl_id, m.table_name from catalog.table_meta m join catalog.stat_table t"
        " using (tbl_id) where m.survey_name like ? order by m.tbl_id",
        (RESIDENT_SURVEY + "%",),
    )
    names = {
        r["tbl_id"]: r["table_name"] or "" for r in got if "세대" not in (r["table_name"] or "")
    }
    # 최근 해까지 있는 표만 (옛 5세별 표는 2010년에 끝남) — 끝난 해는 연간 · 월별 모두 본다
    recent = date.today().year - RESIDENT_RECENT_YEARS

    def last_year(t: str) -> int:
        have = catalog.periods(t, None)
        years = [p for se in ("A", "F") for p in have.get(se, ())]
        years += [p // 100 for se in ("M", "Q") for p in have.get(se, ())]
        return max(years, default=0)

    def order(t: str) -> tuple[int, str]:
        n = names[t]
        return (0 if "1세" in n else 1 if "5세" in n else 2, t)

    fresh = [t for t in sorted(names, key=order) if last_year(t) >= recent]
    return tuple(fresh[:RESIDENT_MAX])


def is_population(v: dict) -> bool:
    """사람 수를 세는 값인가 (인구 · 연령별 인구 · 총인구 — 가구 · 세대 · 건수가 아님)"""
    m = str(v.get("measure") or "")
    return (v.get("unit_kind") or "count") == "count" and "인구" in m and "가구" not in m


def wants_small_areas(values: list[dict]) -> bool:
    """값이 읍면동 단위를 원하나 (지역 단위 level 또는 이름이 동 · 읍 · 면)"""
    for v in values:
        r = v.get("region")
        if not isinstance(r, dict):
            continue
        if SMALL_AREAS.search(str(r.get("level") or "")):
            return True
        if any(SMALL_AREAS.search(n) for n in r.get("names") or [] if isinstance(n, str)):
            return True
    return False


def focus_lines(tbl_id: str, values: list[dict]) -> list[str]:
    """칸이 많아 표 설명에서 가장 아래 단계(읍면동 등)를 생략한 지역 축:
    값이 말한 지역 아래 칸만 펼친다 (점검 R8)."""
    names: set[str] = set()
    for v in values:
        r = v.get("region")
        if isinstance(r, dict):
            names.update(n for n in r.get("names") or [] if isinstance(n, str))
            if isinstance(r.get("within"), str):
                names.add(r["within"])
    out = []
    for a in catalog.axes(tbl_id):
        if a.is_region and len(a.codes) > table_detail.MAX_AXIS and names:
            hit = [c.path for c in a.codes if any(n in c.path for n in names)]
            if hit:
                out.append(f"[{a.name}: 값이 말한 지역의 칸] " + ", ".join(hit[:300]))
    return out


async def ask_table(
    question: str, tbl_id: str, values: list[dict], calc: str = ""
) -> tuple[dict[str, dict], list[str]]:
    """표 하나에 값 여러 개를 묻는다 → ({값 id: {spec, changed, why, table}}, 못 찾은 이유)"""
    fetched = await ondemand.ensure_loaded(tbl_id)
    # 12/09: 칸이 많은 지역 축은 시도 · 시군구 + 값이 말한 지역 아래만 (입력이 Qwen 길이를 다
    # 차지하던
    # 것).
    # 값이 읍면동 단위를 원하면 지금처럼 다 보인다
    focus = None if wants_small_areas(values) else region_names(values)
    desc = await asyncio.to_thread(table_detail.detail, tbl_id, focus)
    if not desc:
        return {}, [f"{tbl_id}: 표 정보 없음", *([fetched] if fetched else [])]
    extra = [] if focus is not None else await asyncio.to_thread(focus_lines, tbl_id, values)
    if extra:
        desc += "\n" + "\n".join(extra)
    base = (
        f"질문: {question}\n\n찾을 값:\n"
        + "\n".join(value_text(v) for v in values)
        + (f"\n\n[계산 계획] (값마다 이 계산에서 맡는 몫만 보고 판단)\n{calc}" if calc else "")
        + f"\n\n[표] {tbl_id}\n{desc}"
    )
    found: dict[str, dict] = {}
    todo = {v["id"]: v for v in values}
    feedback = ""
    notices: list[str] = []
    for _ in range(RETRIES + 1):
        try:
            res = await chat_json(
                prompts.load("cells"), base + feedback, SCHEMA, effort="low", max_tokens=10000
            )
        except Exception as e:  # 12/09: 어느 표의 칸 고르기가 실패했는지
            logging.getLogger(__name__).warning(
                "칸 고르기 실패 %s 값 %s (설명 %d자): %s", tbl_id, list(todo), len(base), e
            )
            raise
        notices += res.notices
        problems: list[str] = []
        notes: list[str] = []
        for ans in res.data.get("values") or []:
            vid = ans.get("id") if isinstance(ans, dict) else None
            if vid not in todo:
                continue
            if not ans.get("found"):
                notes.append(f"{vid}: 없음 — {ans.get('why', '')}")
                continue
            spec, errs = await asyncio.to_thread(to_spec, tbl_id, ans, todo[vid])
            if spec and todo[vid].get("split") and (merged := summed_axes(spec)):
                spec, errs = (
                    None,
                    [
                        f"이 값은 순위 · 상위를 매길 값인데 축 {merged}의 여러 칸을 하나로 더함"
                        " — 칸마다 따로 보려면 each 에 그 축을 넣을 것"
                    ],
                )
            if spec:
                gap = await asyncio.to_thread(period_gap, spec)
                last = await asyncio.to_thread(stale_last_year, spec, date.today())
                old = f"가장 최근 자료가 {last}년임 (이 표의 마지막 시점)" if last else None
                narrow = await asyncio.to_thread(narrow_period, spec)
                found[vid] = {
                    "table": tbl_id,
                    "spec": spec,
                    "changed": ans.get("changed") or old,
                    "why": ans.get("why", ""),
                    # 시점을 바꿔야 하거나 자료가 오래전에 끝났으면 임시 — 다른 표를 먼저 더 찾음
                    # 12/09: 여러 해를 원했는데 이 표에 한 해뿐이어도 임시 (고령자 표 2025년뿐)
                    "tentative": gap or old or narrow,
                }
                todo.pop(vid)
            else:
                problems.append(f"- {vid}: " + "; ".join(errs))
        if not problems or not todo:
            break
        feedback = "\n\n[앞 답의 문제 — 고쳐서 다시]\n" + "\n".join(problems)
    for vid in todo:  # 답에서 아예 빠진 값도 이유를 남긴다
        if not any(n.startswith(f"{vid}:") or n.startswith(f"- {vid}:") for n in notes + problems):
            notes.append(f"{vid}: 답에 없음")
    if notices:
        notes.append("주의: " + " / ".join(sorted(set(notices))))
    return found, ([fetched] if fetched else []) + notes + problems


async def cells(state: AskState) -> dict[str, Any]:
    from app.askflow.nodes import pick as pick_node  # 순환 import 피함
    from app.askflow.nodes import plan as plan_node
    from app.askflow.nodes import search as search_node

    question = state["route"]["question_full"]
    plan = state["plan"]
    pick = state["pick"]
    split = split_needed(plan)
    values = [
        {**v, "split": v["id"] in split}
        for v in plan.get("values") or []
        if isinstance(v, dict) and v.get("id")
    ]
    allowed = [pick["tbl_id"], *(pick.get("fallback") or [])]
    found: dict[str, dict] = {}
    log: list[dict] = []
    calc = calc_text(plan)

    # 실제 값 질문이면 칸 고르기도 장래추계 표를 건너뛴다 (12/07 세진: table 을 비운 값이 고른
    # 추계 표로 돌아가거나, 다음 후보의 다른 추계 표에서 총인구를 읽던 것). 건너뛴 표는 적어 두고
    # 끝까지 실제 값이 없으면 계산 노드가 그 표로 볼지 묻는다
    actual = not plan_node.wants_projection(question, date.today())
    skipped: list[str] = list(state.get("blocked_projection") or [])

    def skip(t: str | None) -> bool:
        if not (actual and t and plan_node.is_projection_table(t)):
            return False
        if t not in skipped:
            skipped.append(t)
        return True

    # a 힌트 표 또는 고른 표 (표가 다르면 동시에)
    groups: dict[str, list[dict]] = {}
    for v in values:
        t = v.get("table") if v.get("table") in allowed else pick["tbl_id"]
        if not skip(t):
            groups.setdefault(t, []).append(v)
    got = await asyncio.gather(*(ask_table(question, t, vs, calc) for t, vs in groups.items()))
    # 표마다 찾은 값 (같은 비율의 분자 · 분모를 한 표에서 읽을 수 있나 볼 때 씀)
    seen: dict[str, dict[str, dict]] = {}
    pairs = ratio_pairs(plan)
    by_id = {v["id"]: v for v in values}
    for t, (g, notes) in zip(groups, got, strict=True):
        found.update({k: {**x, "round": "a"} for k, x in g.items()})
        seen.setdefault(t, {}).update(g)
        log.append({"round": "a", "table": t, "found": sorted(g), "notes": notes})

    def unsettled(v: dict) -> bool:
        """아직 못 찾았거나, 찾았어도 시점을 바꿔야 하는 임시 값.
        (12/05 세진: 가까운 시점은 마지막 수단 — 다른 표를 먼저 본다)"""
        cur = found.get(v["id"])
        return cur is None or bool(cur.get("tentative"))

    def keep_better(k: str, x: dict, rnd: str) -> None:
        """후보 순서대로 먼저 찾은 것을 두되, 시점 그대로 > 시점 바꿈, 조건 그대로 > 조건 바꿈"""
        cur = found.get(k)
        if cur is None or _rank(x) < _rank(cur):
            found[k] = {**x, "round": rnd}

    # b 다음 후보 표 (동시에): 못 찾은 값 + 시점을 바꿔야 했던 값
    left = [v for v in values if unsettled(v)]
    nxt = [t for t in pick.get("fallback") or [] if t not in groups and not skip(t)]
    # 12/10: 인구 수 값이 아직 임시면 기준 조사(주민등록) 연령별 표를 후보에 직접 넣는다
    # (부산 청년 비율 '최근 5년'이 2023년 연앙인구 표에 머묾 — 2025년까지 있는 1세별 주민등록 표가
    # 검색 상위 · 다음 후보에 없어 한 번도 보지 못했다)
    if any(is_population(v) for v in left):
        nxt += [t for t in resident_tables() if t not in groups and t not in nxt and not skip(t)]
    if left and nxt:
        got = await asyncio.gather(*(ask_table(question, t, left, calc) for t in nxt))
        for t, (g, notes) in zip(nxt, got, strict=True):
            for k, x in g.items():
                keep_better(k, x, "b")
            seen.setdefault(t, {}).update(g)
            log.append({"round": "b", "table": t, "found": sorted(g), "notes": notes})

    # c 남은 값 · 아직 임시인 값마다 다시 검색 — 값끼리는 서로 기다릴 필요가 없어 동시에
    # (12/07 세진: 값마다 검색어 다시 쓰기 · 검색 · 표 고르기 · 칸 고르기를 차례로 해 못 찾은 값
    # 수만큼 시간이 더해지던 것). 결과는 값 순서대로 합쳐 동시에 돌려도 결과가 같게 한다
    gate = asyncio.Semaphore(RESEARCH_CONCURRENCY)

    async def research(v: dict) -> tuple[dict, str, str | None, dict, list[str]]:
        async with gate:
            rw = await chat_json(
                prompts.load("values_rewrite"), value_text(v), REWRITE_SCHEMA, effort="off"
            )
            query = (rw.data.get("query") or v.get("measure") or "").strip()
            sub: dict = {
                "route": {"question_full": query, "route": "numeric"},
                "notices": [],
                "trace": [],
            }
            sub.update(await search_node.search(sub))
            # 실제 값 질문이면 다시 검색의 후보에서 추계 표를 빼고 고른다 (12/07: 다시 검색 1위가
            # 또 추계 표라 건너뛰고 끝나던 것 — 아래 실제 값 표를 고를 기회가 없었음)
            cands = (sub.get("search") or {}).get("candidates") or []
            # 12/10: 이 값을 이미 임시(오래된 자료 · 시점 바꿈)로 읽은 표는 빼고 고른다 — 다시
            # 검색이
            # 같은 2023년 연앙인구 표로 되돌아오던 것. 다른 후보가 하나도 없을 때만 남긴다
            stale = {x["table"] for x in [found.get(v["id"])] if x and x.get("tentative")}
            fresh = [c for c in cands if not skip(c["tbl_id"]) and c["tbl_id"] not in stale]
            sub["search"] = {
                **sub["search"],
                "candidates": fresh or [c for c in cands if not skip(c["tbl_id"])],
            }
            sub["route"]["question_full"] = f"{value_text(v)} (원래 질문: {question})"
            sub.update(await pick_node.pick(sub))
            t = sub["pick"]["tbl_id"]
            # 비율의 분자 · 분모 짝이면 짝 값도 이 표에서 함께 찾아 본다 (가: 한 표에서 읽기)
            ask = [v, *[by_id[p] for p in partners(pairs, v["id"]) if p in by_id]]
            if skip(t):
                g, notes = {}, ["추계 표라 건너뜀 (실제 값 질문)"]
            else:
                g, notes = (
                    await ask_table(question, t, ask, calc) if t else ({}, ["표 고르기 none"])
                )
            return v, query, t, g, notes

    for v, query, t, g, notes in await asyncio.gather(
        *(research(v) for v in values if unsettled(v))
    ):
        if v["id"] in g:
            keep_better(v["id"], g[v["id"]], "c")
        if t:
            seen.setdefault(t, {}).update(g)
        log.append(
            {
                "round": "c",
                "value": v["id"],
                "query": query,
                "table": t,
                "found": sorted(g),
                "notes": notes,
            }
        )

    # 12/09: 같은 지표를 지역 · 시점만 달리 읽은 값(분자 · 분모 짝 포함)이 서로 다른 표면,
    # 쓰인 표마다 나머지 값도 물어 한 표에 모두 있으면 그 표로 맞춘다. 없으면 그대로 두고 주의.
    for ids in compare_groups(plan):
        used = list(
            dict.fromkeys(found[i]["table"] for i in ids if i in found and found[i].get("table"))
        )
        if len(used) < 2:
            continue
        asks = {
            t: [by_id[i] for i in ids if i in by_id and i not in seen.get(t, {})]
            for t in used
            if not skip(t)
        }
        asks = {t: vs for t, vs in asks.items() if vs}
        if asks:
            got = await asyncio.gather(
                *(ask_table(question, t, vs, calc) for t, vs in asks.items())
            )
            for t, (g, notes) in zip(asks, got, strict=True):
                seen.setdefault(t, {}).update(g)
                log.append({"round": "group_ask", "table": t, "found": sorted(g), "notes": notes})
        log += same_table_group(ids, found, seen, (pick["tbl_id"], *used))

    again = {t: ps for t, ps in split_pairs(pairs, found, seen).items() if t and not skip(t)}
    if again:
        asks = {t: sorted({i for p in ps for i in p}) for t, ps in again.items()}
        got = await asyncio.gather(
            *(ask_table(question, t, [by_id[i] for i in ids], calc) for t, ids in asks.items())
        )
        for t, (g, notes) in zip(asks, got, strict=True):
            seen.setdefault(t, {}).update(g)
            log.append({"round": "pair_ask", "table": t, "found": sorted(g), "notes": notes})
    if any(
        (found.get(n) or {}).get("table") != (found.get(d) or {}).get("table") for n, d in pairs
    ):
        named = await asyncio.to_thread(named_survey, question, seen)
        log += same_table_pairs(pairs, found, seen, (*named, pick["tbl_id"]))
    missing = [v["id"] for v in values if v["id"] not in found]
    out = {"found": found, "missing": missing, "log": log}
    warn = sorted({n[4:] for e in log for n in e.get("notes") or [] if n.startswith("주의: ")})
    return {
        "cells": out,
        **({"blocked_projection": skipped} if skipped else {}),
        "notices": [
            *state.get("notices", []),
            *[w for w in warn if w not in state.get("notices", [])],
        ],
        "trace": [*state.get("trace", []), {"node": "cells", "missing": missing, "log": log}],
    }
