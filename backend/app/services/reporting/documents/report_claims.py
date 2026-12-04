"""보고서 수치와 서술이 통계 결과에 근거하는지 확인한다."""

from __future__ import annotations

from psycopg import OperationalError

from app.core.stats_db import StatsNotLoadedError
from app.services.language.josa import josa
from app.services.presentation import figure as figure_mod
from app.services.reporting import report_compare, report_overview, report_writer
from app.services.statistics import indicators


def _allowed_numbers(title: str, purpose: str | None, items: list[dict], cmp: dict) -> set[str]:
    """문장에 직접 써도 되는 숫자: 결과의 이름 · 조건 · 비교 뜻에 있는 숫자. 제목 · 목적은 연도만
    (제목의 숫자로 LLM 문장의 같은 숫자가 통과하지 않게)"""
    words = [" ".join(report_writer.YEAR_ONLY.findall(f"{title} {purpose or ''}"))]
    for it in items:
        f = it["figure"]
        words += [f.get("label") or "", f.get("indicator") or ""]
        words += [str(v) for v in (f.get("conditions") or {}).values() if v]
    words += [d["meaning"] for d in cmp["derived"]]
    return {n for w in words for n in report_writer.NUMBER.findall(w)}


def _subject(figure: dict) -> str:
    conditions = figure.get("conditions") or {}
    parts = (
        conditions.get("region"),
        conditions.get("sex"),
        conditions.get("ages"),
        figure.get("indicator"),
    )
    return " ".join(s for s in parts if s) or "값"


def _num(value: float, unit: str) -> str:
    return report_compare.value_text({"figure": {"value": value, "unit": unit}})


def _series_statement(it: dict, d: dict) -> dict | None:
    """추이 결과 하나: 처음 → 끝 증감과 시점별 값.
    대표 값({rN.value})은 마지막 시점 값뿐이다. LLM이 '처음~끝 구간의 값'처럼 쓰지 않게
    코드가 쓴다"""
    f = it["figure"]
    unit = f.get("unit") or ""
    rows = [r for r in f.get("rows") or [] if r.get("value") is not None]
    if len(rows) < 2:
        return None
    mark = "추계값 " if f.get("is_projection") else ""
    first, last = rows[0], rows[-1]
    source = f"{first['label']}({mark}{_num(first['value'], unit)})"
    target = f"{last['label']}({mark}{{{it['id']}.value}})"
    change = (
        f"{target}까지 같은 값이었습니다."
        if d["direction"] == "같음"
        else f"{target}으로 {d['direction']}했습니다. 증감은 {{{d['id']}.value}}입니다."
    )
    middle = ""
    if 2 < len(rows) <= report_writer.MAX_LISTED_ROWS:
        middle = ", ".join(f"{r['label']}({mark}{_num(r['value'], unit)})" for r in rows[1:-1])
        middle += "을 거쳐 "
    text = f"{josa(_subject(f), '은는')} {source}에서 {middle}{change}"
    return {"text": text, "refs": sorted([it["id"], d["id"]])}


