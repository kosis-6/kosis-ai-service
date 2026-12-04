"""계산 결과를 답 문장·본문·출처로 만드는 단계."""

import re

from app.services.ask import ask_followup
from app.services.calculation import indicator_values
from app.services.language.josa import josa
from app.services.qa import which_year
from app.services.qa.patterns import NATIONAL_NAMES, _josa, _ro
from app.services.review import substitute
from app.services.statistics import indicators, lookup

SEX_WORDS = {"남": "남성 ", "여": "여성 "}

GAP_TEXT = {
    "not_implemented": "수집한 통계표({tables})에 관련 자료가 있지만 아직 답하는 기능이 없습니다. ",
    "not_collected": "아직 수집하지 않은 통계입니다. ",
}

REFUSAL_GUIDE = {
    "parse_error": "",
    "not_supported_question": "아래 지원 지표로 지역·연도를 넣어 질문해 주세요.",
    "missing_region": "지역을 넣어 다시 질문해 주세요.",
    "unknown_region": "시도나 시군구 이름으로 다시 질문해 주세요.",
    "ambiguous_region": "아래 후보 중 하나로 다시 질문해 주세요.",
    "out_of_range": "수록 기간 안의 연도로 다시 질문해 주세요.",
    "region_not_in_year": "그 지역이 있던 연도로 다시 질문해 주세요.",
    "missing_data": "다른 연도나 지역으로 질문해 주세요.",
    "no_region_level": "자료가 있는 지역 단위로 다시 질문해 주세요.",
    "no_joint_table": "조건을 하나씩 나눠 질문해 주세요.",
    "data_loading": (
        "몇 분 뒤 다시 질문해 주세요. 그 전에는 아래 KOSIS 통계표에서 직접 볼 수 있습니다."
    ),
    "error": "",
}


def repr_q(word):
    return f"'{word}'"


def _val(v, unit, full=False):
    if v is None:
        return "자료 없음"
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if " " not in unit:
        return f"{v:,}{unit}"
    if full and "당 " in unit:
        base, tail = unit.rsplit("당 ", 1)
        base = re.sub(r"\d{4,}", lambda m: f"{int(m[0]):,}", base)
        return f"{base}당 {v:,}{tail}"
    return f"{v:,}"


def _tail(unit):
    return unit.rsplit("당 ", 1)[1] if " " in unit and "당 " in unit else unit


def _meaning(name, v):
    meaning = indicators.INDICATORS.get(name, {}).get("meaning")
    if not meaning or v is None:
        return ""
    return f" {meaning.format(value=_val(v, ''))}이라는 뜻입니다."


SEX_IN_NAME = re.compile(r"남편|아내|남자|여자|남성|여성")


def _subject(r):
    name = r.get("indicator", "")
    if SEX_IN_NAME.search(name):
        return name
    return SEX_WORDS.get(r.get("sex"), "") + name


NEGATIVE_MEANING = {
    "자연증가 건수": "사망자가 출생아보다 {value}명 더 많았습니다.",
    "순이동": "전출이 전입보다 {value}명 더 많은 순유출입니다.",
}


def _when(r):
    return r.get("period_label") or r.get("as_of") or f"{r['year']}년"


def _value_text(r):
    name, unit = _subject(r), r.get("unit", "")
    if r["value"] is None:
        return f"{_when(r)} {r['region']}의 {_josa(name, '은는')} 자료가 없습니다."
    meaning = _meaning(r["indicator"], r["value"])
    value = _val(r["value"], unit, full=not meaning)
    if inline := r.get("formula_inline"):
        # 물은 말로 이름 붙인 비율: 무엇을 나눴는지 값 바로 뒤에 (multi_indicator._two)
        value = f"{value}({inline})"
    text = f"{_when(r)} {r['region']}의 {_josa(name, '은는')} {value}입니다." + meaning
    if stage := r.get("stage"):
        text += f" {stage}."
    if times := indicators.times_text(r["indicator"], r["value"]):
        text += f" {times}"
    negative = NEGATIVE_MEANING.get(r["indicator"])
    if negative and r["value"] < 0:
        text += " " + negative.format(value=f"{-r['value']:,}")
    return text


