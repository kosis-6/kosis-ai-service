"""통계 답의 지표, 조건, 형태와 계산 근거를 설명한다."""

from datetime import date
from typing import Any

from app.services.presentation import figure
from app.services.review import substitute

MAX_PARTS = 4
MAX_STAGE_ROWS = 20
DATA_TIME_NOTE = ("가장 최근", "자료가 ", "최신 달", "연간 자료")


def leaves(result: dict[str, Any]) -> list[dict[str, Any]]:
    """여러 값으로 나눠 답한 결과(split)의 낱개 결과들.

    나누지 않았으면 그 결과 하나.
    """
    if result.get("split"):
        return [x for part in result["split"] for x in leaves(part)]
    return [result]


def _count_unit(p: dict[str, Any]) -> str | None:
    """구성 답이 비중과 함께 보인 수의 단위 ('807,478명 (8.68%)').

    비중만 있으면 None.
    """
    parts = p.get("parts") or []
    if p.get("unit") != "%" or not parts or any(x.get("count") is None for x in parts):
        return None
    return p.get("count_unit") or "명"


def _shape(p: dict[str, Any], top: int | None) -> list[str]:
    """답의 형태와 기간을 설명한다.

    변화를 답했으면 값이 아니라 변화라고 적는다.
    """
    from app.services import qa

    notes = [str(n) for n in p.get("notes") or []]
    if meaning := qa.meaning_text(p):
        return [f"형태: 지표의 뜻을 설명하고 최근 값을 함께 보임 — {meaning}"]
    if f := p.get("filtered"):
        from app.services.qa import cond_before

        cond = cond_before(str(f.get("cond")))
        return [
            f"형태: 조건 걸러내기 — {cond} {p.get('level') or ''} 전부 "
            f"({f.get('count')}곳, 전체 {f.get('total')}곳 중). 순위가 아님"
        ]
    if (picked := p.get("listed")) and p.get("ranking"):
        names = ", ".join(str(x.get("region")) for x in p["ranking"][:5])
        return [
            f"형태: 고른 지역들의 값 — {picked.get('by')} {picked.get('count')}곳의 값 "
            f"({names}). 순위가 아님 · 질문에 평균 · 합 같은 모으는 말이 없으면 지역마다 값이 답"
        ]
    if p.get("ranking"):
        shown = top or len(p["ranking"])
        names = ", ".join(str(x.get("region")) for x in p["ranking"][:3])
        tied = [x for x in p["ranking"] if x.get("rank") == 1]
        order = p.get("order") or "높은 순"
        end = "하위" if "낮은" in order else "상위"
        total = p.get("total_regions")
        line = (
            f"형태: {p.get('level') or ''} 순위 ({order}), "
            f"전체 {total}곳 중 {end} {shown}곳을 답함 (위에서부터 {names})"
        )
        if total and shown >= total:
            line = (
                f"형태: {p.get('level') or ''}별 값 전부 — {total}곳 모두의 값을 {order}으로 "
                f"정렬해 보임 (지역마다 값을 답함, 위에서부터 {names})"
            )
        if len(tied) > 1:
            line += f" — 1위 {len(tied)}곳은 값이 같은 공동 1위"
        if (start := p.get("change_from")) and p.get("year"):
            return [line, f"기간: {start}년 → {p['year']}년 변화량(두 해 값의 차이)으로 매긴 순위"]
        return [line]
    if p.get("series"):
        years = [x["year"] for x in p["series"]]
        rate = " · 증감률" if "rate" in (p.get("change") or {}) else ""
        this_year = " (올해 값은 월별 최신 달)" if years[-1] >= date.today().year else ""
        if p.get("change") and (found := qa._year_text(p)):
            return [
                f"형태: 물은 해를 찾은 답 — {found}",
                f"기간: {years[0]}~{years[-1]}년 값에서 찾음{this_year}",
            ]
        return [
            f"형태: {years[0]}년 값과 {years[-1]}년 값, 그 사이 변화량{rate} "
            "(사이 연도의 값도 함께 보임)",
            f"기간: {years[0]}~{years[-1]}년 ({len(years)}개 연도){this_year}",
            *(f"지역: {n}" for n in notes if n.endswith(MERGED_NOTES)),
            *_apart(p),
        ]
    if p.get("values") and p.get("highest"):
        values = p["values"] if isinstance(p["values"], list) else []
        names = [str(v.get("region")) for v in values]
        if len(names) > 12:
            names = [*names[:8], f"외 {len(names) - 8}곳 (전체 {len(names)}곳)"]
        regions = ", ".join(names)
        ratio = " + 몇 배" if p.get("ratio") else ""
        line = f"형태: 지역 비교 ({regions}): 값마다 + 차이{ratio}"
        if merged := [n for n in notes if n.endswith(MERGED_NOTES)]:
            line += " — " + " / ".join(merged)
        return [line, *_apart(p)]
    if done := p.get("parts_op"):
        return _parts_shape(done)
    if parts := p.get("parts"):
        more = f" 외 {len(parts) - 8}개" if len(parts) > 8 else ""
        if p.get("unit") == "명":
            shown = ", ".join(f"{x['label']} {x['count']:,}명" for x in parts[:8])
            line = f"형태: 구분별 수 — {len(parts)}개 구분마다의 사람 수 ({shown}{more})"
            if only := p.get("one_at_a_time"):
                line += (
                    f". 지역 하나 · 한 해씩만 보이는 답이라 {only}만 답하고, "
                    "다른 지역 · 연도는 따로 물으라고 답에 밝힘 (조건 누락 · 기간 오류 아님)"
                )
            return [line]
        if unit := _count_unit(p):
            shown = ", ".join(
                f"{x['label']} {x['count']:,}{unit} · {x['share']}%" for x in parts[:8]
            )
            return [
                f"형태: 구성 — 전체를 {len(parts)}개 항목으로 나눠 항목마다 수({unit})와 비중(%)을 "
                f"함께 답함 ({shown}{more})"
            ]
        shown = ", ".join(f"{x.get('label')} {x.get('share')}%" for x in parts[:8])
        return [f"형태: 구성비 — 전체를 {len(parts)}개 항목으로 나눈 비중 ({shown}{more})"]
    if cats := p.get("categories"):
        with_value = [c for c in cats if isinstance(c.get("value"), (int, float))]
        ordered = sorted(with_value, key=lambda c: c["value"], reverse=True) or list(cats)
        if top:
            shown = ", ".join(str(c.get("label")) for c in ordered[:top])
            return [
                f"형태: 구분별 순위 (값이 큰 순), {len(cats)}개 중 상위 {top}개를 답함 ({shown})"
            ]
        labels = ", ".join(str(c.get("label")) for c in ordered[:5])
        return [f"형태: 구분별 값, 값이 큰 순으로 ({labels})"]
    if members := p.get("members"):
        if p.get("months"):
            m0, m1 = p["months"][:2]
            period = p.get("period_label") or f"{m0}~{m1}월"
            return [f"형태: 합계 — {period} {len(members)}개 달의 값을 모두 더한 값"]
        names = ", ".join(str(m.get("region")) for m in members[:6])
        more = f" 외 {len(members) - 6}개" if len(members) > 6 else ""
        return [f"형태: 합계 — {names}{more}를 더한 값 ({len(members)}개)"]
    if total := next((n for n in notes if n.endswith("합계")), None):
        return [f"형태: 합계 ({total[:40]})"]
    if merged := next((n for n in notes if n.endswith(MERGED_NOTES)), None):
        return [f"형태: 묶은 지역 전체의 값 하나 ({merged})"]
    return ["형태: 값 하나"]


