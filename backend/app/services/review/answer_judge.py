"""답 판정: 답이 나간 뒤 Gemma 1회가 그 답이 질문에 맞는지 본다 (ANSWER_JUDGE=true, 기본 끔)

틀린 답의 대부분은 '답했지만 틀린' 것이라 성공한 답도 판정한다.
사전 지표로 답한 것과 통계표에서 바로 계산한 것 모두.

이 모듈은 판정만 한다 (다시 시도는 ask_session._judged):
  describe   판정에 보여 줄 답 요약 (지표 · 통계표 · 계산 · 지역 · 형태 · 기간). 숫자는 넣지 않는다
  time_read  코드가 질문의 시점 표현을 어떻게 읽었는지 (qa 의 time_refs)
  verdict    Gemma 에 물어 {"reason", "missing", "verdict": ok / retry / refuse}. 실패하면 None

Gemma 주소(GEMMA_BASE_URL)가 없으면 판정하지 않는다: HCX-007 은 틀린 답을 거의 다 통과시킨다
(app/prompts/answer_judge.py). 판정이 실패해도 답은 그대로 나간다.
"""

import logging
import time
from datetime import date
from typing import Any

from app.core.config import get_settings
from app.prompts.answer_judge import REASONS, SYSTEM
from app.services.llm import llm_calls, llm_json, search_llm
from app.services.presentation import figure
from app.services.retrieval import slots
from app.services.review import substitute

logger = logging.getLogger(__name__)

MODEL = "HCX-007"  # GemmaClient 는 GEMMA_MODEL 로 바꿔 보낸다
MAX_TOKENS = 200
MAX_PARTS = 4  # 여러 값으로 나눠 답한 경우 요약에 넣는 수
MAX_STAGE_ROWS = 20
VERDICTS = ("ok", "retry", "refuse")
SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string", "enum": REASONS},
        "missing": {"type": "string"},
        "verdict": {"type": "string", "enum": list(VERDICTS)},
    },
    "required": ["reason", "missing", "verdict"],
}


def enabled() -> bool:
    settings = get_settings()
    return settings.answer_judge and bool(settings.gemma_base_url.strip())


def leaves(result: dict[str, Any]) -> list[dict[str, Any]]:
    """여러 값으로 나눠 답한 결과(split)의 낱개 결과들. 나누지 않았으면 그 결과 하나"""
    if result.get("split"):
        return [x for part in result["split"] for x in leaves(part)]
    return [result]


def _count_unit(p: dict[str, Any]) -> str | None:
    """구성 답이 비중과 함께 보인 수의 단위 ('807,478명 (8.68%)'). 비중만 있으면 None"""
    parts = p.get("parts") or []
    if p.get("unit") != "%" or not parts or any(x.get("count") is None for x in parts):
        return None
    return p.get("count_unit") or "명"