def _projection_text(r):
    if "values" in r:
        # 여러 지역의 추계값 비교 (indicators._with_projection_compare)
        return (
            f"{_compare_text(r)} 장래인구추계({r['scenario']}) 값으로, "
            "실제 통계가 아닌 추계값입니다."
        )
    return (
        f"{r['year']}년 {r['region']}의 {r['indicator']} 장래인구추계({r['scenario']}) 값은 "
        f"{_val(r['value'], r.get('unit', ''))}입니다. 실제 통계가 아닌 추계값입니다."
    )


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
    """지표의 뜻을 물은 말의 답: 사전의 정의 한 문장"""
    if not (r.get("asked") or {}).get("meaning"):
        return ""
    definition = (indicators.spec(r.get("indicator") or "") or {}).get("definition")
    return f"{definition.rstrip('.')}." if definition else ""


def _year_text(r):
    """어느 해인지 묻는 말의 답: 찾은 해를 첫 문장으로"""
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
    """값이 가장 컸던(작았던) 해"""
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


def _times(high, low, key="region"):
    hi, lo = high["value"], low["value"]
    if not hi or not lo or hi <= 0 or lo <= 0:
        return ""
    if high.get(key) == "전국" or high.get(key) in NATIONAL_NAMES:
        hi, lo = lo, hi
    return f", {round(hi / lo, 2):g}배"


COUNTED_IN = ("명", "건", "가구", "세대", "쌍")


def _is_count(r):
    """많고 적음으로 말할 값인가. 단위가 '명'이어도 평균(세대당 인구)은 높고 낮음으로 말한다"""
    return r.get("unit") in COUNTED_IN and r.get("kind", "count") == "count"


def _compare_text(r):
    name, unit = _subject(r), r.get("unit", "")
    valid = [v for v in r["values"] if v["value"] is not None]
    if len(valid) < 2:
        return f"{_when(r)} {name} 값이 있는 지역이 둘 이상이 아니어서 비교할 수 없습니다."
    high, low = valid[0], valid[-1]
    ratio = r.get("ratio") if (r.get("asked") or {}).get("ratio") else None
    if ratio:
        times = ratio["value"]
        tail = f"{times}배입니다." if times >= 1 else f"{times}배로 더 적습니다."
        by_region = {v["region"]: v["value"] for v in r["values"]}
        a, b = ratio["a"], ratio["b"]
        return (
            f"{_when(r)} {a}의 {_josa(name, '은는')} {b}의 {tail}"
            f" ({a} {_val(by_region[a], unit)}, {b} {_val(by_region[b], unit)})"
        )
    if r["gap"] == 0:
        return (
            f"{_when(r)} {_josa(name, '은는')} {_josa(high['region'], '과와')} "
            f"{_josa(low['region'], '이가')} 같습니다."
        )
    gap = _val(r["gap"], r["gap_unit"])
    if len(valid) == 2:
        times = _times(high, low)
        return (
            f"{_when(r)} {_josa(name, '은는')} {_josa(high['region'], '이가')} "
            f"{low['region']}보다 {gap} {'많습니다' if _is_count(r) else '높습니다'}"
            f"({high['region']} {_val(high['value'], unit)}, "
            f"{low['region']} {_val(low['value'], unit)}{times})."
        )
    most, least = ("많은", "적은") if _is_count(r) else ("높은", "낮은")
    return (
        f"{_when(r)} {_josa(name, '이가')} 가장 {most} 지역은 "
        f"{high['region']}({_val(high['value'], unit)}), 가장 {least} 지역은 "
        f"{low['region']}({_val(low['value'], unit)})이며, 차이는 {gap}입니다."
    )


def cond_before(cond: str) -> str:
    """조건 글을 지역 앞에 붙는 꼴로 ('30% 이상' → '30% 이상인', '전국보다 높은'은 그대로)"""
    return cond if cond.endswith(("은", "는")) else f"{cond}인"


def _filtered_text(r):
    """복합 질문의 조건 걸러내기 결과: 순위가 아니라 조건을 만족하는 지역 목록"""
    f, unit = r["filtered"], r.get("unit", "")
    head = f"{_when(r)} {_josa(_subject(r), '이가')} {cond_before(f['cond'])} {r['level']}"
    if not r["ranking"]:
        return f"{head}는 없습니다 (전체 {f['total']}곳 중)."
    listed = ", ".join(f"{x['region']}({_val(x['value'], unit)})" for x in r["ranking"][:25])
    more = f" 외 {len(r['ranking']) - 25}곳" if len(r["ranking"]) > 25 else ""
    return f"{head}는 전체 {f['total']}곳 중 {f['count']}곳입니다: {listed}{more}."


def _listed_text(r):
    """복합 질문에서 앞 단계가 고른 지역들의 값: 순위가 아니라 그 지역들의 값 목록"""
    unit = r.get("unit", "")
    listed = ", ".join(f"{x['region']}({_val(x['value'], unit)})" for x in r["ranking"][:25])
    return f"{_when(r)} {r['listed']['by']}의 {josa(_subject(r), '은는')} {listed}입니다."