MERGED_NOTES = ("의 합계", "합쳐 한 지역처럼 계산한 값")


def _apart(p: dict[str, Any]) -> list[str]:
    """합칠 수 없는 지표를 묶음으로 물어 지역마다 답했는지 본다."""
    if not (why := p.get("apart")):
        return []
    return [f"참고: {why} 묶음 하나의 값이 없어 지역마다 답한 것이 맞는 답 (계산 누락 아님)"]


def _parts_shape(done: dict[str, Any]) -> list[str]:
    """표 경로가 구분으로 계산한 답(dynamic_indicator.parts_answer)의 형태를 설명한다.

    구분의 합, 두 구분의 비교, 구분별 순위 가운데 하나다.
    """
    years = done.get("years")
    period = [f"기간: {years[0]}~{years[1]}년의 값을 모두 더함"] if years else []
    if done["op"] == "sum":
        names = ", ".join(str(x) for x in done.get("labels") or [])
        line = f"형태: 합계 — {names}를 더한 값"
        if missing := done.get("missing"):
            line += f". {', '.join(str(x) for x in missing)}은(는) 자료가 없어 더하지 않음"
        return [line, *period]
    if done["op"] == "list":
        names = ", ".join(str(x) for x in (done.get("labels") or [])[:8])
        dim = f"{done['dim']} " if done.get("dim") else ""
        return [f"형태: {dim}구분별 값(목록) — {names}. 비교 · 순위가 아님", *period]
    if done["op"] == "compare":
        times = f", {done['times']}배" if done.get("times") is not None else ""
        return [
            f"형태: 두 구분 비교 — {done['higher']}가 {done['lower']}보다 "
            f"{done['diff']} 많음{times}",
            *period,
        ]
    labels = [str(x) for x in done.get("labels") or []]
    values = [str(x) for x in done.get("values") or []]
    if len(values) == len(labels):
        labels = [f"{a} {b}" for a, b in zip(labels, values, strict=True)]
    shown = ", ".join(labels)
    dim = f"{done['dim']} " if done.get("dim") else ""
    each = f" — 값은 {dim.strip()} 칸마다의 수 (전체 합계 아님)" if dim else ""
    return [
        f"형태: {dim}구분별 순위 (값이 {'작은' if done.get('low') else '큰'} 순){each}, "
        f"{done.get('of')}개 중 {'하위' if done.get('low') else '상위'} "
        f"{done.get('top')}개를 답함 ({shown})",
        *period,
    ]