def _gap_statement(by_id: dict, d: dict) -> dict:
    """지역 · 성별 하나만 다른 두 결과의 차이: 어느 쪽이 큰지와 두 값을 코드가 쓴다
    ('2024년 총인구는 서울특별시가 부산광역시보다 6,097,447명 많습니다 (서울특별시 …, 부산 …)')"""
    a, b = (by_id[i] for i in d["of"])
    ca, cb = a["figure"].get("conditions") or {}, b["figure"].get("conditions") or {}
    key = "region" if ca.get("region") != cb.get("region") else "sex"

    def side(it: dict) -> str:
        return report_compare.gap_side(it, key)

    when, rows = ca.get("period"), a["figure"].get("rows") or []
    if a["figure"].get("kind") == "series" and rows:
        when = rows[-1]["label"]  # 추이끼리는 마지막 시점의 값을 견준 것이다
    common = figure_mod.name_of(
        when,
        None if key == "region" else ca.get("region"),
        None if key == "sex" else ca.get("sex"),
        ca.get("ages"),
        a["figure"].get("indicator") or "",
    )
    refs = sorted([*d["of"], d["id"]])
    if not d.get("larger"):
        text = (
            f"{josa(common, '은는')} {josa(side(a), '과와')} {josa(side(b), '이가')} 같습니다 "
            f"({side(a)} {{{a['id']}.value}}, {side(b)} {{{b['id']}.value}})."
        )
        return {"text": text, "refs": refs}
    big, small = (a, b) if d["larger"] == a["id"] else (b, a)
    big_name, small_name = side(big), side(small)
    more = (
        "많습니다" if (a["figure"].get("unit") or "") in report_writer.COUNT_UNITS else "높습니다"
    )
    text = (
        f"{josa(common, '은는')} {josa(big_name, '이가')} {small_name}보다 "
        f"{{{d['id']}.value}} {more} ({big_name} {{{big['id']}.value}}, "
        f"{small_name} {{{small['id']}.value}})."
    )
    return {"text": text, "refs": refs}


def _change_statements(items: list[dict], cmp: dict) -> dict[str, dict]:
    """두 시점과 해당 수치, 증감 방향을 한 단위로 렌더링한다. 추이 결과 하나의 변화도 같다"""
    figures = {it["id"]: it["figure"] for it in items}
    by_id = {it["id"]: it for it in items}
    statements = {}
    for d in cmp["derived"]:
        if d["kind"] == "series_change":
            if line := _series_statement(by_id[d["of"][0]], d):
                statements[d["id"]] = line
            continue
        if d["kind"] == "gap":
            statements[d["id"]] = _gap_statement(by_id, d)
            continue
        if d["kind"] != "change":
            continue
        start, end = d["of"]
        a, b = figures[start], figures[end]
        conditions = a["conditions"]
        subject = _subject(a)
        source_value = f"{'추계값 ' if a.get('is_projection') else ''}{{{start}.value}}"
        target_value = f"{'추계값 ' if b.get('is_projection') else ''}{{{end}.value}}"
        source = f"{conditions['period']}({source_value})"
        target = f"{b['conditions']['period']}({target_value})"
        change = (
            f"{target}까지 같은 값이었습니다."
            if d["direction"] == "같음"
            else f"{target}으로 {d['direction']}했습니다. 증감은 {{{d['id']}.value}}입니다."
        )
        statements[d["id"]] = {
            "text": f"{josa(subject, '은는')} {source}에서 {change}",
            "refs": sorted([start, end, d["id"]]),
        }
    return statements