def _shape(p: dict[str, Any], top: int | None) -> list[str]:
    """답의 형태(와 기간). 무엇을 주는지 적어야 판정이 '변화를 물었는데 값만 줬다'고 보지 않는다"""
    from app.services import qa

    notes = [str(n) for n in p.get("notes") or []]
    if meaning := qa.meaning_text(p):
        return [f"형태: 지표의 뜻을 설명하고 최근 값을 함께 보임 — {meaning}"]
    if f := p.get("filtered"):
        # 복합 질문의 조건 걸러내기 결과: 순위로 읽혀 "하나를 물었는데 N곳" · "걸러야 하는데 순위"로
        # 막히지 않게
        from app.services.qa import cond_before

        cond = cond_before(str(f.get("cond")))
        return [
            f"형태: 조건 걸러내기 — {cond} {p.get('level') or ''} 전부 "
            f"({f.get('count')}곳, 전체 {f.get('total')}곳 중). 순위가 아님"
        ]
    if (picked := p.get("listed")) and p.get("ranking"):
        # 복합 질문에서 앞 단계가 고른 지역들의 값 ('상위 시군구가 속한 시도의 합계출산율')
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
        # 낮은 순 순위의 앞 N곳은 하위 N곳이다. '상위'로 적으면 판정이 "하위를 물었는데 상위를
        # 답함"으로 막는다
        end = "하위" if "낮은" in order else "상위"
        total = p.get("total_regions")
        line = (
            f"형태: {p.get('level') or ''} 순위 ({order}), "
            f"전체 {total}곳 중 {end} {shown}곳을 답함 (위에서부터 {names})"
        )
        if total and shown >= total:
            # 모든 지역의 값을 정렬해 보인 답 ('시도별 고령인구 비율'): '순위'로만 적으면 판정이
            # "비율 값을 물었으나 순위 형태로 답함"으로 막는다
            line = (
                f"형태: {p.get('level') or ''}별 값 전부 — {total}곳 모두의 값을 {order}으로 "
                f"정렬해 보임 (지역마다 값을 답함, 위에서부터 {names})"
            )
        if len(tied) > 1:
            # 값이 같아 공동 1위인 지역들: "하나를 물었는데 둘을 답함"으로 막지 않게
            line += f" — 1위 {len(tied)}곳은 값이 같은 공동 1위"
        if (start := p.get("change_from")) and p.get("year"):
            # 변화량 순위 (qa._rank_by_change): '연도: 2025년'만 보이면 판정이 "최근 5년을 물었으나
            # 한 해 기준으로 답함"으로 막는다. 두 해의 차이로 매긴 순위라는 것을 적는다 (11/30)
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
        # 처음 해와 끝 해의 값 · 그 사이 변화량이 답에 있다는 것을 적는다: '1970년이랑 1980년
        # 비교'를 "두 시점이 아니라 전체 기간으로 읽음"으로 막지 않게 (11/30)
        return [
            f"형태: {years[0]}년 값과 {years[-1]}년 값, 그 사이 변화량{rate} "
            "(사이 연도의 값도 함께 보임)",
            f"기간: {years[0]}~{years[-1]}년 ({len(years)}개 연도){this_year}",
            *(f"지역: {n}" for n in notes if n.endswith(MERGED_NOTES)),
            *_apart(p),
        ]
    if p.get("values") and p.get("highest"):
        values = p["values"] if isinstance(p["values"], list) else []
        # 지역을 다 적는다: 일부만 보이면 판정이 빠진 지역이 있다고 막는다
        names = [str(v.get("region")) for v in values]
        if len(names) > 12:
            names = [*names[:8], f"외 {len(names) - 8}곳 (전체 {len(names)}곳)"]
        regions = ", ".join(names)
        ratio = " + 몇 배" if p.get("ratio") else ""
        line = f"형태: 지역 비교 ({regions}): 값마다 + 차이{ratio}"
        if merged := [n for n in notes if n.endswith(MERGED_NOTES)]:
            # 묶음을 한 덩어리로 계산해 견줬다는 것을 적는다 (qa.grouped)
            line += " — " + " / ".join(merged)
        return [line, *_apart(p)]
    if done := p.get("parts_op"):
        return _parts_shape(done)
    if parts := p.get("parts"):
        # 구성비 (indicators.composition · lookup.composition): 항목마다 비중을 냈다. 이 칸이 없으면
        # '형태: 값 하나'로 보여 판정이 "구성비를 물었으나 값 하나로 답함"으로 막는다
        more = f" 외 {len(parts) - 8}개" if len(parts) > 8 else ""
        if p.get("unit") == "명":
            # 연령대별 인구: 비중만 적으면 판정이 "수를 물었는데 %로 답함"으로 막는다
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
        # 값이 큰 순으로 보여 준다: 분류 순위("어느 나라 사람이 제일 많아")의 답은 categories 에
        # 모든 구분이 표 순서대로 들어 있어, 앞 다섯 개만 보이면 판정이 순위를 못 뽑았다고 봤다
        with_value = [c for c in cats if isinstance(c.get("value"), (int, float))]
        ordered = sorted(with_value, key=lambda c: c["value"], reverse=True) or list(cats)
        if top:
            # 답한 만큼만 적는다 (판정이 수를 센다: 다섯 개를 적으면 "3위까지인데 5개"로 막는다)
            shown = ", ".join(str(c.get("label")) for c in ordered[:top])
            return [
                f"형태: 구분별 순위 (값이 큰 순), {len(cats)}개 중 상위 {top}개를 답함 ({shown})"
            ]
        labels = ", ".join(str(c.get("label")) for c in ordered[:5])
        return [f"형태: 구분별 값, 값이 큰 순으로 ({labels})"]
    if members := p.get("members"):
        # 여러 지역 · 여러 지표를 더한 값 (qa._sum_regions · _sum_indicators). "지역: A + B"만
        # 보이면 판정이 "더해야 함"이라고 막는다: 더했다는 것을 말로 적는다
        if p.get("months"):
            # 달 묶음 합 (lookup.month_sum): 달 이름을 넷만 적으면 판정이 "1~4월만 더함"으로 봤다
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


