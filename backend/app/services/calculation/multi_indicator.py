import asyncio
import json
import logging
import re
from collections import Counter

from starlette.concurrency import run_in_threadpool

from app.agent import plan
from app.services import qa
from app.services.calculation import cross_indicator
from app.services.language.josa import josa, ro
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator

logger = logging.getLogger(__name__)

MAX_TARGETS = 3
INTERSECT_TOP = 5
KINDS = ("value", "trend", "compare", "rank", "composition")
REGION_FILTER = re.compile(
    r"(시|군|구|도|지역|곳|도시|시도|시군구)\S*\s*(는|은|가|이|를)?\s*(어디|알려|$)|어디"
)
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


TOP_REGION_OF = re.compile(
    r"(가장|제일)\s*(많|높|적|낮|큰|작)\S*\s*(시도|시군구|지역|도시|시|군|구|곳|동네)\S*?\s*의"
)
# 하나를 고르는 말: filter_then_lookup 은 거르는 지표 1위(또는 꼴찌) 지역 하나를 고른다
PICK_ONE = re.compile(r"가장|제일|최고|최저|최대|최소|1\s*위|꼴찌")


def _ok(res: dict | None) -> bool:
    return bool(
        res and res.get("status") == "ok" and not res.get("clarification") and res.get("result")
    )


def says_age(text: str) -> bool:
    from app.services.language import agegroup

    return bool(qa.extract_ages(text) or agegroup.resolve(text))


def without_unsaid_age(parsed: dict, phrase: str) -> dict:
    if says_age(phrase) or not (parsed.get("ages") or parsed.get("age_group")):
        return parsed
    return {**parsed, "ages": None, "age_group": None, "age_note": None}


def target_parsed(parsed: dict, target: dict, kind: str | None = None) -> dict:
    span = target.get("span") or target.get("question") or ""
    # 계획의 dict(사전 지표 이름)가 있으면 그것으로. "젊은 사람 대비 노인 부담"처럼 구절로는
    # 사전에 못 잇지만 계획이 search를 '노년부양비'로 쓴 경우
    name = target.get("dict") or indicators.canonical_name(span)
    operand_year = target.get("operand_year")
    if not name and operand_year:
        name = plan.dict_name(plan._bare_span(span))
    if (
        not name
        and not target.get("span")
        and indicators.spec(parsed.get("indicator") or "")
        and parsed.get("grounded") is not False
        and not parsed.get("unsupported")
    ):
        # 지표가 하나인 질문은 지표 구절(span)이 없어 질문 전체가 이름이 된다. 그 지표는 질문
        # 이해가 읽은 사전 지표다 ('고령인구 비율이 전국보다 높은 시도는?' → 고령인구 비율).
        # 질문 이해가 근거 없다고 본 사전 지표('3인가구 인구'의 총인구)는 쓰지 않는다
        name = parsed["indicator"]
    name = name or span
    q = {
        **parsed,
        "indicator": name,
        "term": span,
        "indicators": None,
        "cross": None,
        "dynamic_spec": None,
        "grounded": None,
        # 질문 전체 해석이 '지원하지 않는 지표'로 끝났어도(unsupported) 이 지표는 따로 본다: 그대로
        # 두면 qa._compute 가 사전 지표(총인구)를 무시하고 unknown_indicator 를 낸다
        "unsupported": None,
    }
    if target.get("unsaid_age"):
        q.update(ages=None, age_group=None, age_note=None)
    k = kind or parsed.get("type")
    if k == "compare" and len(parsed.get("regions") or []) <= 1:
        k = "value"
    q["type"] = k if k in KINDS else "value"
    if operand_year:
        q.update(
            year=operand_year,
            start_year=None,
            end_year=None,
            pairs=None,
            time_refs=None,
            asked={**(q.get("asked") or {}), "latest": False},
        )
    return q


