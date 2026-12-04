"""보고서 전체를 묶는 내용: 제목 · 개요 · 전체 요약 · 비교 그래프

결과마다의 문장은 report_writer가 쓴다. 여기서는 담긴 결과를 함께 놓고 볼 때 알 수 있는 것
(무엇을 다뤘는지, 무엇이 늘고 줄었는지, 어디가 크고 작은지)을 계산된 값만으로 쓴다.
"""

import re
from typing import Any

from app.services.language.josa import josa, ro
from app.services.presentation import charts, figure
from app.services.reporting import report_compare

DEFAULT_TITLE = "통계 분석 보고서"  # 사용자가 제목을 정하지 않은 보고서
YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
SHOWN = 3  # 이름을 다 적는 개수 (넘으면 '외 N개')
# 많고 적음으로 말하는 단위 (그 밖은 높고 낮음)
COUNT_UNITS = ("명", "가구", "건", "개", "곳", "세대", "호", "쌍", "천명", "만명")


def _cond(it: dict) -> dict:
    return it["figure"].get("conditions") or {}


def _unique(values: list[str | None]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


def _listed(names: list[str], counter: str = "개") -> str:
    if len(names) <= SHOWN:
        return ", ".join(names)
    return f"{', '.join(names[:SHOWN])} 외 {len(names) - SHOWN}{counter}"


def _and(names: list[str]) -> str:
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-2] + [josa(names[-2], '과와')])} {names[-1]}"


def _indicator(it: dict) -> str:
    """성별 · 연령까지 넣은 지표 이름 ('여성 1인 가구')"""
    c = _cond(it)
    return figure.name_of(
        None, None, c.get("sex"), c.get("ages"), it["figure"].get("indicator") or ""
    )


def _regions(items: list[dict]) -> list[str]:
    out = []
    for it in items:
        f = it["figure"]
        region = _cond(it).get("region") or ""
        if f.get("kind") == "ranking" and not f.get("axis"):
            out.append(f"전국 {region}" if " " not in region and region else region)
        elif f.get("kind") in ("compare", "sum") and ", " in region:
            names = region.split(", ")
            out += names if len(names) <= SHOWN else [f"{len(names)}개 지역"]
        else:
            out.append(region)
    out = _unique(out)
    if "전국" in out:
        out = [r for r in out if not r.startswith("전국 ")]  # '전국'과 '전국 시도'는 같은 범위다
    return out


def _years(items: list[dict]) -> str:
    said = []
    for it in items:
        said += YEAR.findall(_cond(it).get("period") or "")
    if not said:
        return ""
    lo, hi = min(said), max(said)
    return f"{lo}년" if lo == hi else f"{lo}~{hi}년"


def title_of(items: list[dict]) -> str:
    """담긴 결과에서 정한 제목 ('서울특별시 총인구와 합계출산율 통계 보고서')"""
    names = _unique([_indicator(it) for it in items])
    if not names:
        return DEFAULT_TITLE
    regions = _regions(items)
    if len(names) <= 2:
        what = _and(names)
    else:
        what = " · ".join(names) if len(names) <= SHOWN else f"{names[0]} 등 {len(names)}개 지표"
    # 지역도 지표도 여럿이면 지표만 말한다 (지역은 개요에 있다)
    where = " · ".join(regions) if len(regions) <= (SHOWN if len(names) <= 2 else 1) else ""
    return f"{where} {what} 통계 보고서".strip()


def scope_of(items: list[dict]) -> list[dict[str, str]]:
    """개요: 이 보고서가 다룬 지역 · 기간 · 지표 · 자료"""
    sources = _unique([s.get("name") for it in items for s in it["snapshot"].get("sources") or []])
    rows = [
        ("대상 지역", _listed(_regions(items), "곳")),
        ("기간", _years(items)),
        ("지표", _listed(_unique([_indicator(it) for it in items]))),
        ("자료", _listed(sources)),
    ]
    return [{"name": name, "value": value} for name, value in rows if value]