# 묶어 부른 지역을 한 덩어리로 계산했다는 안내의 끝 (qa.grouped)
MERGED_NOTES = ("의 합계", "합쳐 한 지역처럼 계산한 값")


def _apart(p: dict[str, Any]) -> list[str]:
    """지역끼리 합칠 수 없는 지표를 묶음으로 물어 지역마다 답했다"""
    if not (why := p.get("apart")):
        return []
    return [f"참고: {why} 묶음 하나의 값이 없어 지역마다 답한 것이 맞는 답 (계산 누락 아님)"]


def _parts_shape(done: dict[str, Any]) -> list[str]:
    """표 경로의 구분 계산(dynamic_indicator.parts_answer): 합 · 두 구분 비교 · 구분별 순위"""
    years = done.get("years")
    period = [f"기간: {years[0]}~{years[1]}년의 값을 모두 더함"] if years else []
    if done["op"] == "sum":
        # 값이 없는 칸은 더하지 않았다: 더한 칸만 적고 빠진 칸을 밝힌다 (11/30 S-16 · #291 리뷰)
        names = ", ".join(str(x) for x in done.get("labels") or [])
        line = f"형태: 합계 — {names}를 더한 값"
        if missing := done.get("missing"):
            line += f". {', '.join(str(x) for x in missing)}은(는) 자료가 없어 더하지 않음"
        return [line, *period]
    if done["op"] == "list":
        # 분류를 통째로 물은 답 ('국적별 이혼 통계', 11/30 S-40): 비교 · 순위가 아니다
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
    # 값은 구분마다 그 칸의 수다: 지표 이름('인구')만 보고 전체 합계로 답했다고 읽지 않게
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
        # 성별 '계'가 없는 혼인 · 이혼 표의 한쪽 성별 칸 = 전체 건수. '(성별 남자)' 계산 줄을 그대로
        # 두고 '참고'를 끝에 붙이면 판정이 "남자 값만 사용함"으로 막아 계산 줄 자체를 바꾼다 (11/29)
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
    # 물은 기간이 연간 자료 끝 뒤로 넘는 추이 (qa._period_tail): 그 뒤 해를 무엇으로 채웠는지
    # 적는다. 없으면 '기간: …~(연간 끝)년'만 보여 판정이 "물은 기간보다 짧음"으로 막는다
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
        # 표 경로가 연령 구간 칸을 묶어 더한 답 (dynamic_indicator): 계산 줄에는 안 나온다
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
        # 표 경로가 부부 혼인 · 이혼 표에서 남편 쪽 · 아내 쪽 총계 칸을 함께 고른 답: 판정이
        # "둘 중 하나를 고르거나 합쳐야 함"으로 막지 않게. 둘은 같은 전체 건수다
        one.append("참고: 부부 단위 표라 남편 쪽과 아내 쪽 총계는 같은 전체 건수 (더하지 않음)")
    if figure.is_projection(p):
        # 대표 수치 · 보고서와 같은 규칙 (안내문의 '장래추계' 낱말로 보지 않는다: 총인구 기준
        # 안내가 붙은 실측값이 추계가 된다)
        one.append("참고: 장래추계 통계표의 추계값")
    return " / ".join(one)


# 두 지표 계산의 꼴(cross_indicator.Cross.form) → 요약에 적을 말과 기호. 없으면 나누기
OPERAND_WORDS = {"diff": ("뺀", "−"), "sum": ("더한", "+")}