async def _one(question: str, parsed: dict, found: dict, target: dict, kind: str | None = None):
    sub: dict = {"dynamic": []}
    p = target_parsed(parsed, target, kind)
    asked = target.get("question") or question
    try:
        if indicators.spec(p["indicator"]) is not None:
            sub["by"] = "dictionary"
            res = await qa.answer(p, sub, asked)
        else:
            sub["by"] = "dynamic"
            res = await dynamic_indicator.cached_answer(asked, p, sub)
            if res is None:
                res = await dynamic_indicator._compute_target(
                    asked, p, found, target, sub, multi=True
                )
    except Exception:
        logger.exception("지표 하나 계산 실패: %s", target.get("span"))
        res = None
    return res, sub


async def _all(question, parsed, found, targets, kind=None):
    targets = _told_apart(question, targets)
    return await asyncio.gather(*(_one(question, parsed, found, t, kind) for t in targets))


def _told_apart(question: str, targets: list[dict]) -> list[dict]:
    """계획이 지표 여럿을 같은 검색 문장으로 바꿔 쓰면('서울 반려동물 양육 가구 현황' 둘) 그
    문장으로는 지표를 가르지 못해 같은 칸을 계산한다. 그 지표들은 질문에서 그 지표를 말한 부분
    ('강아지 키우는 집')으로 계산한다"""
    said = Counter(t.get("question") for t in targets)
    return [
        {
            **t,
            "question": qa.measure_question(question, t["span"]),
            "candidates": _own_tables_first(t),
        }
        if t.get("span") and said[t.get("question")] > 1
        else t
        for t in targets
    ]


def _own_tables_first(target: dict) -> list[dict]:
    """같은 검색 문장으로 찾아 지표마다 후보가 같으면, 제목에 그 지표 이름(동의어 포함)이 있는
    표를 앞에 둔다 ('외국인 신부' → '외국인 아내의 국적별 혼인', '외국인 신랑' → '외국인 남편의 …').
    그러지 않으면 두 지표가 같은 1위 표의 같은 칸으로 계산된다"""
    cands = list(target.get("candidates") or [])
    span = target.get("span") or ""
    return sorted(
        cands, key=lambda c: not dynamic_indicator.term_in_title(span, c.get("tbl_nm") or "")
    )


def _span(target: dict) -> str:
    return target.get("span") or target.get("question") or "그 지표"


def _record(trace: dict, targets: list[dict], outcomes) -> None:
    trace["multi"]["targets"] = [
        {"span": _span(t), "by": sub.get("by"), "status": (res or {}).get("status")}
        for t, (res, sub) in zip(targets, outcomes, strict=True)
    ]
    for _, (_, sub) in zip(targets, outcomes, strict=True):
        trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])


def _missed_note(target: dict) -> str:
    if message := target.get("failure_message"):
        return f"{_span(target)} 항목은 {message}"
    cands = target.get("candidates") or []
    where = f" ('{cands[0].get('tbl_nm')}' 표에서 확인할 수 있습니다)" if cands else ""
    return f"{josa(_span(target), '은는')} 통계표에서 바로 계산하지 못했습니다{where}"


def _response(parsed: dict, result: dict, trace: dict, notes=(), names=()):
    lines = [f"{qa.summary(result)}\n\n{qa.render(result)}".strip()]
    lines += [f"※ {n}" for n in notes if n]
    answered = {**parsed, "indicators": list(names) or parsed.get("indicators")}
    if result.get("status") == "ok" and answered.get("type") not in KINDS:
        # 질문 이해가 값 질문으로 읽지 못했어도(other) 지표마다 값을 답했다: 이어 묻는 말
        # ('서울은?')이 이 조건을 바꿔 다시 계산할 수 있게 값 질문으로 남긴다
        answered["type"] = "value"
    return {
        "status": result.get("status"),
        "answer": "\n".join(lines),
        "parsed": answered,
        "result": result,
        "sources": qa.sources(result),
        "trace": trace,
    }


def _cell_key(result: dict) -> str | None:
    cell = result.get("source_cell")
    return json.dumps(cell, ensure_ascii=False, sort_keys=True, default=str) if cell else None