def _part(p: dict[str, Any], top: int | None) -> str:
    one = [f"지표: {p.get('indicator')}"]
    if p.get("source"):
        one.append(f"통계표: {p['source']}")
    notes = " ".join(str(n) for n in p.get("notes") or [])
    formula = str(p.get("formula") or "")
    if "부부 단위" in notes:
        side = "여자" if "성별 여자" in formula else "남자"
        one.append(
            f"계산: 전체 {p.get('indicator')} "
            f"(부부 단위 표라 {side} 칸이 곧 전체 건수, 성별 구분 아님)"
        )
    elif formula:
        one.append(f"계산: {formula}")
    if p.get("region"):
        one.append(f"지역: {p['region']}")
    stages = p.get("values") or p.get("series") or p.get("ranking") or [p]
    for row in stages[:MAX_STAGE_ROWS]:
        if row.get("stage") and row.get("value") is not None:
            scope = (row.get("region") or row.get("year")) if row is not p else None
            place = f"{scope} " if scope is not None else ""
            one.append(f"단계: {place}{row['value']}{p.get('unit') or ''}는 {row['stage']}")
    one += _shape(p, top)
    if ytd := p.get("this_year"):
        line = (
            f"올해 값: {ytd.get('label')} 합계 {ytd.get('value')} "
            "(월별 자료, 연간 값이 아니라 따로 적음"
        )
        line += ", 전년 같은 기간과 견줌)" if "diff" in ytd else ")"
        one.append(line)
    if proj := p.get("projection"):
        years = [x["year"] for x in proj.get("series") or []]
        if years:
            one.append(
                f"추계: {years[0]}~{years[-1]}년은 실적이 없어 장래인구추계 "
                f"{proj.get('scenario')} 값을 따로 적음 (실적 아님을 답 첫 문장에 밝힘)"
            )
    if (
        not p.get("series")
        and p.get("year")
        and not (p.get("parts_op") or {}).get("years")
        and not (p.get("ranking") and p.get("change_from"))
    ):
        one.append(f"연도: {p['year']}년" + (f" ({p['as_of']})" if p.get("as_of") else ""))
    if p.get("sex") and p["sex"] != "계":
        one.append(f"성별: {p['sex']}")
    if p.get("ages"):
        one.append(f"연령: {p['ages']}")
    elif cells := p.get("age_cells"):
        lo, hi = (cells.get("band") or [None, None])[:2]
        band = f"{lo}세 이상" if hi is None or hi >= 120 else f"{lo}~{hi}세"
        one.append(f"연령: {band} (연령 칸 {cells.get('count')}개를 더함)")
    if p.get("unit"):
        counted = _count_unit(p)
        one.append(f"단위: {counted}, %" if counted else f"단위: {p['unit']}")
    from app.services.statistics import indicators

    if times := indicators.times_text(str(p.get("indicator") or ""), p.get("value")):
        one.append(f"배수: {times} (값 ÷ 100, 답에 함께 적음)")
    if "부부 단위" not in notes and "남편" in formula and "아내" in formula:
        one.append("참고: 부부 단위 표라 남편 쪽과 아내 쪽 총계는 같은 전체 건수 (더하지 않음)")
    if figure.is_projection(p):
        one.append("참고: 장래추계 통계표의 추계값")
    return " / ".join(one)