def _points(items: list[dict]) -> list[dict]:
    """결과마다 한 시점의 값: 값 하나면 그 값, 추이면 마지막 해의 값"""
    out = []
    for it in items:
        f, c = it["figure"], _cond(it)
        if f.get("value") is None or f.get("kind") not in ("value", "ratio", "sum", "series"):
            continue
        rows = f.get("rows") or []
        when = rows[-1]["label"] if f["kind"] == "series" and rows else c.get("period")
        out.append({"it": it, "when": when, "region": c.get("region"), "value": f["value"]})
    return out


def _text(it: dict, value: float) -> str:
    return report_compare.value_text({"figure": {"value": value, "unit": it["figure"]["unit"]}})


def _more(unit: str | None, big: bool) -> str:
    """'많' · '적' · '높' · '낮': 뒤에 '고' · '습니다'를 붙인다"""
    if (unit or "") in COUNT_UNITS:
        return "많" if big else "적"
    return "높" if big else "낮"


# ---- 변화 ---------------------------------------------------------------------------------


def _changes(items: list[dict], cmp: dict) -> list[dict]:
    """추이 · 두 시점의 변화. 같은 지표 · 지역의 시점이 여럿이면 처음과 끝만 본다"""
    by_id = {it["id"]: it for it in items}
    found: dict[tuple, dict] = {}
    for d in cmp["derived"]:
        if d["kind"] == "series_change":
            it = by_id[d["of"][0]]
            rows = [r for r in it["figure"]["rows"] if r.get("value") is not None]
            start, end = rows[0], rows[-1]
            a, b = (start["label"], start["value"]), (end["label"], end["value"])
        elif d["kind"] == "change":
            one, it = (by_id[i] for i in d["of"])
            a = (_cond(one).get("period"), one["figure"]["value"])
            b = (_cond(it).get("period"), it["figure"]["value"])
        else:
            continue
        key = (_indicator(it), _cond(it).get("region"), d["unit"])
        span = int(YEAR.findall(b[0])[-1]) - int(YEAR.findall(a[0])[0])
        if key in found and found[key]["span"] >= span:
            continue
        amount = f"{abs(d['rate']):.1f}%" if d.get("rate") else _change_text(d)
        found[key] = {
            "d": d, "it": it, "from": a, "to": b, "span": span, "amount": amount,
            "projection": bool(it["figure"].get("is_projection")),
        }  # fmt: skip
    return list(found.values())


def _change_text(d: dict) -> str:
    return report_compare.value_text({**d, "value": abs(d["value"]), "rate": None})


