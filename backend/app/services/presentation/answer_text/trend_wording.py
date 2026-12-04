"""추이와 기간별 변화 결과를 설명한다."""

from app.services.presentation.answer_text.wording_format import _subject, _tail, _val, _when
from app.services.qa import which_year
from app.services.qa.patterns import _josa, _ro
from app.services.statistics import indicators, lookup


def _trend_text(r):
    name, unit, c = _subject(r), r.get("unit", ""), r["change"]
    first, last = r["series"][0], r["series"][-1]
    if not c:
        return (
            f"{_when(first)} {r['region']}의 {_josa(name, '은는')} "
            f"{_val(first['value'], unit, full=True)}입니다. "
            "비교할 시점이 하나뿐이라 증감을 계산할 수 없습니다."
        )
    text = (
        f"{r['region']}의 {_josa(name, '은는')} {_when(first)} "
        f"{_val(first['value'], unit, full=True)}, {_when(last)} "
        f"{_val(last['value'], _tail(unit))}입니다. "
    )
    if c["diff"] == 0:
        return text + f"{c['from_year']}년과 같습니다."
    direction = "증가" if c["diff"] > 0 else "감소"
    text += f"{c['from_year']}년 대비 {_val(abs(c['diff']), c['diff_unit'])} {direction}했습니다"
    if "rate" in c:
        text += f"(증감률 {c['rate']:+}{c['rate_unit']})"
    text += "."
    steps = [
        (
            s["year"],
            "증가" if s["diff_from_prev"] > 0 else "감소" if s["diff_from_prev"] < 0 else "같음",
        )
        for s in r["series"]
        if "diff_from_prev" in s
    ]
    if len(r["series"]) > 2:
        if {d for _, d in steps} == {direction}:
            text += f" 이 기간 동안 {_josa(name, '은는')} 매년 {direction}했습니다."
        elif turn := _turning_year(steps):
            year, before, after = turn
            text += f" {_josa(name, '은는')} {year}년까지 {before}하다가 이후 {after}했습니다."
    if lead := _year_text(r):
        return f"{lead} {text}{_trend_answer(r)}"
    return text + _trend_answer(r)


def meaning_text(r):
    """지표의 뜻을 물은 말의 답: 사전의 정의 한 문장."""
    if not (r.get("asked") or {}).get("meaning"):
        return ""
    definition = (indicators.spec(r.get("indicator") or "") or {}).get("definition")
    return f"{definition.rstrip('.')}." if definition else ""


def _year_text(r):
    """어느 해인지 묻는 말의 답: 찾은 해를 첫 문장으로."""
    if (r.get("asked") or {}).get("extreme"):
        return _extreme_text(r)
    f = which_year.found(r)
    if not f:
        return ""
    unit, (y0, y1), first = r.get("unit", ""), f["span"], f.get("first")
    whose, name = f"{r['region']}의", _subject(r)
    about = f"{whose} {_josa(name, '이가')}"
    if f["kind"] == "pass":
        line = f"{f['label']} 아래로 내려간" if f["below"] else f"{_josa(f['label'], '을를')} 넘은"
        if not first:
            return f"{y0}~{y1}년 중 {about} {line} 해는 없습니다."
        value = _val(first["value"], _tail(unit))
        text = f"{about} 처음 {line} 해는 {first['year']}년({value})입니다."
        if f["from_start"]:
            side = "보다 낮습니다" if f["below"] else "보다 높습니다"
            text = f"{about} 자료 첫해인 {y0}년에 이미 {f['label']}{side}({value})."
        kept = (
            f"{f['label']} 아래입니다" if f["below"] else f"{_josa(f['label'], '을를')} 넘었습니다"
        )
    else:
        word = "감소" if f["down"] else "증가"
        if not first:
            return f"{y0}~{y1}년 중 {about} 전년보다 {word}한 해는 없습니다."
        diff = f"{_val(abs(first['diff_from_prev']), r['change']['diff_unit'])} {word}"
        if "rate_from_prev" in first:
            diff += f", {first['rate_from_prev']:+}%"
        when = f"{first['year']}년({diff})"
        if f["kind"] == "change" and f["rate"]:
            return f"{y0}~{y1}년 중 {whose} {name} {word}율이 가장 높았던 해는 {when}입니다."
        if f["kind"] == "change":
            return f"{y0}~{y1}년 중 {about} 전년보다 가장 많이 {word}한 해는 {when}입니다."
        text = f"{y0}~{y1}년 중 {about} 전년보다 처음 {word}한 해는 {when}입니다."
        kept = f"{word}했습니다"
    if f.get("still") and first["year"] != y1:
        text += f" 그 뒤 {y1}년까지 계속 {kept}."
    elif again := f.get("again"):
        text += f" 가장 최근에는 {again['year']}년부터 {y1}년까지 계속 {kept}."
    return text