OPERAND_WORDS = {"diff": ("뺀", "−"), "sum": ("더한", "+")}


def _operands_line(p: dict[str, Any]) -> str | None:
    """두 값을 계산한 답이 실제로 쓴 두 값과 그 표를 적는다.

    계산은 답이 한 그대로 적는다. 차이를 '÷'로 적지 않는다.
    """
    ops = [o for o in p.get("operands") or [] if isinstance(o, dict) and o.get("value") is not None]
    if p.get("method") != "cross" or len(ops) != 2:
        return None
    verb, sign = OPERAND_WORDS.get((p.get("cross") or {}).get("form"), ("나눈", "÷"))
    shown = [
        f"{o.get('label')} {o['value']:,}{o.get('unit') or ''}"
        + (f" ({o['tbl_id']})" if o.get("tbl_id") else "")
        for o in ops
    ]
    return f"이미 가져와 {verb} 두 값: {shown[0]} {sign} {shown[1]}"


def describe(result: dict[str, Any] | None, parsed: dict[str, Any] | None = None) -> str | None:
    """답의 지표, 조건, 형태, 계산을 글로 요약한다.

    Returns:
        요약한 글. 값이 있는 답이 아니면 None.
    """
    if not result or result.get("status") != "ok":
        return None
    parts = leaves(result)
    top = (parsed or {}).get("top")
    lines = [_part(p, top) for p in parts[:MAX_PARTS]]
    used = [x for p in parts for x in (p, *(p.get("extra_sources") or []))]
    tables = list(
        dict.fromkeys(
            str(x.get("source") or x.get("tbl_id"))
            for x in used
            if x.get("source") or x.get("tbl_id")
        )
    )
    for p in parts[:MAX_PARTS]:
        if line := _operands_line(p):
            lines.append(line)
    if tables:
        lines.append("사용한 통계표: " + " / ".join(tables[:MAX_PARTS]))
    if result.get("kind") == "composite" and result.get("steps_text"):
        lines.insert(0, f"계산 순서(코드가 차례로 계산함): {result['steps_text']}")
        for n in [str(x) for x in result.get("notes") or []][:3]:
            lines.insert(1, f"앞 단계 결과: {n}")
    for t in result.get("times") or []:
        lines.insert(0, f"시점: {t} (질문의 '최신'을 두 자료가 함께 있는 해로 맞춤 · 답에 밝힘)")
    for a in result.get("assumed") or []:
        lines.insert(
            0, f"정한 기준: {a} (질문에 숫자 기준이 없음 · 답에 밝힘, 조건 누락 · 임의 해석 아님)"
        )
    ends = {(p["series"][0]["year"], p["series"][-1]["year"]) for p in parts if p.get("series")}
    if (two := (parsed or {}).get("two_points")) and tuple(two) in ends:
        lines.append(
            f"형태 설명: {two[0]}년과 {two[1]}년 두 시점을 견준 질문은 그 사이 연도를 함께 보여 "
            f"주는 추이로 답한다. 처음({two[0]}년) → 끝({two[1]}년) 변화량 · 증감률이 두 시점의 "
            "비교다 (기간이 다른 것이 아님)"
        )
    if cc := substitute.common_change(result):
        lines.append(
            f"바꾼 조건: {cc.get('name')} {cc.get('from')} → {cc.get('to')} "
            "(물은 조건의 자료가 없어 바꾸고 답 첫 문장에 밝힘)"
        )
    for gone in result.get("absent_regions") or []:
        born = f"{gone['born']}년에 생겨 " if gone.get("born") else ""
        lines.append(
            f"자료 없는 지역: {gone.get('region')} — {born}{result.get('year')}년 값이 없어 "
            "그 해에는 비교할 수 없음. 있는 지역 값만 답하고 그 사실과 비교 가능한 해를 답에 밝힘 "
            "(조건 누락 · 형태 오류 아님)"
        )
    for st in result.get("settled") or []:
        names = " · ".join(name for _, name in st.get("options") or [])
        lines.append(
            f"정하지 못한 칸: {st.get('dim_name')} — {names} 중 하나 (합계나 첫 후보로 답함)"
        )
    if left := result.get("left_out"):
        names = ", ".join(f"'{s}'" for s in left)
        lines.append(
            f"함께 물었지만 뺀 지표: {names} (인구 통계 제공 범위 밖이라 빼고 답 끝에 밝힘)"
        )
    if len(parts) > 1:
        lines.insert(0, f"(답을 {_split_how(parts)} 계산해 함께 보여 줌: {len(parts)}개)")
        if v := result.get("verdict"):
            lines.append(f"형태: 두 값 비교 — 큰 쪽 판정 ({v.get('line')})")
        elif (pair := _two_values(parts)) is not None:
            lines.append(pair)
        if notes := [str(n) for n in result.get("notes") or []]:
            lines.append("함께 적은 것: " + " / ".join(notes[:3]))
    return "\n".join(lines)