def _change_lines(changes: list[dict], one_place: bool) -> list[dict]:
    if not changes:
        return []
    if len(changes) == 1:
        c = changes[0]
        (y0, v0), (y1, v1) = c["from"], c["to"]
        head = josa(_named(c["it"], one_place), "은는")
        tail = {"증가": "늘었습니다", "감소": "줄었습니다"}
        if c["projection"]:
            tail = {"증가": "늘어날 것으로 추계됩니다", "감소": "줄어들 것으로 추계됩니다"}
        if c["d"]["direction"] == "같음":
            text = f"{head} {josa(y0, '과와')} {y1}의 값이 {ro(_text(c['it'], v1))} 같습니다."
        else:
            text = (
                f"{head} {y0} {_text(c['it'], v0)}에서 {y1} {ro(_text(c['it'], v1))} "
                f"{c['amount']} {tail[c['d']['direction']]}."
            )
        return [_line(text, [c])]
    spans = {(c["from"][0], c["to"][0]) for c in changes}
    when = ""
    if len(spans) == 1:
        y0, y1 = next(iter(spans))
        when = f"{y0}에서 {y1} 사이에 "
    up = [c for c in changes if c["d"]["direction"] == "증가"]
    down = [c for c in changes if c["d"]["direction"] == "감소"]
    same = [c for c in changes if c["d"]["direction"] == "같음"]

    def names(group: list[dict], sign: str) -> str:
        return ", ".join(
            f"{_named(c['it'], one_place)}({'추계 ' if c['projection'] else ''}{sign}{c['amount']})"
            for c in group
        )

    if not same and (not up or not down):
        group, sign, verb = (up, "+", "늘었습니다") if up else (down, "-", "줄었습니다")
        text = f"{when}{josa(names(group, sign), '은는')} 모두 {verb}."
    else:
        said = []
        if up:
            said.append(f"늘어난 것은 {names(up, '+')}")
        if down:
            said.append(f"줄어든 것은 {names(down, '-')}")
        if same:
            said.append(f"그대로인 것은 {', '.join(_named(c['it'], one_place) for c in same)}")
        text = f"{when}{'이고, '.join(said)}입니다."
    out = [_line(text, changes)]
    steady = [c for c in changes if c["d"].get("steady") and c["span"] >= 2]
    if len(steady) >= 2:
        both = _and([_named(c["it"], one_place) for c in steady])
        out.append(_line(f"{josa(both, '은는')} 해마다 같은 방향으로 움직였습니다.", steady))
    rated = [c for c in changes if c["d"].get("rate") is not None and not c["projection"]]
    if len(rated) >= 2:
        top = max(rated, key=lambda c: abs(c["d"]["rate"]))
        if sum(abs(c["d"]["rate"]) == abs(top["d"]["rate"]) for c in rated) == 1:
            word = "증가율" if top["d"]["direction"] == "증가" else "감소율"
            (y0, v0), (y1, v1) = top["from"], top["to"]
            out.append(
                _line(
                    f"변화율이 가장 큰 것은 {ro(_named(top['it'], one_place))}, "
                    f"{y0} {_text(top['it'], v0)}에서 {y1} {ro(_text(top['it'], v1))} 바뀌어 "
                    f"{word}이 {top['amount']}입니다.",
                    [top],
                )
            )
    return out


def _named(it: dict, one_place: bool) -> str:
    region = None if one_place else _cond(it).get("region")
    return " ".join(x for x in (region, _indicator(it)) if x)


def _line(text: str, found: list[dict]) -> dict:
    refs = []
    for c in found:
        refs += [*c["d"]["of"], c["d"]["id"]]
    return {"text": text, "refs": list(dict.fromkeys(refs))}


# ---- 지역끼리 -------------------------------------------------------------------------------


def _places(points: list[dict]) -> tuple[list[dict], set[str]]:
    """같은 지표 · 같은 시점의 값을 지역끼리 견준 문장과, 그 문장이 값을 말한 결과"""
    groups: dict[tuple, dict[str, dict]] = {}
    for p in points:
        if p["region"]:
            key = (_indicator(p["it"]), p["it"]["figure"].get("unit"), p["when"])
            groups.setdefault(key, {}).setdefault(p["region"], p)
    pairs: dict[tuple, list] = {}
    lines, said = [], set()
    for (name, unit, when), by_region in groups.items():
        if len(by_region) < 2:
            continue
        ranked = sorted(by_region.values(), key=lambda p: -p["value"])
        said |= {p["it"]["id"] for p in ranked}
        if len(ranked) == 2:
            key = (*sorted(by_region, key=list(by_region).index), when)
            pairs.setdefault(key, []).append((name, unit, by_region))
            continue
        top, low = ranked[0], ranked[-1]
        hi, lo = _more(unit, True), _more(unit, False)
        top_side = josa(f"{top['region']}({_text(top['it'], top['value'])})", "이가")
        low_side = josa(f"{low['region']}({_text(low['it'], low['value'])})", "이가")
        lines.append(
            {
                "text": f"{when} {josa(name, '은는')} {top_side} 가장 {hi}고 "
                f"{low_side} 가장 {lo}습니다.",
                "refs": [p["it"]["id"] for p in ranked],
            }
        )
    for (a, b, when), rows in pairs.items():
        clauses, refs = [], []
        for name, unit, by_region in rows:
            pa, pb = by_region[a], by_region[b]
            refs += [pa["it"]["id"], pb["it"]["id"]]
            both = f"{name}({_text(pa['it'], pa['value'])} 대 {_text(pb['it'], pb['value'])})"
            if pa["value"] == pb["value"]:
                clauses.append((josa(both, "이가"), "같"))
            else:
                clauses.append((josa(both, "이가"), _more(unit, pa["value"] > pb["value"])))
        body = ", ".join(f"{what} {how}고" for what, how in clauses[:-1])
        what, how = clauses[-1]
        body = f"{body}, {what} {how}습니다" if body else f"{what} {how}습니다"
        lines.append({"text": f"{when} {josa(a, '은는')} {b}보다 {body}.", "refs": refs})
    return lines, said


