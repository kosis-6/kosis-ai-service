"""여러 지표의 분자와 분모를 조회해 비율을 계산한다."""

from __future__ import annotations

import re

from app.services.calculation import cross_indicator, multi_indicator
from app.services.calculation.comparisons import indicator_comparison
from app.services.language.josa import josa, ro
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator

RATE_WORDS = re.compile(r"비율|비중|%|퍼센트|몇\s*프로")


# '이혼률 · 이혼율'처럼 -률/-율로 물은 비율 (조사가 붙어도). '몇 배'를 물으면 배로 둔다
RATE_PARTICLE = r"(?:은|는|이|가|을|를|도|만|의|과|와|로)?"


RATE_SUFFIX = re.compile(rf"(?P<word>[가-힣]+(?:률|율)){RATE_PARTICLE}(?![가-힣])")


# -률/-율로 끝나도 비율이 아닌 낱말
NOT_RATE = ("법률", "효율", "자율", "규율", "환율", "확률", "선율", "음률", "운율", "계율")


TIMES_ASKED = re.compile(r"몇\s*배")


def rate_word(text: str) -> bool:
    """'-률/-율'로 비율을 말했나 (법률 · 환율 같은 낱말은 빼고)"""
    return any(not m.group("word").endswith(NOT_RATE) for m in RATE_SUFFIX.finditer(text or ""))


def asks_rate(question: str) -> bool:
    """분자 ÷ 분모를 %로 낼까: 비율 · 비중 · % 를 말했거나 '-률/-율'로 물었다 ('몇 배'는 배)"""
    if RATE_WORDS.search(question):
        return True
    return rate_word(question) and not TIMES_ASKED.search(question)


# 검색어 앞의 분류 낱말 ('시도별 외국인 아내 이혼 건수' → '외국인 아내 이혼 건수')
AXIS_WORD = re.compile(r"^(?:\S+별\s+)+")


# 출처 글 '기관, 표 이름 (표 ID)' 의 표 이름
SOURCE_TABLE = re.compile(r",\s*(?P<name>[^,]+?)\s*\([A-Za-z0-9_]+\)\s*$")


# 질문 구절 끝의 '-률/-율' (조사가 붙어도: '… 중의 이혼률은' → '… 중의 이혼 비율')
RATE_TAIL = re.compile(rf"(?P<stem>[가-힣]+)(?P<suffix>률|율){RATE_PARTICLE}\s*$")


# 구절 끝의 '비율 · 비중' 뒤 조사 ('노인 비율은' → '노인 비율')
RATE_WORD_TAIL = re.compile(r"(비율|비중)(?:은|는|이|가|을|를|도|만|의)\s*$")


def _search_name(target: dict) -> str:
    return AXIS_WORD.sub("", (target.get("search") or "").strip()).strip()


def _table_name(target: dict, value: dict) -> str:
    """값을 실제로 읽은 표로 만든 이름
    ('시도/시군구/외국인 아내의 국적별 이혼' → '외국인 아내의 이혼 건수'):
    마지막 '/' 뒤 표 제목에서 분류 낱말 '…별'을 빼고 단위에 맞는 말을 붙인다"""
    tbl_id = value.get("tbl_id")
    name = next(
        (c.get("tbl_nm") for c in target.get("candidates") or [] if c.get("tbl_id") == tbl_id),
        None,
    )
    if not name and (m := SOURCE_TABLE.search(str(value.get("source") or ""))):
        name = m.group("name")
    if not name:
        return ""
    words = [w for w in name.split("/")[-1].split() if not w.endswith("별")]
    base = " ".join(words).strip()
    if not base or base.endswith(("수", "건수")):
        return base
    return f"{base} {'건수' if value.get('unit') == '건' else '수'}"


def rate_title(span: str) -> str:
    """비율 답의 제목: 질문의 말에서 끝말만 '비율'로 ('… 중의 이혼률' → '… 중의 이혼 비율')"""
    span = span.strip()
    if RATE_WORDS.search(span):
        return RATE_WORD_TAIL.sub(r"\1", span)
    m = RATE_TAIL.search(span)
    if m and not (m.group("stem") + m.group("suffix")).endswith(NOT_RATE):
        return f"{span[: m.start()]}{m.group('stem')} 비율"
    return f"{span} 비율"