def _distinct_cells(ok: list, failed: list) -> tuple[list, list]:
    """서로 다른 지표가 같은 칸으로 계산됐으면 뒤의 것은 그 지표의 조건을 놓친 계산이다.
    같은 값을 두 지표의 답으로 내지 않고 계산하지 못한 지표로 둔다"""
    seen: dict[str, str] = {}
    kept, same = [], []
    for t, r in ok:
        key = _cell_key(r.get("result") or {})
        if key and key in seen:
            message = f"'{seen[key]}' 항목과 같은 칸으로 계산돼 따로 구하지 못했습니다"
            same.append({**t, "failure_message": message})
            continue
        if key:
            seen[key] = _span(t)
        kept.append((t, r))
    return kept, [*failed, *same]


def _side_by_side(parsed, ok, failed, trace, notes=()):
    ok, failed = _distinct_cells(ok, failed)
    parts = [r["result"] for _, r in ok]
    first = parts[0]
    result = {
        **{k: first[k] for k in ("source", "basis", "tbl_id", "url") if k in first},
        "status": "ok",
        "split": parts,
        "split_by": "indicator",
    }
    if len(parts) == 1:
        result = parts[0]
    if failed:
        # 계산하지 못해 답 끝에 밝힌 지표: 판정이 그 지표가 빠졌다고 걸고 다시 계산도 못 하면
        # 밝힌 답을 그대로 낸다 (ask_session._loop_end)
        result = {**result, "missed": [_span(t) for t in failed]}
    notes = [*notes, *(_missed_note(t) for t in failed)]
    # 지표마다의 조건은 이번에 계산한 답에서만 남긴다: 넘겨받은 parsed 에 남은 것은 앞 턴의
    # 조건일 수 있어 새로 계산한 표 조건을 덮는다
    parsed = {k: v for k, v in parsed.items() if k != "measure_conditions"}
    if len(parts) > 1:
        # 비교 한 줄("A가 B보다 N명 많습니다") · 기준 차이 안내를 결과에도 남긴다: 답 판정은 결과만
        # 보므로 답 글에만 있으면 "비교해야 함"으로 막는다
        result["notes"] = [n for n in notes if n]
        # 지표마다 계산한 조건(표 · 칸)을 남긴다: 이어 묻는 말('서울은?')이 지표마다 다시 계산한다.
        # 표에서 계산한 지표가 하나라도 섞이면 남긴다 (표 지표는 이름만으로 다시 찾지 못한다)
        measures = {_span(t): r["parsed"] for t, r in ok if r.get("parsed")}
        if any(m.get("dynamic_spec") for m in measures.values()):
            parsed["measure_conditions"] = measures
    return _response(parsed, result, trace, notes, [_span(t) for t, _ in ok])


def side_by_side(
    question: str,
    parsed: dict,
    answers: list[tuple[str, dict]],
    trace: dict,
    *,
    allow_partial=False,
):
    ok, failed = [], []
    for span, res in answers:
        if _ok(res):
            ok.append(({"span": span}, res))
        elif allow_partial:
            tables = (res or {}).get("tables") or {}
            failed.append(
                {
                    "span": span,
                    "candidates": tables.get("recommendations") or [],
                    "failure_message": res.get("answer")
                    if res.get("status") == "rate_limited"
                    else None,
                }
            )
    if not ok or (len(ok) < 2 and not allow_partial):
        return None

    def place(item):
        at = question.replace(" ", "").find(item[0]["span"].replace(" ", ""))
        return at if at >= 0 else len(question)

    ok.sort(key=place)
    trace["multi"] = {"op": "none", "targets": [{"span": t["span"]} for t, _ in ok]}
    return _side_by_side(parsed, ok, failed, trace)


def _value(res: dict) -> dict | None:
    r = (res or {}).get("result") or {}
    return r if "value" in r and r.get("value") is not None else None


# 값을 나란히 놓거나 서로 계산하는 합치기 (시점을 먼저 맞춘다)
ALIGN_OPS = ("none", "compare", "diff", "ratio", "sum", "which_larger")


def common_year(question: str, parsed: dict, ok) -> int | None:
    if any(parsed.get(k) for k in ("year", "start_year", "end_year")) or qa._says_year(question):
        return None
    rows = [_value(r) for _, r in ok]
    if len(rows) < 2 or not all(rows) or not all(r.get("year") for r in rows):
        return None
    if len({(r["year"], r.get("as_of")) for r in rows}) <= 1:
        return None
    year = min(r["year"] for r in rows)
    if any(r.get("as_of") for r in rows):
        year = min(year, indicators._data_years()[1])
    return year