def _operands_line(p: dict[str, Any]) -> str | None:
    """두 값을 계산한 답이 실제로 쓴 두 값과 그 표 (이미 가져와 계산했다는 것을 보인다).
    계산은 답이 한 그대로 적는다: 차이를 '÷'로 적으면 판정이 맞는 답을 틀린 계산으로 본다"""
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
    """판정에 보여 줄 답 요약. 값이 있는 답이 아니면 None"""
    if not result or result.get("status") != "ok":
        return None
    parts = leaves(result)
    top = (parsed or {}).get("top")
    # 칸을 더한 답(parts_answer)의 '형태: 합계 — …를 더한 값'은 _part 가 결과의 parts_op 로 쓴다
    # (#292 의 합계 블록과 같은 일이라 하나만 둔다)
    lines = [_part(p, top) for p in parts[:MAX_PARTS]]
    # 두 통계표의 값을 나눈 답(cross)은 나뉜 쪽 표도 적는다: 분자 표만 보이면 판정이 "분모를
    # 다른 표에서 가져와야 함"으로 막아, 맞게 계산한 답이 답변 불가로 바뀌었다 (12/03)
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
        # 복합 질문(계산 계획)은 걸러내기 · 변화량 · 순위를 코드가 차례로 계산한 답이다. 마지막
        # 값만 보면 "앞 단계가 빠졌다"고 틀리게 걸므로 계산 순서와 앞 단계 결과를 먼저 보인다
        lines.insert(0, f"계산 순서(코드가 차례로 계산함): {result['steps_text']}")
        for n in [str(x) for x in result.get("notes") or []][:3]:
            lines.insert(1, f"앞 단계 결과: {n}")
    for t in result.get("times") or []:
        # 두 지표의 최신 해가 달라 같은 해로 맞춘 답: 최신 해가 아니어도 시점 오류가 아니다
        lines.insert(0, f"시점: {t} (질문의 '최신'을 두 자료가 함께 있는 해로 맞춤 · 답에 밝힘)")
    for a in result.get("assumed") or []:
        # '많은 편 · 높은 지역들': 기준 숫자가 없는 말을 3곳으로 정하고 답에 밝혔다
        lines.insert(
            0, f"정한 기준: {a} (질문에 숫자 기준이 없음 · 답에 밝힘, 조건 누락 · 임의 해석 아님)"
        )
    ends = {(p["series"][0]["year"], p["series"][-1]["year"]) for p in parts if p.get("series")}
    if (two := (parsed or {}).get("two_points")) and tuple(two) in ends:
        # 이어 묻기가 앞 질문의 two_points 를 물려받아도 실제 추이의 처음 · 끝과 같을 때만 적는다
        # 두 연도 비교 → 그 기간의 추이 (qa._one_region_years): 판정이 "두 시점을 물었는데 N개
        # 연도로 답함"으로 막지 않게, 처음 → 끝 변화량이 두 시점의 비교라는 것을 적는다 (11/30 S-50)
        lines.append(
            f"형태 설명: {two[0]}년과 {two[1]}년 두 시점을 견준 질문은 그 사이 연도를 함께 보여 "
            f"주는 추이로 답한다. 처음({two[0]}년) → 끝({two[1]}년) 변화량 · 증감률이 두 시점의 "
            "비교다 (기간이 다른 것이 아님)"
        )
    if cc := substitute.common_change(result):
        # 대안 답변 (substitute): 판정이 바꾼 조건을 틀린 것으로 보지 않게
        lines.append(
            f"바꾼 조건: {cc.get('name')} {cc.get('from')} → {cc.get('to')} "
            "(물은 조건의 자료가 없어 바꾸고 답 첫 문장에 밝힘)"
        )
    for gone in result.get("absent_regions") or []:
        # 그 해에 아직 없던 지역(1990년 세종)은 빼고 답하고 답에 밝혔다: 조건 누락으로 보지 않게
        born = f"{gone['born']}년에 생겨 " if gone.get("born") else ""
        lines.append(
            f"자료 없는 지역: {gone.get('region')} — {born}{result.get('year')}년 값이 없어 "
            "그 해에는 비교할 수 없음. 있는 지역 값만 답하고 그 사실과 비교 가능한 해를 답에 밝힘 "
            "(조건 누락 · 형태 오류 아님)"
        )
    for st in result.get("settled") or []:
        # 칸을 정하지 못해 합계 · 첫 후보로 답한 분류: 판정이 어느 칸이어야 하는지 짚을 수 있게
        names = " · ".join(name for _, name in st.get("options") or [])
        lines.append(
            f"정하지 못한 칸: {st.get('dim_name')} — {names} 중 하나 (합계나 첫 후보로 답함)"
        )
    if left := result.get("left_out"):
        # 질문 분해 2단계: 범위 밖 지표는 계산하지 않고 답 끝에 밝혔다. 빠졌다고 보지 않게
        names = ", ".join(f"'{s}'" for s in left)
        lines.append(
            f"함께 물었지만 뺀 지표: {names} (인구 통계 제공 범위 밖이라 빼고 답 끝에 밝힘)"
        )
    if len(parts) > 1:
        lines.insert(0, f"(답을 {_split_how(parts)} 계산해 함께 보여 줌: {len(parts)}개)")
        if v := result.get("verdict"):
            # which_larger (multi_indicator._larger): 어느 쪽이 큰지 판정까지 한 답
            lines.append(f"형태: 두 값 비교 — 큰 쪽 판정 ({v.get('line')})")
        elif (pair := _two_values(parts)) is not None:
            # 남 · 여 · 지역 둘을 따로 계산한 답: 답 문장은 "여성이 N명 더 많습니다"를 붙이지만
            # 결과에는 없어 판정이 "비교해야 함"으로 막는다. 큰 쪽은 코드가 세어 요약에만 적는다
            lines.append(pair)
        if notes := [str(n) for n in result.get("notes") or []]:
            # 지표끼리 비교한 답의 "A가 B보다 N명 많습니다" 같은 줄 (multi_indicator._side_by_side)
            lines.append("함께 적은 것: " + " / ".join(notes[:3]))
    return "\n".join(lines)