def _rank_text(r):
    if r.get("filtered"):
        return _filtered_text(r)
    if r.get("listed") and r.get("ranking"):
        return _listed_text(r)
    name, unit = _subject(r), r.get("unit", "")
    items = r["ranking"]
    if not items:
        return f"{_when(r)} {name} 순위를 매길 자료가 없습니다."
    order = "낮은" if r["order"] == "낮은 순" else "높은"
    if _is_count(r):
        order = {"낮은": "적은", "높은": "많은"}[order]
    head = f"{_when(r)} {_josa(name, '이가')} 가장 {order} {r['level']}"
    if r.get("rank_by") in ("decrease", "increase"):
        moved = "줄어든" if r["rank_by"] == "decrease" else "늘어난"
        who = _josa(r.get("base_indicator") or name, "이가")
        when = f"{r['change_from']}년 → {r['year']}년" if r.get("change_from") else _when(r)
        head = f"{when} {who} 가장 많이 {moved} {r['level']}"
    if r.get("indicator") == "순이동" and r["order"] == "낮은 순":
        head = f"{_when(r)} 인구가 가장 많이 빠져나간(순유출이 가장 큰) {r['level']}"
    listed = ", ".join(f"{x['region']}({_val(x['value'], unit)})" for x in items)
    if target := r.get("target"):
        if target["rank"] is None:
            return f"{_when(r)} {target['region']}의 {name} 값이 없어 순위를 매길 수 없습니다."
        return (
            f"{_when(r)} {target['region']}의 {_josa(name, '은는')} "
            f"{_ro(_val(target['value'], unit))} "
            f"{r['level']} {r['total_regions']}곳 중 {r['order'].replace(' 순', '')} 순으로 "
            f"{target['rank']}위입니다."
        )
    if len(items) > 1 and len({x.get("rank") for x in items}) == 1:
        # 모두 같은 순위(공동 1위): "가장 높은 시도 2곳은"이 아니라 공동 1위로 말한다
        return f"{_josa(head, '은는')} {listed}로 {len(items)}곳이 공동 1위입니다."
    if 1 < len(items) < r["total_regions"]:
        return f"{head} {len(items)}곳은 {listed}입니다."
    top = items[0]
    text = f"{_josa(head, '은는')} {top['region']}({_val(top['value'], unit)})입니다."
    if len(items) == r["total_regions"] > 1:
        last = items[-1]
        other = {"낮은": "높은", "높은": "낮은", "적은": "많은", "많은": "적은"}[order]
        other = f"가장 {other} 곳은"
        if r.get("rank_by") == "increase":
            other = "가장 많이 줄어든 곳은" if last["value"] < 0 else "가장 적게 늘어난 곳은"
        if r.get("indicator") == "순이동":
            other = "가장 많이 들어온(순유입이 가장 큰) 곳은"
            if r["order"] != "낮은 순":
                other = "가장 많이 빠져나간(순유출이 가장 큰) 곳은"
        text += f" {other} {last['region']}({_val(last['value'], unit)})입니다."
    return text


def _composition_text(r):
    if r.get("subject"):
        listed = ", ".join(f"{p['label']} {p['share']}%" for p in r["parts"])
        biggest = max(r["parts"], key=lambda p: p["share"])
        unit = r.get("count_unit", "명")
        focus = [p for p in r["parts"] if p["label"] in (r.get("asked") or {}).get("focus", [])]
        lead = " ".join(
            f"{_when(r)} {r['region']}의 {r['subject']} 중 {_josa(p['label'], '은는')} "
            f"{p['count']:,}{unit}, {p['share']}%입니다."
            for p in focus
        )
        return (lead + " " if lead else "") + (
            f"{_when(r)} {r['region']}의 {r['subject']} 구성(전체 {r['total']:,}{unit})은 "
            f"{listed}입니다. 가장 큰 비중은 {biggest['label']}입니다."
        )
    by = "성별" if r["by"] == "sex" else "연령대별"
    whom = SEX_WORDS.get(r.get("sex"), "")
    if r["indicator"] == indicators.AGE_BANDS:
        most = max(r["parts"], key=lambda p: p["count"])
        return (
            f"{_when(r)} {r['region']} {whom}인구 {r['total']:,}명 가운데 가장 많은 연령대는 "
            f"{most['label']}({most['count']:,}명, {most['share']}%)입니다."
        )
    listed = ", ".join(f"{p['label']} {p['share']}%" for p in r["parts"])
    biggest = max(r["parts"], key=lambda p: p["share"])
    return (
        f"{_when(r)} {r['region']} {whom}인구 {r['total']:,}명의 {by} 구성은 {listed}입니다. "
        f"가장 큰 비중은 {biggest['label']}입니다."
    )