async def _aligned(question: str, parsed: dict, found: dict, ok, year: int):
    asked = {**(parsed.get("asked") or {}), "latest": False}
    targets = [
        {**t, "conditions": {**(t.get("conditions") or {}), "year": year, "year_end": None}}
        for t, _ in ok
    ]
    outcomes = await _all(question, {**parsed, "year": year, "asked": asked}, found, targets)
    redo = [(t, r) for (t, _), (r, _) in zip(ok, outcomes, strict=True)]
    for _, r in redo:
        row = _value(r) if _ok(r) else None
        if not row or row.get("year") != year or row.get("as_of"):
            return None
    return redo


def _basis_gap(ok) -> str | None:
    for i, (ta, ra) in enumerate(ok):
        for tb, rb in ok[i + 1 :]:
            gap = cross_indicator.basis_gap(ra["result"], rb["result"], _span(ta), _span(tb))
            if gap:
                return gap
    return None


def _larger(ok) -> dict | None:
    """which_larger: 두 값 중 큰 쪽 · 차이 · 몇 배 (단위 · 연도가 같을 때만)"""
    if len(ok) != 2:
        return None
    (ta, ra), (tb, rb) = ok
    a, b = _value(ra), _value(rb)
    if not a or not b or a.get("unit") != b.get("unit") or a.get("year") != b.get("year"):
        return None
    if a["value"] == b["value"]:
        line = f"{josa(_span(ta), '과와')} {josa(_span(tb), '이가')} 같습니다"
        return {"larger": None, "gap": 0, "line": line}
    (big, hi), (small, lo) = ((ta, a), (tb, b)) if a["value"] > b["value"] else ((tb, b), (ta, a))
    gap = hi["value"] - lo["value"]
    gap_text = f"{gap:,}" if float(gap).is_integer() else f"{round(gap, 2):,}"
    ratio = round(hi["value"] / lo["value"], 2) if lo["value"] else None
    times = f", {ratio}배" if ratio else ""
    return {
        "larger": _span(big),
        "smaller": _span(small),
        "gap": gap,
        "ratio": ratio,
        "line": f"{josa(_span(big), '이가')} {_span(small)}보다 많습니다 "
        f"(차이 {gap_text}{hi.get('unit') or ''}{times})",
    }


def _compare_line(ok) -> str | None:
    if len(ok) != 2:
        return None
    (ta, ra), (tb, rb) = ok
    a, b = _value(ra), _value(rb)
    if not a or not b or a.get("unit") != b.get("unit") or a.get("year") != b.get("year"):
        return None
    gap = a["value"] - b["value"]
    more, less = (_span(ta), _span(tb)) if gap >= 0 else (_span(tb), _span(ta))
    gap = abs(gap)
    text = f"{gap:,}" if float(gap).is_integer() else f"{round(gap, 2):,}"
    return f"{josa(more, '이가')} {less}보다 {text}{a.get('unit') or ''} 많습니다"