def _split_how(parts: list[dict[str, Any]]) -> str:
    """나눠 답한 값들이 무엇으로 나뉘었는지 찾는다.

    남녀로 나눈 것은 값들에 남과 여가 함께 있을 때뿐이다. 지표가 다른 값('출생아 수'와 '개 보유
    가구')은 성별 칸이 '계'와 빈 값으로 달라도 남녀로 나눈 것이 아니다.
    """
    axes = []
    if len({p.get("indicator") for p in parts}) > 1:
        axes.append("지표")
    if len({p.get("region") for p in parts}) > 1:
        axes.append("지역")
    if {"남", "여"} <= {p.get("sex") for p in parts}:
        axes.append("남 · 여")
    if axes == ["남 · 여"]:
        return "남 · 여 따로"
    return f"{' · '.join(axes)}마다" if axes else "여러 값"


BOTH_AND_COMPARE = "형태: 두 값을 각각 답하고 비교도 덧붙임"


def _two_values(parts: list[dict[str, Any]]) -> str | None:
    """따로 답한 값 두 개의 큰 쪽과 차이를 한 줄로 설명한다.

    단위만 같은 다른 지표는 비교하지 않는다. 두 값을 각각 답한 위에 비교를 덧붙였다고 적어, 비교만
    답한 것으로 읽히지 않게 한다.

    Returns:
        비교 설명. 값이 둘이 아니거나 지표가 다르면 None.
    """
    if len(parts) != 2 or any(not isinstance(p.get("value"), (int, float)) for p in parts):
        return None
    a, b = parts
    if a.get("unit") != b.get("unit"):
        return None
    if str(a.get("indicator") or "") != str(b.get("indicator") or ""):
        return None

    def label(p: dict[str, Any]) -> str:
        if p.get("sex") in ("남", "여") and a.get("sex") != b.get("sex"):
            return {"남": "남성", "여": "여성"}[p["sex"]]
        return str(p.get("region") or p.get("indicator") or "값")

    if a["value"] == b["value"]:
        return f"{BOTH_AND_COMPARE} — {label(a)}와 {label(b)}가 같음"
    hi, lo = (a, b) if a["value"] > b["value"] else (b, a)
    gap = hi["value"] - lo["value"]
    gap_text = f"{gap:,}" if float(gap).is_integer() else f"{round(gap, 2):,}"
    return f"{BOTH_AND_COMPARE} — 큰 쪽 {label(hi)} (차이 {gap_text}{hi.get('unit') or ''})"