def event_ratio_note(num_name: str, den_name: str, num: dict, den: dict) -> str | None:
    """다른 사건의 건수끼리 나눈 비율의 정의 주석 (둘 다 '건'일 때).
    같은 해 이혼 ÷ 같은 해 혼인은 혼인한 사람을 따라가 센 이혼 비율이 아니다"""
    if num.get("unit") != "건" or den.get("unit") != "건":
        return None
    ny, dy = num.get("year"), den.get("year")
    if ny and dy and ny != dy:
        # 두 연도의 값을 나눈 비율(#292)은 '같은 해'가 아니다: 실제 연도를 적는다
        head = f"{ny}년 {josa(num_name, '을를')} {dy}년 {ro(den_name)} 나눈 값으로"
    else:
        head = f"같은 해 {josa(num_name, '을를')} 같은 해 {ro(den_name)} 나눈 값으로"
    if "이혼" in num_name and "혼인" in den_name:
        return f"{head}, 혼인한 사람 중 이혼한 비율과는 다릅니다"
    return f"{head}, 같은 대상을 따라가며 센 비율과는 다릅니다"


def ratio_names(tn: dict, td: dict, num: dict, den: dict) -> tuple[str, str, bool]:
    """비율 답에 쓸 분자 · 분모 이름. 보통은 질문 구절(span) 그대로다
    ('1인 가구 중 노인 1인 가구 비율'처럼 분자가 분모를 품는 것은 정상이다).
    구절이 꼬이면 값을 읽은 표 이름으로 바꾼다 (표 이름을 못 만들면 계획의 검색어):
    - 분자 구절이 '분모 + 중'을 품을 때 ('미혼 남성 중 취업자' → '미혼 남성 중 미혼 남성 중 취업자')
    - 분자 구절이 비율 말(-률 · 비율)이라 건수의 이름이 아닐 때
      ('외국인 여성과 결혼한 사람들 중의 이혼률': '… 사람들 중 … 사람들 중의 이혼률 비율'이 되고,
      답 판정이 '이혼률 5,743건'을 보고 계산식이 틀렸다고 거절했다).
    계획의 검색어는 LLM 이 쓴 말이라 '혼인자 중 이혼자 수'처럼 값보다 센 말이 될 수 있어
    표 이름이 먼저다"""
    n, d = indicator_comparison._span(tn), indicator_comparison._span(td)
    nested = bool(d) and d != n and re.search(re.escape(d) + r"\s*중", n) is not None
    if not (nested or rate_word(n) or RATE_WORDS.search(n)):
        return n, d, False
    for sn, sd in (
        (_table_name(tn, num), _table_name(td, den)),
        (_search_name(tn), _search_name(td)),
    ):
        if sn and sd and sn != sd:
            return sn, sd, True
    return n, d, False