def ratio_order(question: str, ta: dict, tb: dict, combine: dict) -> tuple[bool, str]:
    x = cross_indicator
    text = indicators._norm(question)
    sa, sb = indicators._norm(_span(ta)), indicators._norm(_span(tb))
    ia, ib = text.find(sa), text.find(sb)
    if sa and sb and sa != sb and ia >= 0 and ib >= 0:
        (first, f_end), (second, s_start, s_end) = (
            ((ta, ia + len(sa)), (tb, ib, ib + len(sb)))
            if ia < ib
            else ((tb, ib + len(sb)), (ta, ia, ia + len(sa)))
        )
        if s_start >= f_end:
            between, after = text[f_end:s_start], text[s_end:]
            if x.SUBJECT.match(between) and x.TIMES_AFTER.match(after):
                return first is ta, "rule"
            if (
                x.PER.match(between)
                or x.VERSUS.match(between)
                or (x.WITHIN.match(between) and x.RATE_AFTER.match(after))
            ):
                return second is ta, "rule"
    num, den = (combine or {}).get("num"), (combine or {}).get("den")
    spans = {_span(ta), _span(tb)}
    if num and den and num != den and {num, den} == spans:
        return num == _span(ta), "plan"
    return False, "default"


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
    n, d = _span(tn), _span(td)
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
    a, b = _value(ra), _value(rb)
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
        c = cross_indicator.Cross(_span(ta), _span(tb), 1, "diff")
        num, den = a, b
    else:
        units = cross_indicator.COUNT_UNITS
        if a.get("unit") not in units or b.get("unit") not in units:
            return None
        a_is_num, by = ratio_order(question, ta, tb, combine or {})
        trace.setdefault("multi", {})["ratio_by"] = by
        (tn, num), (td, den) = ((ta, a), (tb, b)) if a_is_num else ((tb, b), (ta, a))
        scale = 100 if asks_rate(question) else 1
        cell = num.get("source_cell")
        if scale == 100 and cell and cell == den.get("source_cell") and _span(tn) != _span(td):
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
        result["indicator"] = rate_title(_span(tn))
        result["formula_inline"] = c.formula
    if op == "ratio" and (note := event_ratio_note(c.num, c.den, num, den)):
        # 건 ÷ 건이면 이름을 바꾸지 않았어도 늘 붙인다 (11/30 세진: 지연님 방식 + 항상)
        result["notes"] = [note, *(result.get("notes") or [])]
    return _response(parsed, result, trace, names=[c.num, c.den])


async def _filter_then_lookup(question, parsed, found, targets, trace) -> dict | None:
    flt = next((t for t in targets if t.get("role") == "filter"), targets[0])
    rest = [t for t in targets if t is not flt]
    low = bool(re.search(r"(가장|제일)\s*(적|낮|작)", question))
    asked = {**parsed, "top": 1, "regions": [], "ascending": low}
    ((res_f, sub_f),) = await _all(question, asked, found, [flt], "rank")
    trace["multi"]["targets"] = [{"span": _span(flt), "by": sub_f.get("by"), "role": "filter"}]
    ranking = ((res_f or {}).get("result") or {}).get("ranking") or []
    if not _ok(res_f) or not ranking:
        return None
    region = ranking[0]["region"]
    outcomes = await _all(question, {**parsed, "regions": [region]}, found, rest, "value")
    _record_more(trace, rest, outcomes)
    ok = [(t, r) for t, (r, _) in zip(rest, outcomes, strict=True) if _ok(r)]
    failed = [t for t, (r, _) in zip(rest, outcomes, strict=True) if not _ok(r)]
    lead = (
        f"{josa(_span(flt), '이가')} 가장 {'낮은' if low else '높은'} 지역은 {region}입니다. "
        "그 지역의 값을 계산했습니다"
    )
    if not ok:
        return _response(parsed, res_f["result"], trace, [lead, *map(_missed_note, failed)])
    return _side_by_side(parsed, [(flt, res_f), *ok], failed, trace, [lead])


def _record_more(trace: dict, targets, outcomes) -> None:
    trace["multi"].setdefault("targets", [])
    trace["multi"]["targets"] += [
        {"span": _span(t), "by": sub.get("by"), "status": (res or {}).get("status")}
        for t, (res, sub) in zip(targets, outcomes, strict=True)
    ]


def _dictionary_value(res: dict) -> bool:
    result = res.get("result") or {}
    return _ok(res) and indicators.spec(str(result.get("indicator") or "")) is not None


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
    if not all(_dictionary_value(res) for _, res in answers):
        return None
    done = side_by_side(question, parsed, answers, trace)
    if done is None:
        return None
    done["answer"] = f"{no_joint_lead(names)}\n\n{done['answer']}"
    done["result"] = {**done["result"], "no_joint_each": True}
    return done