# ---- 결과 하나가 여러 값을 담은 것 -------------------------------------------------------------


def inside(it: dict) -> str | None:
    """지역 비교 · 순위 · 구성비처럼 값이 여럿인 결과에서 가장 큰 것과 작은 것"""
    f = it["figure"]
    rows = [r for r in f.get("rows") or [] if r.get("value") is not None]
    if f.get("kind") not in ("compare", "ranking", "parts") or len(rows) < 2:
        return None
    c, unit = _cond(it), f.get("unit")
    name = _indicator(it)
    top, low = max(rows, key=lambda r: r["value"]), min(rows, key=lambda r: r["value"])
    over = None if f["kind"] == "ranking" and not f.get("axis") else c.get("region")
    if over and all(r["label"] in over for r in rows):
        over = None  # 견준 지역 이름을 이어 붙인 것
    lead = " ".join(x for x in (c.get("period"), over) if x)
    name = f"{lead} {name}".strip()

    def side(r: dict) -> str:
        return f"{r['label']}({_text(it, r['value'])})"

    if f["kind"] == "parts":
        return f"{name}에서 가장 큰 비중은 {side(top)}입니다."
    if f["kind"] == "ranking":
        first = rows[0]
        what = f.get("axis") or "곳"
        # 순위에는 앞의 몇 곳만 있을 수 있어 1위만 말한다
        how = _more(unit, first["value"] >= rows[-1]["value"])
        how = {"많": "많은", "적": "적은", "높": "높은", "낮": "낮은"}[how]
        return f"{josa(name, '이가')} 가장 {how} {josa(what, '은는')} {side(first)}입니다."
    if top["value"] == low["value"]:
        return f"{josa(name, '은는')} {len(rows)}곳의 값이 같습니다."
    if len(rows) == 2:
        return (
            f"{josa(name, '은는')} {josa(side(top), '이가')} {side(low)}보다 "
            f"{_more(unit, True)}습니다."
        )
    return (
        f"{josa(name, '은는')} {josa(side(top), '이가')} 가장 {_more(unit, True)}고 "
        f"{josa(side(low), '이가')} 가장 {_more(unit, False)}습니다."
    )


def overview(items: list[dict], cmp: dict) -> list[dict]:
    """전체 요약 문단의 문장들: 다룬 범위 → 변화 → 지역 차이 → 결과 안의 특징 → 남은 값"""
    names = _unique([_indicator(it) for it in items])
    regions = _regions(items)
    when = _years(items)
    where = _and(regions) if len(regions) <= SHOWN else f"{len(regions)}개 지역"
    what = _and(names) if len(names) <= SHOWN else f"{_listed(names)} 지표"
    lead = f"{where}의 " if where else ""
    lines = [
        {
            "text": f"{lead}{josa(what, '을를')} {when + ' 자료로 ' if when else ''}정리했습니다.",
            "refs": [it["id"] for it in items],
        }
    ]
    one_place = len(_unique([_cond(it).get("region") for it in items])) <= 1
    changes = _changes(items, cmp)
    lines += _change_lines(changes, one_place)
    told = {i for c in changes for i in c["d"]["of"]} if len(changes) == 1 else set()
    place_lines, compared = _places(_points(items))
    lines += place_lines
    told |= compared
    for it in items:
        if text := inside(it):
            lines.append({"text": text, "refs": [it["id"]]})
            told.add(it["id"])
    # 변화 문장이 여럿을 묶어 말하면 값은 적지 않는다. 그 값은 결과별 내용에 있다
    told |= {i for c in changes for i in c["d"]["of"]}
    rest = [it for it in items if it["id"] not in told and it["figure"].get("value") is not None]
    for at in range(0, len(rest), SHOWN):
        group = rest[at : at + SHOWN]
        text = ", ".join(
            f"{josa(it['figure'].get('label') or _indicator(it), '은는')} "
            f"{report_compare.value_text(it)}"
            for it in group
        )
        lines.append({"text": f"{text}입니다.", "refs": [it["id"] for it in group]})
    return lines