def _two(op: str, question: str, parsed: dict, ok, trace: dict, combine=None) -> dict | None:
    (ta, ra), (tb, rb) = ok
    a, b = indicator_comparison._value(ra), indicator_comparison._value(rb)
    if not a or not b:
        return None
    years = (ta.get("operand_year"), tb.get("operand_year"))
    different_years = all(years) and years[0] != years[1]
    if different_years and (a.get("year"), b.get("year")) != years:
        return None
    if different_years and a.get("unit") != b.get("unit"):
        return None
    renamed = False
    if op == "diff":
        if a.get("unit") != b.get("unit"):
            return None
        c = cross_indicator.Cross(
            indicator_comparison._span(ta), indicator_comparison._span(tb), 1, "diff"
        )
        num, den = a, b
    else:
        units = cross_indicator.COUNT_UNITS
        if a.get("unit") not in units or b.get("unit") not in units:
            return None
        a_is_num, by = indicator_comparison.ratio_order(question, ta, tb, combine or {})
        trace.setdefault("multi", {})["ratio_by"] = by
        (tn, num), (td, den) = ((ta, a), (tb, b)) if a_is_num else ((tb, b), (ta, a))
        scale = 100 if asks_rate(question) else 1
        cell = num.get("source_cell")
        if (
            scale == 100
            and cell
            and cell == den.get("source_cell")
            and indicator_comparison._span(tn) != indicator_comparison._span(td)
        ):
            # 다른 대상을 물었는데 분자와 분모가 같은 원자료를 읽으면 조건이 빠진 계산이다.
            trace.setdefault("multi", {})["ratio_skip"] = "분자와 분모가 같은 원자료 항목을 사용함"
            return None
        num_name, den_name, renamed = ratio_names(tn, td, num, den)
        if renamed:
            trace.setdefault("multi", {})["ratio_names"] = [num_name, den_name]
        # 이름을 바꾼 비율은 '중 … 비율'(부분 ÷ 전체)로 단정하지 않고 '대비'로 쓴다
        form = "within" if scale == 100 and not renamed else "versus"
        c = cross_indicator.Cross(num_name, den_name, scale, form)
    c.units = {c.num: num.get("unit"), c.den: den.get("unit")}
    result = cross_indicator.combine_value(
        c,
        {**num, "indicator": c.num},
        {**den, "indicator": c.den},
        parsed,
        different_years=different_years,
    )
    if result.get("status") != "ok":
        return None
    result["method"] = "multi"
    if renamed and c.scale == 100:
        # 제목은 물은 말에서 끝말만 '비율'로, 무엇을 나눴는지는 값 뒤 괄호에 ('… 중의 이혼 비율은
        # 39.13%(외국인 아내의 이혼 건수 ÷ 외국인 아내의 혼인 건수 × 100)입니다')
        result["indicator"] = rate_title(indicator_comparison._span(tn))
        result["formula_inline"] = c.formula
    if op == "ratio" and (note := event_ratio_note(c.num, c.den, num, den)):
        # 건 ÷ 건이면 이름을 바꾸지 않았어도 늘 붙인다 (11/30 세진: 지연님 방식 + 항상)
        result["notes"] = [note, *(result.get("notes") or [])]
    return indicator_comparison._response(parsed, result, trace, names=[c.num, c.den])


async def _filter_then_lookup(question, parsed, found, targets, trace) -> dict | None:
    flt = next((t for t in targets if t.get("role") == "filter"), targets[0])
    rest = [t for t in targets if t is not flt]
    low = bool(re.search(r"(가장|제일)\s*(적|낮|작)", question))
    asked = {**parsed, "top": 1, "regions": [], "ascending": low}
    ((res_f, sub_f),) = await indicator_comparison._all(question, asked, found, [flt], "rank")
    trace["multi"]["targets"] = [
        {"span": indicator_comparison._span(flt), "by": sub_f.get("by"), "role": "filter"}
    ]
    ranking = ((res_f or {}).get("result") or {}).get("ranking") or []
    if not indicator_comparison._ok(res_f) or not ranking:
        return None
    region = ranking[0]["region"]
    outcomes = await indicator_comparison._all(
        question, {**parsed, "regions": [region]}, found, rest, "value"
    )
    _record_more(trace, rest, outcomes)
    ok = [(t, r) for t, (r, _) in zip(rest, outcomes, strict=True) if indicator_comparison._ok(r)]
    failed = [
        t for t, (r, _) in zip(rest, outcomes, strict=True) if not indicator_comparison._ok(r)
    ]
    label = josa(indicator_comparison._span(flt), "이가")
    lead = (
        f"{label} 가장 {'낮은' if low else '높은'} 지역은 {region}입니다. "
        "그 지역의 값을 계산했습니다"
    )
    if not ok:
        return indicator_comparison._response(
            parsed, res_f["result"], trace, [lead, *map(indicator_comparison._missed_note, failed)]
        )
    return indicator_comparison._side_by_side(parsed, [(flt, res_f), *ok], failed, trace, [lead])


def _record_more(trace: dict, targets, outcomes) -> None:
    trace["multi"].setdefault("targets", [])
    trace["multi"]["targets"] += [
        {
            "span": indicator_comparison._span(t),
            "by": sub.get("by"),
            "status": (res or {}).get("status"),
        }
        for t, (res, sub) in zip(targets, outcomes, strict=True)
    ]


def _dictionary_value(res: dict) -> bool:
    result = res.get("result") or {}
    return (
        indicator_comparison._ok(res)
        and indicators.spec(str(result.get("indicator") or "")) is not None
    )