def _split_how(parts: list[dict[str, Any]]) -> str:
    """나눠 답한 값들이 무엇으로 나뉘었는가. 남 · 여는 값들에 남과 여가 함께 있을 때만이다: 지표가
    다른 값('출생아 수'와 '개 보유 가구')은 성별 칸이 '계'와 빈 값으로 달라도 남녀로 나눈 것이
    아니다 (남녀로 나눴다고 적으면 판정이 '전체 수로 답해야 함'으로 막는다)"""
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
    """값 두 개를 따로 답한 결과(남 · 여, 지역 둘)의 큰 쪽 · 차이 한 줄. 아니면 None.
    대상(지표)이 같을 때만 비교한다: 단위만 같은 다른 지표('출생아 수랑 외국인주민 수', 둘 다
    명)에 '큰 쪽 · 차이'를 붙이면 판정이 '두 값을 물었는데 비교로 답함 → 형태가 다름'으로 걸어
    다시 계산하고 보고서에 담을 수 없는 답이 됐다 (11/29).
    두 값을 각각 답한 위에 비교를 덧붙인 것이라고 적는다: '두 값 비교'라고만 적으면 판정이 두 값을
    물은 질문('서울 인구와 부산 인구')을 "비교로 답함 → 형태가 다름"으로 막는다"""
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


def time_read(parsed: dict[str, Any] | None, result: dict[str, Any] | None) -> str:
    """코드가 질문의 시점 표현을 읽은 결과 한 줄 ("'작년' → 2025년"). 읽은 것이 없으면 빈 문자열.
    끝을 말하지 않은 기간은 실제로 쓴 마지막 해를 적는다: 올해 월별 값이 있는 통계는 올해까지 세므로
    '2021년부터'라고만 적으면 실제 기간(2022~2026)과 어긋나 보인다"""
    ends = [p["series"][-1]["year"] for p in leaves(result or {}) if p.get("series")]
    last = max(ends) if ends else None
    said = []
    for ref in (parsed or {}).get("time_refs") or []:
        expr = ref.get("expr")
        if ref.get("year"):
            said.append(f"'{expr}' → {ref['year']}년")
        elif ref.get("start") and ref.get("end"):
            said.append(f"'{expr}' → {ref['start']}~{ref['end']}년")
        elif last:
            said.append(f"'{expr}' → 가장 최근 자료({last}년)까지")
        elif ref.get("start"):
            said.append(f"'{expr}' → {ref['start']}년부터 가장 최근 자료까지")
        else:
            said.append(f"'{expr}' → 가장 최근 자료까지")
    return ", ".join(said)