def _extreme_text(r):
    """값이 가장 컸던(작았던) 해."""
    asked, unit, name = r["asked"], r.get("unit", ""), _subject(r)
    low = asked["extreme"] == "min"
    rows = (r.get("lowest_years" if low else "highest_years") or [])[: asked.get("top") or 1]
    if not rows:
        return ""
    word = "낮았던" if low else "높았던"
    if r.get("kind") == "count":
        word = "적었던" if low else "많았던"
    listed = ", ".join(f"{x['year']}년({_val(x['value'], _tail(unit))})" for x in rows)
    span = f"{r['series'][0]['year']}~{r['series'][-1]['year']}년 중"
    return f"{span} {r['region']}의 {_josa(name, '이가')} 가장 {word} 해는 {listed}입니다."


def _turning_year(steps):
    dirs = [d for _, d in steps]
    if "같음" in dirs:
        return None
    changes = [i for i in range(1, len(dirs)) if dirs[i] != dirs[i - 1]]
    if len(changes) != 1:
        return None
    i = changes[0]
    return steps[i - 1][0], dirs[0], dirs[i]


def _trend_answer(r):
    asked, unit = r.get("asked") or {}, r.get("unit", "")
    out = []
    if sign := asked.get("streak"):
        words = {"positive": "순유입", "negative": "순유출"}
        if r.get("indicator") not in ("순이동",):
            words = {"positive": "양수", "negative": "음수"}
        run = (r.get("runs") or {}).get(sign)
        last = r["series"][-1]
        if run is None:
            out.append(f"이 기간에 {words[sign]}인 해가 없습니다.")
        else:
            out.append(
                f"{run['since']}년부터 {run['until']}년까지 "
                f"{run['years']}년 연속 {words[sign]}입니다."
            )
            if run["until"] != last["year"]:
                value = _ro(_val(last["value"], unit))
                out.append(f"{last['year']}년은 {value} 이어지지 않았습니다.")
    if asked.get("rebound"):
        if r.get("rebound_year"):
            out.append(
                f"감소하다가 다시 오르기 시작한 가장 최근 해는 {r['rebound_year']}년입니다"
                "(전년보다 증가한 첫해 기준)."
            )
        else:
            out.append("이 기간에 감소하다가 다시 오른 해는 없습니다.")
    if asked.get("per_year") and "per_year" in r["change"]:
        per = r["change"]["per_year"]
        word = "늘었습니다" if per > 0 else "줄었습니다"
        if unit == "세":
            word = "늦어졌습니다" if per > 0 else "빨라졌습니다"
        out.append(
            f"해마다 평균 {_val(round(abs(per), 2), r['change']['diff_unit'])}씩 {word}"
            "((마지막 값 − 처음 값) ÷ 햇수)."
        )
    return (" " + " ".join(out)) if out else ""


def _region_trend_end(r):
    ends = [(p.get("region"), p["series"][-1]) for p in r["split"] if p.get("series")]
    if len(ends) < 2 or len({s["year"] for _, s in ends}) != 1:
        return ""
    vals = [(region, s["value"]) for region, s in ends if s["value"] is not None]
    if len(vals) < 2:
        return ""
    first = r["split"][0]
    unit = first.get("unit", "")
    year = ends[0][1]["year"]
    hi, lo = max(vals, key=lambda x: x[1]), min(vals, key=lambda x: x[1])
    if hi[1] == lo[1]:
        return f" {year}년에는 {len(vals)}곳이 모두 같습니다."
    many = first.get("kind") == "count"
    if len(vals) == 2:
        gap = round(hi[1] - lo[1], 3)
        diff_unit = lookup.diff_unit({"unit": unit, "kind": first.get("kind")})
        word = "많습니다" if many else "높습니다"
        return (
            f" {year}년에는 {_josa(hi[0], '이가')} {lo[0]}보다 "
            f"{_val(gap, diff_unit, full=True)} {word}."
        )
    top, bottom = ("가장 많고", "가장 적습니다") if many else ("가장 높고", "가장 낮습니다")
    return (
        f" {year}년에는 {_josa(f'{hi[0]}({_val(hi[1], unit)})', '이가')} {top}, "
        f"{_josa(f'{lo[0]}({_val(lo[1], unit)})', '이가')} {bottom}."
    )
