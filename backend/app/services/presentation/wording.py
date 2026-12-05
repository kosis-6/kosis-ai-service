from importlib import import_module

from app.services.ask import ask_followup
from app.services.calculation import indicator_values
from app.services.language.josa import josa
from app.services.presentation.answer_text import trend_wording
from app.services.presentation.answer_text.wording_format import (
    NEGATIVE_MEANING,
    SEX_WORDS,
    _meaning,
    _subject,
    _val,
    _when,
)
from app.services.qa.patterns import NATIONAL_NAMES, _josa, _ro
from app.services.review import substitute
from app.services.statistics import indicators, lookup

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


def _value_text(r):
    name, unit = _subject(r), r.get("unit", "")
    if r["value"] is None:
        return f"{_when(r)} {r['region']}의 {_josa(name, '은는')} 자료가 없습니다."
    meaning = _meaning(r["indicator"], r["value"])
    value = _val(r["value"], unit, full=not meaning)
    if inline := r.get("formula_inline"):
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
        return (
            f"{_compare_text(r)} 장래인구추계({r['scenario']}) 값으로, "
            "실제 통계가 아닌 추계값입니다."
        )
    return (
        f"{r['year']}년 {r['region']}의 {r['indicator']} 장래인구추계({r['scenario']}) 값은 "
        f"{_val(r['value'], r.get('unit', ''))}입니다. 실제 통계가 아닌 추계값입니다."
    )


def _times(high, low, key="region"):
    hi, lo = high["value"], low["value"]
    if not hi or not lo or hi <= 0 or lo <= 0:
        return ""
    if high.get(key) == "전국" or high.get(key) in NATIONAL_NAMES:
        hi, lo = lo, hi
    return f", {round(hi / lo, 2):g}배"


COUNTED_IN = ("명", "건", "가구", "세대", "쌍")


def _is_count(r):
    """많고 적음으로 말할 값인가.

    단위가 '명'이어도 평균(세대당 인구)은 높고 낮음으로 말한다.
    """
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
    """조건 글을 지역 앞에 붙는 꼴로 바꾼다('30% 이상'은 '30% 이상인')."""
    return cond if cond.endswith(("은", "는")) else f"{cond}인"


def _filtered_text(r):
    """복합 질문의 조건 걸러내기 결과: 순위가 아니라 조건을 만족하는 지역 목록."""
    f, unit = r["filtered"], r.get("unit", "")
    head = f"{_when(r)} {_josa(_subject(r), '이가')} {cond_before(f['cond'])} {r['level']}"
    if not r["ranking"]:
        return f"{head}는 없습니다 (전체 {f['total']}곳 중)."
    listed = ", ".join(f"{x['region']}({_val(x['value'], unit)})" for x in r["ranking"][:25])
    more = f" 외 {len(r['ranking']) - 25}곳" if len(r["ranking"]) > 25 else ""
    return f"{head}는 전체 {f['total']}곳 중 {f['count']}곳입니다: {listed}{more}."


def _listed_text(r):
    """복합 질문에서 앞 단계가 고른 지역들의 값: 순위가 아니라 그 지역들의 값 목록."""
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


def _age_sexes(r):
    """연령대별 남녀 인구(indicators.age_sex)의 (남, 여) 구성 결과.

    아니면 None.
    """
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
        text = " ".join(summary({**p, "lead": None}) for p in parts)
        return lead + "\n" + text + _split_tail(r, parts)
    text = " ".join(summary(p) for p in parts)
    return text + _split_tail(r, parts)


def _split_tail(r, parts):
    """나눈 값들 뒤에 붙는 말: 지역별 추이의 끝 · 두 값의 차이."""
    text = ""
    if r.get("split_by") == "region":
        return text + trend_wording._region_trend_end(r)
    vals = [p.get("value") for p in parts]
    if r.get("split_by") == "indicator":
        return text
    if r.get("split_by") == "age" and len(parts) > 2:
        return _age_ends(parts)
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


def _age_ends(parts):
    """연령대 셋 이상을 나란히 놓은 답 끝에 가장 큰 연령대와 가장 작은 연령대를 붙인다.

    단위가 다르거나 값이 빠진 연령대가 있거나 모두 같으면 붙이지 않는다.
    """
    if any(p.get("value") is None for p in parts) or len({p.get("unit") for p in parts}) != 1:
        return ""
    hi = max(parts, key=lambda p: p["value"])
    lo = min(parts, key=lambda p: p["value"])
    if hi["value"] == lo["value"]:
        return ""
    count = hi.get("kind", "count") == "count"
    big, small = ("많고", "적습니다") if count else ("높고", "낮습니다")
    unit = hi.get("unit", "")

    def said(p):
        return f"{_josa(p['indicator'], '이가')} {_ro(_val(p['value'], unit, full=True))}"

    return f" {said(hi)} 가장 {big}, {said(lo)} 가장 {small}."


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
            text = trend_wording._trend_text(r)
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
        return f"{meaning} {text}" if (meaning := trend_wording.meaning_text(r)) else text
    if status in ("out_of_range", "prediction_question") and (
        r.get("suggestion", {}).get("status") == "ok"
    ):
        return f"{_projection_text(r['suggestion'])} {r['reason']}"
    return _refusal_text(r)


def _source_result(result):
    if result.get("split"):
        first = _source_result(result["split"][0])
        notes = list(
            dict.fromkeys(n for p in indicator_values._leaves(result) for n in p.get("notes") or [])
        )
        extra = list(first.get("extra_sources") or [])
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


_MOVED = {
    "NEGATIVE_MEANING": "app.services.presentation.answer_text.wording_format",
    "SEX_IN_NAME": "app.services.presentation.answer_text.wording_format",
    "_body": "app.services.presentation.answer_text.answer_body",
    "_extreme_text": "app.services.presentation.answer_text.trend_wording",
    "_meaning": "app.services.presentation.answer_text.wording_format",
    "_num": "app.services.presentation.answer_text.wording_format",
    "_region_trend_end": "app.services.presentation.answer_text.trend_wording",
    "_row_value": "app.services.presentation.answer_text.wording_format",
    "_signed": "app.services.presentation.answer_text.wording_format",
    "_subject": "app.services.presentation.answer_text.wording_format",
    "_tail": "app.services.presentation.answer_text.wording_format",
    "_tail_lines": "app.services.presentation.answer_text.answer_body",
    "_trend_answer": "app.services.presentation.answer_text.trend_wording",
    "_trend_text": "app.services.presentation.answer_text.trend_wording",
    "_turning_year": "app.services.presentation.answer_text.trend_wording",
    "_val": "app.services.presentation.answer_text.wording_format",
    "_when": "app.services.presentation.answer_text.wording_format",
    "_year_text": "app.services.presentation.answer_text.trend_wording",
    "meaning_text": "app.services.presentation.answer_text.trend_wording",
    "render": "app.services.presentation.answer_text.answer_body",
    "repr_q": "app.services.presentation.answer_text.wording_format",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