def check(
    out: dict | None, items: list[dict], cmp: dict, allowed: set[str]
) -> tuple[dict[str, list[dict]], list[str], list[dict]]:
    """(쓸 문장, 다시 쓰게 할 문제, 버린 문장)"""
    if not isinstance(out, dict):
        return {section: [] for section in report_writer.SECTIONS}, ["JSON을 읽지 못했습니다."], []
    by_id = {it["id"]: it for it in items}
    valued = {i for i, it in by_id.items() if it["figure"].get("value") is not None}
    valued |= {d["id"] for d in cmp["derived"]}
    known = set(by_id) | {d["id"] for d in cmp["derived"]}
    projected = {i for i, it in by_id.items() if it["figure"].get("is_projection")}
    directions = {
        d["id"]: d["direction"]
        for d in cmp["derived"]
        if d["kind"] != "change" and d["direction"] in ("증가", "감소")
    }
    statements = _change_statements(items, cmp)
    change_pairs = {d["id"]: set(d["of"]) for d in cmp["derived"] if d["kind"] == "change"}
    # 추이 결과의 값({rN.value})은 마지막 시점 값뿐이다.
    # 그 결과를 근거로 단 문장은 코드 추이 문장으로 바꾼다
    series_of = {
        d["of"][0]: d["id"]
        for d in cmp["derived"]
        if d["kind"] == "series_change" and d["id"] in statements
    }
    used_statements: set[str] = set()
    # 값이 여럿인 결과(순위 · 비교 · 구성비)의 문장도 코드가 쓴다: 모델은 값을 받지 않아
    # '순위 결과입니다'처럼 내용 없는 문장만 쓴다
    insides = {
        i: text
        for i, it in by_id.items()
        if it["figure"].get("value") is None and (text := report_overview.inside(it))
    }
    blocked = [set(x["pair"]) for x in cmp["not_comparable"]]
    steady = {d["id"] for d in cmp["derived"] if d.get("steady")}
    problems: list[str] = []
    dropped: list[dict] = []
    kept: dict[str, list[dict]] = {}

    def bad(text: str, why: str) -> None:
        problems.append(why)
        dropped.append({"text": text, "why": why})

    for section in report_writer.SECTIONS:
        kept[section] = []
        for s in out.get(section) or []:
            if not isinstance(s, dict) or not isinstance(s.get("text"), str):
                continue
            text = " ".join(s["text"].split())
            direction_refs = report_writer.DIRECTION_PLACEHOLDER.findall(text)
            used = report_writer.PLACEHOLDER.findall(text)
            subjects = report_writer.SUBJECT_PLACEHOLDER.findall(text)
            refs = {r for r in s.get("refs") or [] if isinstance(r, str)} | set(
                used + direction_refs + subjects
            )
            statement_ids = set(report_writer.STATEMENT_PLACEHOLDER.findall(text)) | (
                refs & statements.keys()
            )
            statement_ids.update(key for key, pair in change_pairs.items() if pair <= refs)
            # 추이 결과를 근거로 단 문장 (지역 · 성별 차이(gap)를 함께 단 문장은 원래 검사로)
            gaps = {d["id"] for d in cmp["derived"] if d["kind"] == "gap"}
            if not refs & (known - set(by_id) - (statements.keys() - gaps)):
                statement_ids.update(series_of[r] for r in refs if r in series_of)
            if statement_ids:
                if len(statement_ids) != 1 or not statement_ids <= statements.keys():
                    bad(text, "한 문장에는 확인된 시점 비교 {cN.statement} 하나만 쓰세요.")
                    continue
                (key,) = statement_ids
                # 시점 비교를 특정할 수 있으면 모델이 쓴 문장 전체를 계산 결과로 교체한다.
                if key not in used_statements:
                    kept[section].append(statements[key])
                    used_statements.add(key)
                continue
            if refs and refs <= insides.keys():
                for key in sorted(refs - used_statements):
                    kept[section].append({"text": insides[key], "refs": [key]})
                used_statements |= refs
                continue
            if any(ref not in directions for ref in direction_refs):
                bad(text, "계산된 증감 방향이 없는 자리표시자를 썼습니다.")
                continue
            text = report_writer.DIRECTION_PLACEHOLDER.sub(lambda match: directions[match[1]], text)
            if unknown := [u for u in used if u not in valued] + [
                u for u in subjects if u not in by_id
            ]:
                bad(text, f"없는 자리표시자를 썼습니다: {', '.join(sorted(set(unknown)))}")
                continue
            if stray := [
                n
                for n in report_writer.NUMBER.findall(report_writer.ANY_PLACEHOLDER.sub("", text))
                if n not in allowed
            ]:
                bad(text, f"숫자를 직접 썼습니다 ({', '.join(stray)}). 자리표시자를 쓰세요.")
                continue
            if report_writer.MULTIPLE.search(report_writer.PLACEHOLDER.sub("", text)):
                bad(text, f"배수 · 절반을 말로 썼습니다. 계산된 값만 자리표시자로 쓰세요: {text}")
                continue
            if why := _other_result(text, refs, by_id, cmp) or _misbound(text, refs, by_id, cmp):
                bad(text, f"{why}: {text}")
                continue
            if any(w in text for w in report_writer.CAUSAL):
                bad(text, f"원인이나 영향을 썼습니다: {text}")
                continue
            if hit := [w for w in report_writer.SPECULATION if w in text]:
                bad(text, f"결과에 없는 추측 · 제언 · 정도 표현({', '.join(hit)}): {text}")
                continue
            if report_writer.COMPARISON.search(report_writer.PLACEHOLDER.sub("", text)) and not any(
                r.startswith("c") for r in refs
            ):
                bad(text, f"비교 · 증감은 derived(c*)를 refs 에 넣을 때만 씁니다: {text}")
                continue
            if wrong := _wrong_direction(text, refs, cmp):
                bad(text, f"{wrong} 방향이 계산과 반대입니다: {text}")
                continue
            if not cmp["trend_ok"] and any(w in text for w in report_writer.TREND):
                bad(text, f"trend_ok 가 false 인데 추세 표현을 썼습니다: {text}")
                continue
            if any(w in text for w in report_writer.STEADY) and not refs & steady:
                bad(text, f"steady 인 derived 없이 '꾸준히/계속'을 썼습니다: {text}")
                continue
            if refs & projected and not any(w in text for w in report_writer.PROJECTION):
                bad(text, f"추계 결과를 쓰면서 '예상/전망/추계'가 없습니다: {text}")
                continue
            if not refs & projected and any(w in text for w in report_writer.GUESS):
                bad(text, f"실제 통계를 예상 · 전망처럼 썼습니다 (실측값은 '~였습니다'): {text}")
                continue
            if not refs or not refs <= known:
                dropped.append({"text": text, "why": "근거(refs)가 없거나 모르는 id"})
                continue
            if any(pair <= refs for pair in blocked):
                dropped.append({"text": text, "why": "비교할 수 없는 두 결과를 한 문장에 씀"})
                continue
            kept[section].append({"text": text, "refs": sorted(refs)})
    told = {u for x in kept["summary"] for u in report_writer.PLACEHOLDER.findall(x["text"])}
    # 요약에서 값을 말한 결과 하나를 분석에서 다시 소개하는 문장은 뺀다
    kept["analysis"] = [
        x for x in kept["analysis"] if len(x["refs"]) > 1 or not set(x["refs"]) <= told
    ]
    if not problems and not kept["summary"]:
        problems.append("summary 가 비었습니다.")
    if missing := unvalued(kept, items):
        problems.append(
            f"값이 있는 결과는 {{rN.value}}로 한 번씩은 쓰세요. 빠진 것: {', '.join(missing)}"
        )
    return kept, problems, dropped