def born_read(parsed: dict[str, Any] | None, result: dict[str, Any] | None) -> str:
    """태어난 해로 말한 사람들을 이 자료의 해에 몇 살로 셌는지 한 줄"""
    born = (parsed or {}).get("born")
    years = {p.get("year") for p in leaves(result or {}) if p.get("year") and not p.get("series")}
    if not born or len(years) != 1:
        return ""
    year = years.pop()
    spans = [tuple(b) for b in born["spans"]]
    said = " · ".join(f"{lo}~{hi}년" if lo != hi else f"{lo}년" for lo, hi in spans)
    ages = " · ".join(slots.age_label(*b) for b in slots.birth_ages(spans, year))
    return f"'{born['expr']}' = {said}에 태어난 사람 = {year}년 말에 {ages} (모두 더한 값)"


def user_text(
    question: str,
    parsed: dict[str, Any] | None,
    result: dict[str, Any] | None,
    today: date | None = None,
    scope: str = "",
) -> str | None:
    """판정에 보내는 글. 요약할 답이 없으면 None. scope 는 table_scope 가 만든 줄"""
    summary = describe(result, parsed)
    if not summary:
        return None
    today = today or date.today()
    # '오늘' 줄에 자료가 어디까지 있는지를 고정 문구로 적지 않는다. 연도를 말하지 않은 질문은
    # 가장 최근 자료(주민등록인구는 올해 월별 값)로 답하므로, "연간 통계는
    # 2025년까지"라고 적으면 올해 월별 값으로 맞게 답한 것을 "기간이 다름"으로 막는다. 대신 답이
    # 실제로 쓴 자료 시점을 답의 안내 문장(notes)에서 그대로 옮긴다
    lines = [
        f"오늘: {today.isoformat()} (올해 {today.year}년)",
        f"질문: {question}",
    ]
    if read := time_read(parsed, result):
        lines.append(f"질문에서 읽은 시점: {read}")
    if born := born_read(parsed, result):
        lines.append(f"질문에서 읽은 연령: {born}")
    if used := data_used(result):
        lines.append(f"실제로 쓴 자료 시점: {used}")
    lines += ["결과: 답함", summary]
    if get_settings().judge_sibling_cells and (cells := total_cell_siblings(result)):
        lines.append(cells)
    if scope:
        lines.append(scope)
    return "\n".join(lines)


MAX_SIBLINGS = 8


def total_cell_siblings(result: dict[str, Any] | None) -> str:
    """표에서 바로 계산한 답이 항목 축의 합계 칸('가구-계')을 골랐을 때, 같은 축의 다른 칸 이름.
    판정은 고른 칸 이름만 보므로 그 칸이 '조건을 걸지 않은 전체'인지, 질문의 조건에 맞는 칸이
    따로 있는지 알 수 없었다. 합계 칸이 아니거나 다른 칸이 없으면 빈 문자열"""
    from app.services.table_binding import dynamic_indicator as di

    said: list[str] = []
    for p in leaves(result or {}):
        cell = p.get("source_cell") or {}
        picked = (cell.get("filters") or {}).get("item_key") or []
        if p.get("method") != "dynamic" or not cell.get("table") or len(picked) != 1:
            continue
        try:
            dims = di.schema(cell["table"])[0]
        except Exception:
            continue
        axis = next((d for d in dims if d.no == 0), None)
        if axis is None or picked[0] not in axis.codes:
            continue
        name = axis.codes[picked[0]]
        others = [n for c, n in axis.codes.items() if c != picked[0]]
        if not di.is_subtotal(name) or len(others) < 2:
            continue
        more = " 등" if len(others) > MAX_SIBLINGS else ""
        line = (
            f"고른 항목 '{name}'은(는) 이 통계표 항목 가운데 전체를 합친 칸입니다. "
            f"같은 통계표의 다른 항목: {', '.join(others[:MAX_SIBLINGS])}{more}"
        )
        if line not in said:
            said.append(line)
    return "\n".join(said)


