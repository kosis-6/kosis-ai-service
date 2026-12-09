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
import re
from datetime import date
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


def stale_last_year(spec: CellSpec, today: date) -> int | None:
    """최신을 묻는데 이 표 · 항목 자료가 오래전에 끝났으면 그 마지막 해.

    버리지 않는다(세진 12/05): 잠정 후보로 두고 다른 표를 먼저 본 뒤, 더 최근 자료가 없으면
    이 값을 쓰고 '가장 최근 자료가 N년'을 밝힌다 (가까운 시점 처리와 같은 방식)."""
    specs = spec.period if isinstance(spec.period, list) else [spec.period]
    if not any(isinstance(p, dict) and p.get("kind") == "latest" for p in specs):
        return None
    have = catalog.periods(spec.table, spec.item)
    years = [p for se in ("A", "F") for p in have.get(se, ())]
    years += [p // 100 for se in ("M", "Q") for p in have.get(se, ())]
    last = max(years, default=None)
    return last if last is not None and last < today.year - STALE_YEARS else None


def _rank(x: dict) -> tuple[int, int]:
    return (1 if x.get("tentative") else 0, 1 if x.get("changed") else 0)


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
    desc = await asyncio.to_thread(table_detail.detail, tbl_id)
    if not desc:
        return {}, [f"{tbl_id}: 표 정보 없음", *([fetched] if fetched else [])]
    extra = await asyncio.to_thread(focus_lines, tbl_id, values)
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
        res = await chat_json(
            prompts.load("cells"), base + feedback, SCHEMA, effort="low", max_tokens=10000
        )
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
                found[vid] = {
                    "table": tbl_id,
                    "spec": spec,
                    "changed": ans.get("changed") or old,
                    "why": ans.get("why", ""),
                    # 시점을 바꿔야 하거나 자료가 오래전에 끝났으면 임시 — 다른 표를 먼저 더 찾음
                    "tentative": gap or old,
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
            sub["search"] = {
                **sub["search"],
                "candidates": [c for c in cands if not skip(c["tbl_id"])],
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