def _region_stem(name: str | None) -> str:
    stem = report_writer.REGION_TAIL.sub("", (name or "").split()[-1] if name else "")
    stem = report_writer.METRO_SHORT.sub(r"\1", stem)
    return {
        "전라북": "전북",
        "전라남": "전남",
        "충청북": "충북",
        "충청남": "충남",
        "경상북": "경북",
        "경상남": "경남",
    }.get(stem, stem)


def _named_regions(text: str) -> set[str]:
    places = set(report_writer.PROVINCE_NAME.findall(text))
    try:
        places.update(indicators.find_regions(text))
    except (StatsNotLoadedError, OperationalError):
        pass
    return {_region_stem(p) for p in places}


def _other_result(text: str, refs: set[str], by_id: dict, cmp: dict) -> str | None:
    """{rN.value}를 쓴 문장이 그 결과가 아닌 다른 결과의 연도 · 지역을 말하는가
    (r1이 '2025년 서울'인데 '2020년 부산 인구는 {r1.value}')"""
    used = {u for u in report_writer.PLACEHOLDER.findall(text) if u in by_id}
    if not used:
        return None
    mine = [by_id[r]["figure"] for r in refs if r in by_id]
    mine_words = " ".join(
        [f.get("label") or "" for f in mine]
        + [str((f.get("conditions") or {}).get("period") or "") for f in mine]
        + [str((f.get("conditions") or {}).get("region") or "") for f in mine]
        + [r.get("label") or "" for f in mine for r in f.get("rows") or []]
        + [d["meaning"] for d in cmp["derived"] if d["id"] in refs]
    )
    years = set(report_writer.YEAR_ONLY.findall(mine_words))
    if wrong := [
        y
        for y in report_writer.YEAR_WORD.findall(report_writer.PLACEHOLDER.sub("", text))
        if y not in years
    ]:
        return f"근거 결과에 없는 연도({', '.join(wrong)})를 썼습니다"
    own = {_region_stem((f.get("conditions") or {}).get("region")) for f in mine}
    own.update(_named_regions(mine_words))
    others = {
        _region_stem((it["figure"].get("conditions") or {}).get("region"))
        for i, it in by_id.items()
        if i not in refs
    }
    mentioned = _named_regions(report_writer.ANY_PLACEHOLDER.sub(" ", text))
    mentioned.update(s for s in others if len(s) >= 2 and s in text)
    if wrong := sorted(
        place
        for place in mentioned - own
        if not any(place + suffix in own for suffix in ("시", "군", "구"))
    ):
        return f"근거 결과가 아닌 다른 결과의 지역({', '.join(wrong)})을 썼습니다"
    return None