def no_joint_lead(names: list[str]) -> str:
    joined = " · ".join(f"'{n}'" for n in names)
    return (
        f"{joined} 조건을 함께 가진 대상을 따로 집계한 통계표가 없어 그 수는 알 수 없습니다. "
        "대신 조건마다의 값을 보여 드립니다."
    )


def each_instead(
    question: str, parsed: dict, answers: list[tuple[str, dict]], trace: dict, names: list[str]
) -> dict | None:
    """두 조건을 함께 가진 수를 집계한 표가 없을 때 거절 대신 조건마다의 값을 나란히 보인다.
    첫 문장에 함께 가진 수는 알 수 없다고 밝힌다 (밝힌 대안이라 답 판정에 넘기지 않는다:
    result.no_joint_each). 모든 조건을 지표 사전의 지표로 계산했을 때만 보인다: 표에서 바로
    계산한 값은 조건만으로 칸을 잘못 잡을 수 있는데, 판정을 받지 않으니 거절 그대로 둔다 (None)"""
    answers = [(span, res or {}) for span, res in answers]  # 계산하지 못한 조건은 None
    if not all(multi_indicator._dictionary_value(res) for _, res in answers):
        return None
    done = multi_indicator.side_by_side(question, parsed, answers, trace)
    if done is None:
        return None
    done["answer"] = f"{no_joint_lead(names)}\n\n{done['answer']}"
    done["result"] = {**done["result"], "no_joint_each": True}
    return done


async def _intersect(question, parsed, found, targets, trace) -> dict | None:
    names = [indicator_comparison._span(t) for t in targets]
    if not multi_indicator.REGION_FILTER.search(question) and parsed.get("type") != "rank":
        # 일부 자연어 질문은 조건을 지표 두 개로 잘못 분해한다. 같은 표에 두 분류 축이
        # 함께 있으면 원 질문 전체를 그 표에서 계산해 본 뒤에만 "공동 집계 표 없음"으로 끝낸다.
        if candidates := joint_candidates(found.get("handoff") or {}, targets):
            if result := await _one_table_intersection(question, parsed, found, candidates, trace):
                return result
        outcomes = await indicator_comparison._all(question, parsed, found, targets)
        indicator_comparison._record(trace, targets, outcomes)
        answers = [
            (indicator_comparison._span(t), r) for t, (r, _) in zip(targets, outcomes, strict=True)
        ]
        if done := each_instead(question, parsed, answers, trace, names):
            return done
        joined = " · ".join(f"'{n}'" for n in names)
        text = (
            f"{joined} 조건을 함께 만족하는 대상을 따로 집계한 통계표를 찾지 못했습니다. "
            "두 통계의 숫자를 더하거나 빼서 만들 수 있는 값이 아니라 숫자를 내지 않습니다."
        )
        recs = found.get("recommendations") or []
        out = {
            "status": "no_joint_table",
            "answer": text,
            "parsed": {**parsed, "indicators": names},
            "result": {"status": "no_joint_table", "reason": text},
            "sources": [],
            "trace": trace,
        }
        if recs:
            out["tables"] = {"status": "ok", "recommendations": recs}
        return out
    top = parsed.get("top") or multi_indicator.INTERSECT_TOP
    outcomes = await indicator_comparison._all(
        question, {**parsed, "top": None, "regions": []}, found, targets, "rank"
    )
    indicator_comparison._record(trace, targets, outcomes)
    if not all(indicator_comparison._ok(r) for r, _ in outcomes):
        return None
    tops = [[row["region"] for row in r["result"].get("ranking") or []][:top] for r, _ in outcomes]
    both = [region for region in tops[0] if all(region in t for t in tops[1:])]
    if both:
        lead = f"{' · '.join(names)} 모두 상위 {top}곳에 드는 지역은 {', '.join(both)}입니다"
    else:
        lead = f"{' · '.join(names)} 모두 상위 {top}곳에 드는 지역은 없습니다"
    parts = []
    for r, _ in outcomes:
        part = dict(r["result"])
        part["ranking"] = (part.get("ranking") or [])[:top]
        parts.append(part)
    # joined: 결론(둘 다 상위 N곳인 곳)이 값 목록에 없어 보고서에 담지 않는다 (figure.figures_of)
    result = {"status": "ok", "split": parts, "split_by": "indicator", "joined": "intersect"}
    result.update({k: parts[0][k] for k in ("source", "basis", "tbl_id", "url") if k in parts[0]})
    out = indicator_comparison._response(parsed, result, trace, names=names)
    out["answer"] = f"{lead}.\n\n{out['answer']}"
    return out