async def _intersect(question, parsed, found, targets, trace) -> dict | None:
    names = [_span(t) for t in targets]
    if not REGION_FILTER.search(question) and parsed.get("type") != "rank":
        # 일부 자연어 질문은 조건을 지표 두 개로 잘못 분해한다. 같은 표에 두 분류 축이
        # 함께 있으면 원 질문 전체를 그 표에서 계산해 본 뒤에만 "공동 집계 표 없음"으로 끝낸다.
        if candidates := joint_candidates(found.get("handoff") or {}, targets):
            if result := await _one_table_intersection(question, parsed, found, candidates, trace):
                return result
        outcomes = await _all(question, parsed, found, targets)
        _record(trace, targets, outcomes)
        answers = [(_span(t), r) for t, (r, _) in zip(targets, outcomes, strict=True)]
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
    top = parsed.get("top") or INTERSECT_TOP
    outcomes = await _all(question, {**parsed, "top": None, "regions": []}, found, targets, "rank")
    _record(trace, targets, outcomes)
    if not all(_ok(r) for r, _ in outcomes):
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
    out = _response(parsed, result, trace, names=names)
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
        logger.exception("한 표에서 교집합 조건 계산 실패")
        result = None
    trace["multi"]["joint_table"] = {
        "tables": [c.get("tbl_id") for c in candidates],
        "status": (result or {}).get("status"),
    }
    trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])
    return result if _ok(result) else None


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
        logger.exception("한 표 비율 계산 실패")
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


SEX_WORD = re.compile(r"남녀|남자|여자|남성|여성|[()\s]|의(?=\s|$)")


def same_but_sex(question: str, targets: list[dict]) -> bool:
    """한 통계를 남녀로만 나눈 두 지표인가 ('기대수명의 남녀 차이')"""
    names = {SEX_WORD.sub("", _span(t)) for t in targets}
    return len(targets) == 2 and len(names) == 1 and bool(qa.SEX_SPLIT.search(question))


async def _both_sexes(question: str, parsed: dict, found: dict, targets: list[dict], trace: dict):
    """남녀를 한 표의 남 · 여 칸으로 견준다. 지표 둘로 나눠 빼면 무엇에서 무엇을 뺐는지 이름으로
    알 수 없다"""
    seen: set = set()
    cands = [c for t in targets for c in t.get("candidates") or []]
    cands = [c for c in cands if not (c.get("tbl_id") in seen or seen.add(c.get("tbl_id")))]
    target = {"span": question, "question": question, "conditions": {}, "candidates": cands}
    sub: dict = {"dynamic": []}
    try:
        res = await dynamic_indicator._compute_target(question, parsed, found, target, sub)
    except Exception:
        logger.exception("남녀 비교 계산 실패")
        res = None
    trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])
    if not _ok(res) or not res["result"].get("parts_op"):
        return None
    trace["multi"]["by_sex"] = True
    res.setdefault("trace", {})
    return res