# ---- 비교 그래프 ----------------------------------------------------------------------------


def comparison_charts(items: list[dict]) -> list[dict[str, Any]]:
    """따로 물은 결과를 한 그래프에 모은 것: 같은 지표를 지역 · 성별 · 시점만 바꿔 물었을 때.
    값 하나씩이면 막대, 추이끼리면 겹친 꺾은선"""
    groups: dict[tuple, list[dict]] = {}
    for it in items:
        f = it["figure"]
        kind = "series" if f.get("kind") == "series" else "point"
        if kind == "point" and (
            f.get("value") is None or f.get("kind") not in ("value", "ratio", "sum")
        ):
            continue
        key = (kind, f.get("indicator"), f.get("unit"), _cond(it).get("ages"))
        groups.setdefault(key, []).append(it)
    out = []
    for (kind, name, unit, ages), group in groups.items():
        varies = [
            k
            for k in ("region", "sex", *(("period",) if kind == "point" else ()))
            if len({_cond(it).get(k) for it in group}) > 1
        ]
        if len(group) < 2 or len(varies) != 1:
            continue
        key = varies[0]
        labels = [
            report_compare.gap_side(it, key) if key != "period" else _cond(it).get("period") or ""
            for it in group
        ]
        if len(set(labels)) < len(group):
            continue
        same = _cond(group[0])
        title = figure.name_of(
            None if key == "period" or kind == "series" else same.get("period"),
            None if key == "region" else same.get("region"),
            None if key == "sex" else same.get("sex"),
            ages,
            name or "",
        )
        chart = _lines(group, labels, title) if kind == "series" else _bars(group, labels, title)
        if chart is None:
            continue
        chart |= {"unit": unit or "", "category": chart["category"] or _axis(key), "note": None}
        if any(it["figure"].get("is_projection") for it in group):
            chart["note"] = "장래추계 예상값이 들어 있습니다."
        out.append({**chart, "views": charts.views(chart)})
    return out


def _axis(key: str) -> str:
    return {"region": "지역", "sex": "성별", "period": "시점"}[key]


def _bars(group: list[dict], labels: list[str], title: str) -> dict:
    rows = [
        {"label": label, "value": it["figure"]["value"]}
        for label, it in zip(labels, group, strict=True)
    ]
    if all(YEAR.search(r["label"]) for r in rows):
        rows.sort(key=lambda r: r["label"])
    return {"type": "bar", "title": f"{title} 비교", "category": None, "rows": rows}


def _lines(group: list[dict], labels: list[str], title: str) -> dict | None:
    series = []
    for it in group:
        found = {}
        for r in it["figure"].get("rows") or []:
            year = YEAR.findall(r["label"])
            if len(year) != 1 or year[0] in found:
                return None  # 달 단위처럼 해로 맞출 수 없는 추이
            found[year[0]] = r.get("value")
        series.append(found)
    years = sorted({y for s in series for y in s})
    if len(years) < 2:
        return None
    return {
        "type": "line",
        "title": f"{title} 비교 {years[0]}~{years[-1]}년",
        "category": "연도",
        "rows": [{"label": y, "value": None, "values": [s.get(y) for s in series]} for y in years],
        "series": labels,
        "crowded": len(labels) > charts.MAX_LINES,
    }