def _misbound(text: str, refs: set[str], by_id: dict, cmp: dict) -> str | None:
    """결과가 둘 이상 걸린 문장에서 값마다 그 결과의 시점 · 지역을 붙였는가. 글로 쓴 지역 · 연도는
    어느 값의 것인지 코드가 알 수 없어 ('서울 {r2.value}, 부산 {r1.value}') 쓰지 않고,
    값은 같은 번호의 주어 자리표시자 뒤에 쓴다 ('{r1.subject}는 {r1.value}, {r2.subject}는
    {r2.value}'). 결과가 하나뿐인 문장은 _other_result 가 그 결과의 지역 · 연도인지 본다"""
    of = {d["id"]: set(d["of"]) for d in cmp["derived"]}
    results = {r for r in refs if r in by_id} | {r for c in refs & of.keys() for r in of[c]}
    if len(results) < 2 or not report_writer.PLACEHOLDER.search(text):
        return None
    plain = report_writer.ANY_PLACEHOLDER.sub(" ", text)
    stems = {
        _region_stem((it["figure"].get("conditions") or {}).get("region")) for it in by_id.values()
    }
    said = sorted(s for s in stems if len(s) >= 2 and s in plain) + report_writer.YEAR_WORD.findall(
        plain
    )
    if said:
        return (
            f"결과가 둘 이상인 문장에 시점 · 지역({', '.join(said)})을 글로 썼습니다. "
            "값마다 {rN.subject}로 쓰세요"
        )
    last = None
    for m in report_writer.BOUND_PLACEHOLDER.finditer(text):
        rid, kind = m.group(1), m.group(2)
        if kind == "subject":
            last = rid
        elif rid in by_id and last != rid:
            return f"{{{rid}.value}} 바로 앞에 같은 결과의 {{{rid}.subject}}를 쓰세요"
    return None


def _wrong_direction(text: str, refs: set[str], cmp: dict) -> str | None:
    """추이 결과의 방향과 반대 말을 썼으면 그 id"""
    plain = report_writer.PLACEHOLDER.sub("", text)
    up, down = bool(report_writer.UP.search(plain)), bool(report_writer.DOWN.search(plain))
    for d in cmp["derived"]:
        if d["id"] not in refs or d["kind"] != "series_change":
            continue
        if d["direction"] == "증가" and down and not up:
            return d["id"]
        if d["direction"] == "감소" and up and not down:
            return d["id"]
    return None


def unvalued(kept: dict[str, list[dict]], items: list[dict]) -> list[str]:
    """값이 있는데 어느 문장에도 그 값({rN.value})이 나오지 않은 결과"""
    shown = {
        u
        for sec in kept.values()
        for x in sec
        for u in report_writer.PLACEHOLDER.findall(x["text"])
    }
    return [
        it["id"] for it in items if it["figure"].get("value") is not None and it["id"] not in shown
    ]