def _refusal_text(r):
    status = r.get("status")
    if status == "unknown_indicator":
        gap = GAP_TEXT.get(r.get("gap"), "")
        if r.get("related"):
            gap = gap.format(tables=", ".join(r["related"]))
        if r.get("reason"):
            return f"{r['reason']} {gap}아래 지원 지표로 다시 질문해 주세요."
        what = josa(f"'{r['indicator']}'", "은는") if r.get("indicator") else "질문하신 지표는"
        return f"{what} 아직 지원하지 않는 지표입니다. {gap}아래 지원 지표로 다시 질문해 주세요."
    if status == "missing_year":
        return f"{r['reason']} {ask_followup.guide(r)}"
    guide = r.get("guide") or REFUSAL_GUIDE.get(status, "")
    if status == "band_mismatch" and r.get("alternative"):
        again = " (구간을 바꿔 다시 질문해 주세요)" if r.get("available_bands") else "."
        guide = r["alternative"] + again
    if status == "unknown_region" and r.get("alternative"):
        guide = f"속한 시군구({r['alternative']})로 다시 질문해 주세요."
        if r.get("also"):
            guide += " " + r["also"]
    if status == "out_of_range" and (latest := r.get("latest_month")):
        y, m = latest
        guide = f"가장 최근 자료인 {y}년 {m}월로 다시 질문해 주세요."
    elif status == "out_of_range" and r.get("available_years"):
        lo, hi = r["available_years"]
        asked = r.get("asked_year")
        near = lo if isinstance(asked, int) and asked < lo else hi
        guide = f"{lo}~{hi}년 사이 연도로 다시 질문해 주세요 (가장 가까운 {near}년 자료가 있음)."
    parts = [r.get("reason") or "답변할 수 없는 질문입니다.", guide]
    return " ".join(p for p in parts if p)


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


def _age_sexes(r):
    """연령대별 남녀 인구(indicators.age_sex)의 (남, 여) 구성 결과. 아니면 None"""
    parts = r.get("split") or []
    if len(parts) != 2 or [p.get("sex") for p in parts] != ["남", "여"]:
        return None
    if any(not p.get("parts") or p.get("by") != "age" for p in parts):
        return None
    men, women = parts
    same = [x["label"] for x in men["parts"]] == [x["label"] for x in women["parts"]]
    return (men, women) if same else None


def _age_sex_text(men, women):
    total = men["total"] + women["total"]
    share = round(men["total"] / total * 100, 1)
    most = [max(p["parts"], key=lambda x: x["count"]) for p in (men, women)]
    return (
        f"{_when(men)} {men['region']} 인구 {total:,}명은 남자 {men['total']:,}명({share}%), "
        f"여자 {women['total']:,}명({round(100 - share, 1)}%)입니다. 가장 많은 연령대는 "
        f"남자 {most[0]['label']}({most[0]['count']:,}명), "
        f"여자 {most[1]['label']}({most[1]['count']:,}명)입니다."
    )


def _split_text(r):
    parts = r["split"]
    if pair := _age_sexes(r):
        return _age_sex_text(*pair)
    if lead := substitute.shared_lead(parts):
        # 값마다 같은 대안 답변(같은 연도로 바꿈): 바꾼 사실은 맨 앞에 한 번만
        text = " ".join(summary({**p, "lead": None}) for p in parts)
        return lead + "\n" + text + _split_tail(r, parts)
    text = " ".join(summary(p) for p in parts)
    return text + _split_tail(r, parts)


