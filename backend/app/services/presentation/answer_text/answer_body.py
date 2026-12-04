"""연도·지역·항목별 수치와 계산 근거를 답변 본문으로 출력한다."""

from app.services.presentation import wording
from app.services.presentation.answer_text.wording_format import (
    _num,
    _row_value,
    _signed,
    _subject,
    _when,
)
from app.services.qa.patterns import _josa
from app.services.statistics import indicators


def _body(r):
    unit = r.get("unit", "")
    name = r.get("indicator", "")
    if pair := wording._age_sexes(r):
        men, women = pair
        return [
            f"{men['region']} {_when(men)} 연령대별 남녀 인구",
            *(
                f"- {m['label']}: 남자 {m['count']:,}명 · 여자 {w['count']:,}명"
                for m, w in zip(men["parts"], women["parts"], strict=True)
            ),
        ]
    if "split" in r:
        return [line for p in r["split"] for line in _body(p)]
    if "members" in r:
        subject = _subject(r) if r.get("months") else name
        lines = [f"{r['region']} {subject} ({_when(r)})"]
        lines += [f"- {m['region']}: {_num(m['value'], unit)}" for m in r["members"]]
        lines.append(f"- 합계: {_num(r['value'], unit)}")
        return lines
    if "series" in r:
        lines = [f"{r['region']} {name} ({r['sex']})"]
        prev_year = None
        for s in r["series"]:
            line = f"- {_when(s)}: {_row_value(s, unit)}"
            if "diff_from_prev" in s:
                ch = _signed(s["diff_from_prev"], r["change"]["diff_unit"])
                if "rate_from_prev" in s:
                    ch += f", {_signed(s['rate_from_prev'], '%')}"
                base = "전년" if prev_year in (None, s["year"] - 1) else f"{prev_year}년"
                line += f" ({base} 대비 {ch})"
            lines.append(line)
            prev_year = s["year"]
        lines += _tail_lines(r, unit)
        c = r["change"]
        if not c:
            return lines
        total = _signed(c["diff"], c["diff_unit"])
        if "rate" in c:
            total += f", {_signed(c['rate'], c['rate_unit'])}"
        if (cagr := c.get("cagr")) is not None:
            total += f", 연평균 {_signed(cagr, '%')}"
        if (rel := c.get("relative_rate")) is not None:
            total += f" (비율 자체는 {abs(rel):g}% {'커짐' if rel >= 0 else '작아짐'})"
        lines.append(f"- {c['from_year']}년 → {c['to_year']}년 전체 변화: {total}")
        return lines
    if "values" in r:
        most, least = ("많은", "적은") if wording._is_count(r) else ("높은", "낮은")
        lines = [f"{_when(r)} {name} ({r['sex']}, {most} 순)"]
        lines += [f"- {v['region']}: {_num(v['value'], unit)}" for v in r["values"]]
        if r.get("gap") is not None:
            lines.append(
                f"- 가장 {most} {_josa(r['highest'], '과와')} 가장 {least} {r['lowest']}의 차이: "
                f"{_num(r['gap'], r['gap_unit'])}"
            )
        return lines
    if r.get("listed") and r.get("ranking"):
        lines = [f"{_when(r)} {r['listed']['by']}의 {name} ({r['listed']['count']}곳)"]
        lines += [f"- {x['region']}: {_row_value(x, unit)}" for x in r["ranking"]]
        return lines
    if r.get("filtered"):
        f = r["filtered"]
        head = f"{_when(r)} {name} {wording.cond_before(f['cond'])} {r['level']}"
        lines = [f"{head} ({f['count']}곳, 전체 {f['total']}곳 중)"]
        lines += [f"- {x['region']}: {_row_value(x, unit)}" for x in r["ranking"]]
        return lines
    if "ranking" in r:
        lines = [
            f"{_when(r)} {_subject(r)} {r['level']} 순위 "
            f"({r['order']}, 전체 {r['total_regions']}곳 중)"
        ]
        if r.get("change_from") and r.get("rank_by"):
            y0, y1, before = r["change_from"], r["year"], r.get("value_unit", unit)
            lines += [
                f"{x['rank']}. {x['region']}: {y0}년 {_num(x['from'], before)} → "
                f"{y1}년 {_num(x['to'], before)} ({_signed(x['value'], unit)})"
                for x in r["ranking"]
                if "from" in x
            ]
            return lines
        lines += [f"{x['rank']}. {x['region']}: {_row_value(x, unit)}" for x in r["ranking"]]
        return lines
    if "parts" in r:
        unit = r.get("count_unit", "명")
        bands = name == indicators.AGE_BANDS
        title = name if bands else f"{r.get('subject') or '인구'} 구성"
        when = _when(r) if bands else f"{r['year']}년"
        lines = [f"{r['region']} {when} {title} ({r['sex']}, 전체 {r['total']:,}{unit})"]
        lines += [f"- {p['label']}: {p['count']:,}{unit} ({p['share']}%)" for p in r["parts"]]
        return lines
    if (ops := r.get("operands")) and all(o.get("value") is not None for o in ops):
        a, b = ops
        scale = r.get("scale") or (100 if r.get("kind") == "ratio" else 1)
        times = f" × {scale:,}" if scale != 1 else ""
        op = r.get("op") or "÷"
        return [
            f"- 계산: {a['label']} {a['value']:,}{a['unit']} {op} "
            f"{b['label']} {b['value']:,}{b['unit']}{times} = {_num(r['value'], unit)}"
        ]
    return []


def _tail_lines(r, unit):
    """연간 실적 뒤에 따로 적는 올해 월별 합 · 장래추계 줄 (_period_tail).

    연간 실적 줄과 섞지 않아 전년 대비 · 전체 변화는 실적만으로 남는다.
    """
    lines = []
    if ytd := r.get("this_year"):
        line = f"- {ytd['label']}: {_num(ytd['value'], unit)}"
        if "diff" in ytd:
            line += (
                f" ({ytd['year'] - 1}년 같은 기간 대비 {_signed(ytd['diff'], unit)}, "
                f"{_signed(ytd['rate'], '%')}, 월별 자료)"
            )
        lines.append(line)
    if proj := r.get("projection"):
        tag = f"장래인구추계 {proj['scenario']}, 실적 아님"
        lines += [f"- {p['year']}년: 약 {_num(p['value'], unit)} ({tag})" for p in proj["series"]]
    return lines


def render(result):
    status = result.get("status")
    src = wording._source_result(result)
    lines = []
    if status == "ok":
        lines = _body(result)
    elif status == "ambiguous_region":
        lines = [f"- {c}" for c in result.get("candidates", [])]
    elif status in ("unknown_indicator", "not_supported_question"):
        lines = ["지원 지표: " + ", ".join(result.get("supported", []))]

    notes = list(src.get("notes") or [])
    notes = [n for n in notes if not any(n != m and n in m for m in notes)]
    defs = {sp.get("definition") for sp in indicators.specs().values()}
    notes.sort(key=lambda n: not any(d and d in n for d in defs))
    if src.get("formula"):
        notes.insert(0, f"계산식: {src['formula']}")
    lines += [f"※ {n}" for n in notes]
    if src.get("source"):
        lines.append(f"출처: {src['source']} ({src['basis']})")
    if src.get("url"):
        lines.append(f"통계표: {src['url']}")
    for extra in src.get("extra_sources") or []:
        lines.append(f"출처: {extra['source']} ({extra['basis']})")
        lines.append(f"통계표: {extra['url']}")
    return "\n".join(lines)