# 답의 안내 문장 중 자료 시점을 밝히는 것 (qa._add_latest_note · _add_data_end_note 가 붙인다)
DATA_TIME_NOTE = ("가장 최근", "자료가 ", "최신 달", "연간 자료")


def data_used(result: dict[str, Any] | None) -> str:
    """답이 실제로 쓴 자료 시점 한 줄 ("가장 최근 자료인 2026년 10월 기준으로 답했습니다").
    판정은 자료가 어디까지 있는지 모르므로 이 줄을 그대로 믿는다. 없으면 빈 문자열"""
    seen: list[str] = []
    for p in leaves(result or {}):
        for n in p.get("notes") or []:
            n = str(n)
            if any(k in n for k in DATA_TIME_NOTE) and n not in seen:
                seen.append(n)
    return " / ".join(seen)


@llm_calls.staged("answer_judge")
async def _ask(text: str) -> dict[str, Any] | None:
    result = await search_llm.GemmaClient(retry_waits=()).chat(
        MODEL,
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
        **search_llm.json_options(SCHEMA, MAX_TOKENS),
    )
    return llm_json.loads(result.content)[0]


MAX_SCOPE_LINES = 2
MAX_SCOPE_TABLES = 3  # 나눠 답한 결과에서 집계 대상 줄을 붙일 통계표 수


def scope_line(table: dict[str, Any] | None) -> str:
    """통계표 한 건의 집계 대상 안내(통계표 주석에서 뽑은 줄)를 판정 입력 한 줄로"""
    from app.services.retrieval import notices

    lines = notices.scope(table)[:MAX_SCOPE_LINES] if table else []
    if not lines:
        return ""
    return "이 통계표가 세는 대상 (통계표 주석): " + " / ".join(lines)


async def table_scope(result: dict[str, Any] | None) -> str:
    """표에서 바로 계산한 답(사전에 없는 지표)이 쓴 통계표의 집계 대상 줄. 판정은 표 이름만
    봐서 표가 무엇을 세는지 모른다: 질문은 '90일 초과 체류'인데 '체류기간 1년 초과'를 세는
    표의 값을 통과시켰다 (12/01). 사전 답 · 못 찾은 표 · 주석에 집계 대상이 없는 표는 빈 글"""
    if not get_settings().judge_table_scope:
        return ""
    # 지표마다 나눠 답한 결과는 표가 부분마다 있다: 맨 위만 보면 다른 지표와 함께 물은 답에서
    # 집계 대상 줄이 빠진다
    parts = [p for p in leaves(result or {}) if p.get("tbl_id") and p.get("method") == "dynamic"]
    if not parts:
        return ""
    try:
        from app.services.retrieval import search

        tables = await search.load_tables()
    except Exception as e:
        logger.warning("판정 입력의 집계 대상 줄 생략: %s: %s", type(e).__name__, e)
        return ""
    by_id = {t.get("tbl_id"): t for t in tables}
    lines: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if p["tbl_id"] in seen:
            continue
        seen.add(p["tbl_id"])
        if not (line := scope_line(by_id.get(p["tbl_id"]))):
            continue
        # 부분이 여럿이면 어느 지표의 표인지 붙인다
        name = p.get("indicator") or p.get("subject")
        lines.append(f"[{name}] {line}" if len(parts) > 1 and name else line)
    return "\n".join(lines[:MAX_SCOPE_TABLES])


async def verdict(
    question: str, parsed: dict[str, Any] | None, result: dict[str, Any] | None
) -> dict[str, Any] | None:
    """이 답의 판정 {"reason", "missing", "verdict", "ms"}. 판정하지 못하면 None (답은 그대로)"""
    text = user_text(question, parsed, result, scope=await table_scope(result))
    if text is None:
        return None
    start = time.perf_counter()
    try:
        out = await _ask(text)
    except Exception as e:
        logger.warning("답 판정 실패 → 답 그대로: %s: %s", type(e).__name__, e)
        return None
    if not out or out.get("verdict") not in VERDICTS:
        return None
    return {
        "reason": out.get("reason") or "없음",
        "missing": str(out.get("missing") or "")[:200],
        "verdict": out["verdict"],
        "ms": round((time.perf_counter() - start) * 1000),
    }