def _split_tail(r, parts):
    """나눈 값들 뒤에 붙는 말: 지역별 추이의 끝 · 두 값의 차이"""
    text = ""
    if r.get("split_by") == "region":
        return text + _region_trend_end(r)
    vals = [p.get("value") for p in parts]
    if r.get("split_by") == "indicator":
        return text
    if len(parts) == 2 and None not in vals and all("value" in p for p in parts):
        a, b = parts
        if vals[0] != vals[1]:
            hi, lo = (a, b) if vals[0] > vals[1] else (b, a)
            gap = round(abs(vals[0] - vals[1]), 3)
            unit = lookup.diff_unit({"unit": hi["unit"], "kind": hi.get("kind")})
            who = hi.get("month_label") if r.get("split_by") == "month" else hi["indicator"]
            if r.get("split_by") == "pair":
                who = f"{hi.get('year')}년 {hi.get('region')}"
            word = "많습니다" if hi.get("kind", "count") == "count" else "높습니다"
            same = a.get("indicator") == b.get("indicator")
            if same and {a.get("sex"), b.get("sex")} == {"남", "여"}:
                who = {"남": "남성", "여": "여성"}[hi["sex"]]
            times = _times({"value": max(vals)}, {"value": min(vals)})
            times = f" ({times[2:]})" if times else ""
            text += f" {_josa(who, '이가')} {_val(gap, unit, full=True)} 더 {word}{times}."
    return text


def summary(r):
    text = _summary(r)
    if r.get("lead_basis") and text:
        text = f"{r['lead_basis']} {text}"
    if r.get("lead") and text:
        return f"{r['lead']}\n{text}"
    return text


def _summary(r):
    status = r.get("status")
    if status == "ok" and r.get("split"):
        text = _split_text(r)
        return text
    if status == "ok":
        if "scenario" in r:
            text = _projection_text(r)
        elif "series" in r:
            text = _trend_text(r)
        elif "values" in r:
            text = _compare_text(r)
            stages = [
                f"{_josa(row['region'], '은는')} {_val(row['value'], r['unit'])}로 {row['stage']}."
                for row in r["values"]
                if row.get("stage")
            ]
            if stages:
                text = " ".join([text, *stages])
        elif "ranking" in r:
            text = _rank_text(r)
        elif "parts" in r:
            text = _composition_text(r)
        else:
            text = _value_text(r)
        if r.get("answer_note"):
            text += " " + r["answer_note"]
        return f"{meaning} {text}" if (meaning := meaning_text(r)) else text
    if status in ("out_of_range", "prediction_question") and (
        r.get("suggestion", {}).get("status") == "ok"
    ):
        return f"{_projection_text(r['suggestion'])} {r['reason']}"
    return _refusal_text(r)


def _num(v, unit):
    if v is None:
        return "자료 없음"
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return f"{v:,}{unit}" if len(unit) <= 2 else f"{v:,} ({unit})"


def _signed(v, unit):
    return f"{v:+,}{unit}"


def _row_value(row, unit):
    value = _num(row["value"], unit)
    return f"{value} · {row['stage']}" if row.get("stage") else value


def _body(r):
    unit = r.get("unit", "")
    name = r.get("indicator", "")
    if pair := _age_sexes(r):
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
        most, least = ("많은", "적은") if _is_count(r) else ("높은", "낮은")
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
        head = f"{_when(r)} {name} {cond_before(f['cond'])} {r['level']}"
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
    """연간 실적 뒤에 따로 적는 올해 월별 합 · 장래추계 줄 (_period_tail). 연간 실적 줄과 섞지
    않아 전년 대비 · 전체 변화는 실적만으로 남는다"""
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


def _source_result(result):
    if result.get("split"):
        first = _source_result(result["split"][0])
        notes = list(
            dict.fromkeys(n for p in indicator_values._leaves(result) for n in p.get("notes") or [])
        )
        extra = list(first.get("extra_sources") or [])
        # 성별마다 표가 따로면 남 · 여 값의 표가 다르다
        if (
            result.get("split_by") == "indicator"
            or len({p.get("sex") for p in result["split"]}) > 1
        ):
            seen = {first.get("tbl_id"), *(e.get("tbl_id") for e in extra)}
            for part in result["split"][1:]:
                src = _source_result(part)
                for one in [src, *(src.get("extra_sources") or [])]:
                    if one.get("source") and one.get("tbl_id") not in seen:
                        seen.add(one.get("tbl_id"))
                        extra.append({k: one.get(k) for k in ("source", "basis", "tbl_id", "url")})
        return {**first, "notes": notes, "extra_sources": extra}
    suggestion = result.get("suggestion", {})
    if result.get("status") in ("out_of_range", "prediction_question") and (
        suggestion.get("status") == "ok"
    ):
        return suggestion
    return result


def render(result):
    status = result.get("status")
    src = _source_result(result)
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


def sources(result):
    src = _source_result(result)
    if not src.get("source"):
        return []
    return [
        {
            "name": s["source"],
            "basis": s["basis"],
            "tbl_id": s.get("tbl_id"),
            "url": s.get("url"),
        }
        for s in [src, *(src.get("extra_sources") or [])]
    ]