async def answer(question: str, parsed: dict, found: dict, trace: dict) -> dict | None:
    h = found["handoff"]
    op = (h.get("combine") or {}).get("op") or "none"
    targets = [t for t in h.get("targets") or [] if (t.get("scope") or "in") == "in"]
    targets = targets[:MAX_TARGETS]
    trace["multi"] = {"op": op, "targets": []}
    if not targets:
        return None
    if op in ("intersect", "rank", "none") and len(targets) >= 2 and TOP_REGION_OF.search(question):
        op = trace["multi"]["op"] = "filter_then_lookup"
    if op == "filter_then_lookup" and not PICK_ONE.search(question):
        # 거르는 지표 1위 지역의 값을 내는 계산인데 질문에 '가장 · 제일' 같은 고르는 말이 없다.
        # 계획이 대상의 조건('…가 함께 사는 가구의')을 거르는 지표로 나눈 것이라, 하면 질문한
        # 지역을 버리고 다른 지역 순위로 답한다: 이 계산을 하지 않는다
        trace["multi"]["skip"] = "고르는 말이 없는 filter_then_lookup"
        return None
    if op == "filter_then_lookup" and len(targets) >= 2:
        return await _filter_then_lookup(question, parsed, found, targets, trace)
    if op == "intersect" and len(targets) >= 2:
        return await _intersect(question, parsed, found, targets, trace)
    if op in ("diff", "compare", "none") and same_but_sex(question, targets):
        if one := await _both_sexes(question, parsed, found, targets, trace):
            return one
    operand_years = plan.explicit_operand_years(question, [_span(t) for t in targets], op)
    if operand_years:
        targets = [{**t, "operand_year": y} for t, y in zip(targets, operand_years, strict=True)]
    if op == "ratio":
        targets = [{**t, "unsaid_age": not says_age(_span(t))} for t in targets]
        if not operand_years and (joint := joint_candidates(h, targets)):
            # 분자 · 분모가 한 표에 다 있으면 그 표에서 원래 질문 그대로 분자 ÷ 분모:
            # 지표마다 다시 쓴 문장("시도별 1인 가구")에는 '비율'이 없고, 질문 전체 1위 표는
            # 지표별 후보에 없을 수 있다 ("전체 가구 중 혼자 사는 집 비율")
            if one := await _one_table_ratio(question, parsed, found, joint, trace):
                return one
    request = parsed
    if operand_years and not qa.months_asked(question):
        request = {**parsed, "months": None, "months_each": None, "dated_months": None}
    outcomes = await _all(question, request, found, targets, "value" if operand_years else None)
    _record(trace, targets, outcomes)
    ok = [(t, r) for t, (r, _) in zip(targets, outcomes, strict=True) if _ok(r)]
    failed = [t for t, (r, _) in zip(targets, outcomes, strict=True) if not _ok(r)]
    if not ok:
        return None
    notes = []
    if op in ALIGN_OPS and (year := await run_in_threadpool(common_year, question, parsed, ok)):
        if redo := await _aligned(question, parsed, found, ok, year):
            ok = redo
            notes.append(f"지표마다 가장 최근 자료의 시점이 달라 모두 있는 {year}년으로 맞췄습니다")
        trace["multi"]["aligned"] = {"year": year, "done": bool(redo)}
    gap = None
    if op in ("compare", "diff"):
        if gap := await run_in_threadpool(_basis_gap, ok):
            notes.append(gap)
    if op in ("diff", "ratio") and len(ok) == 2 and not failed and not gap:
        if combined := await run_in_threadpool(
            _two, op, question, parsed, ok, trace, h.get("combine")
        ):
            return combined
        if trace["multi"].get("ratio_skip"):
            return None  # 분자가 조건을 잃었다: 같은 값 둘을 나란히 보여 주지 않는다
        notes.append("두 값의 단위나 기준이 달라 직접 계산하지 않고 나란히 보여 드립니다")
    if op == "sum" and not failed and not gap:
        # 더하기 (재계획): 같은 시점 · 같은 단위의 건수만. 사전 경로의 합계와 같은 모양
        # (members 가 있어 답 판정 요약에 "합계 — A, B를 더한 값"으로 보인다)
        rows = [r["result"] for _, r in ok]
        if operand_years and tuple(r.get("year") for r in rows) == operand_years:
            pairs = [[r.get("region"), y] for r, y in zip(rows, operand_years, strict=True)]
            total = qa._sum_pairs(pairs, rows, parsed.get("indicator"))
        else:
            total = qa._sum_indicators(rows) if not operand_years else None
        if total:
            return _response(parsed, total, trace, notes, [_span(t) for t, _ in ok])
        notes.append("두 값의 단위나 기준이 달라 더하지 않고 나란히 보여 드립니다")
    verdict = None
    if op in ("compare", "which_larger") and not gap and (line := _compare_line(ok)):
        notes.append(line)
        # (12/01) compare 도 큰 쪽 · 차이 · 몇 배를 첫 줄에 낸다: 두 값을 나란히만 적고 차이는
        # 끝의 ※ 줄에, 몇 배는 없던 답이 '어느 쪽이 더 많아'에 대한 답으로 읽히지 않았다
        verdict = _larger(ok)
    out = _side_by_side(parsed, ok, failed, trace, notes)
    if verdict:
        # 큰 쪽 판정: 결과에 남겨 답 판정이 "비교해야 함"으로 보지 않게 하고, 답 첫 줄로 올린다
        out["result"]["verdict"] = verdict
        out["answer"] = f"{verdict['line']}\n{out['answer']}"
    if gap:
        out["result"]["basis_gap"] = gap
    return out