async def _one_table_intersection(question, parsed, found, candidates, trace):
    target = {
        "span": question,
        "question": question,
        "conditions": {},
        "candidates": candidates,
    }
    sub = {"dynamic": []}
    try:
        result = await dynamic_indicator._compute_target(
            question,
            {**parsed, "indicators": None, "unsupported": None},
            found,
            target,
            sub,
        )
    except Exception:
        multi_indicator.logger.exception("한 표에서 교집합 조건 계산 실패")
        result = None
    trace["multi"]["joint_table"] = {
        "tables": [c.get("tbl_id") for c in candidates],
        "status": (result or {}).get("status"),
    }
    trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])
    return result if indicator_comparison._ok(result) else None


JOINT_MAX = 3  # 한 표 비율로 시도할 표 수


def joint_candidates(h: dict, targets: list[dict]) -> list[dict]:
    """비율의 분자 · 분모(또는 함께 만족할 조건들)를 한 표에서 낼 후보: 모든 지표의 후보에 있는
    표 + 질문 전체 상위 표 (조건 확인에 ✘가 없는 것). 탐색이 고른 표가 앞에 온다"""
    if len(targets) < 2:
        return []
    # 모든 지표의 후보에 있는 표: 지표가 셋이면 셋 다 (앞 둘만 보면 '농업 종사 남자' · '어업 종사
    # 남자'처럼 후보가 같은 두 지표의 표가 질문 전체 상위 표를 밀어낸다)
    per = [{c.get("tbl_id"): c for c in t.get("candidates") or []} for t in targets]
    both = [per[0][i] for i in per[0] if all(i in other for other in per[1:])]
    # 항목 조건(item:) ✘는 보지 않는다: 칸에 반영했는지는 계산이 확인한다
    # (dynamic_indicator.skip_reason 과 같은 기준, '농업'을 '농림어업종사자' 칸으로)
    whole = [
        c
        for c in h.get("whole") or []
        if not any(
            v is False
            for k, v in (c.get("checks") or {}).items()
            if not k.startswith(dynamic_indicator.ITEM_CHECK)
        )
    ]
    out: list[dict] = []
    for c in sorted(both, key=lambda c: not c.get("picked")) + whole:
        if c.get("tbl_id") and c["tbl_id"] not in {o["tbl_id"] for o in out}:
            out.append({**c, "picked": False, "review": c.get("review")})
    if out:
        out[0] = {
            **out[0],
            "picked": True,
        }  # 첫 표는 검토가 고른 표처럼 잇기 · 칸 고르기 LLM 을 쓴다
    return out[:JOINT_MAX]


async def _one_table_ratio(
    question: str, parsed: dict, found: dict, cands: list[dict], trace: dict
):
    """한 표에서 분자 ÷ 분모: 원래 질문 문장으로 dynamic_indicator 를 부른다 (표 안의 비율 계산은
    질문에 비율 · 비중 · % 가 있을 때 돈다). 비율 값이 나오면 그 답, 아니면 None"""
    target = {"span": question, "question": question, "conditions": {}, "candidates": cands}
    sub: dict = {"dynamic": []}
    try:
        res = await dynamic_indicator._compute_target(question, parsed, found, target, sub)
    except Exception:
        multi_indicator.logger.exception("한 표 비율 계산 실패")
        res = None
    trace["multi"]["one_table"] = {
        "tables": [c.get("tbl_id") for c in cands],
        "status": (res or {}).get("status"),
        "kind": ((res or {}).get("result") or {}).get("kind"),
    }
    trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])
    r = (res or {}).get("result") or {}
    # 한 분류의 두 칸을 견준 답('주간 인구가 상주인구보다 … 많습니다 (3.48배)')도 몇 배를 담았다
    times = "times" in (r.get("parts_op") or {})
    if (
        res
        and res.get("status") == "ok"
        and not res.get("clarification")
        and (r.get("kind") == "ratio" or times)
    ):
        res.setdefault("trace", {})
        r.setdefault("notes", []).append("분자와 분모를 한 통계표에서 계산했습니다")
        return res
    return None
