"""복합 질문: 복합 판별 → 계산 계획(steps, LLM) → plan_exec 실행 → 답.

복합 = 지표 둘 · 시점 둘(상승폭 · 변화폭) · 걸러내기(이상인 지역 · 이면서) · 되가리킴(그 지역의) ·
상위 N% 중 둘 이상. 단순 질문은 지금 경로 그대로다.

get 은 지금 경로(multi_indicator._one: 사전 → qa.answer, 표 → dynamic_indicator)를 지역 전체
순위(type=rank, top 없음)로 불러 지역 × 시점 표를 만든다. 시점 'latest-N' 은 먼저 latest 를 가져와
그 해를 읽은 뒤 N 년 전으로 푼다 (연도는 LLM 이 아니라 자료가 정한다).

답을 못 내면(계획 틀림 · 어느 step 값 없음) None 을 돌려주고 지금 경로의 답이 그대로 나간다."""

from __future__ import annotations

import json
import logging
import re
from importlib import import_module
from typing import Any

from app.agent import plan_steps
from app.prompts import composite as prompt
from app.services.calculation import composite, plan_exec
from app.services.calculation.plan_exec import PlanError
from app.services.calculation.plans import composite_lookup, composite_result
from app.services.language import timeref
from app.services.llm import llm_calls, search_llm
from app.services.llm.hcx_client import HcxError
from app.services.observability import flow, progress
from app.services.qa.patterns import KOREAN_NUMBER

logger = logging.getLogger(__name__)


MODEL = "HCX-007"  # GemmaClient 는 GEMMA_MODEL 로 바꿔 보낸다


MAX_TOKENS = 700


NATION = "전국"


# 지표 질문 글에 통계표 찾기가 붙인 연도("2019~2024년 …"). get 이 시점을 정해 다시 붙인다
RATIO_WORD = re.compile(r"비율|비중|%|집중도|(?<![가-힣])률|율(?![가-힣])")


YEARS_IN_TEXT = re.compile(r"(?:19|20)\d{2}\s*(?:~\s*(?:19|20)\d{2})?\s*년\s*")


RANKED_SCOPE = re.compile(
    r"(상위|하위)\s*(\d+)\s*(?:개\s*)?(?:시군구|시\s*도|지역|곳)\s*(?:의|에서)\s*\S"
)


# 값의 조건을 만족하는 지역을 묻는 말: 비교 표현 바로 뒤에 지역 단위가 온다
# ('사망자 수보다 많은 시도는', '전국보다 높은 시도', '0.8 이상인 시도', '100만 명 넘는 시군구')
FILTER_SCOPE = re.compile(
    r"(?:보다\s*(?:\S{1,8}\s+)?(?:더\s*)?(?:많|높|크|적|낮|작)|\d[\d.,]*\s*(?:만|천|억)?\s*"
    r"(?:명|건|가구|%|퍼센트|프로|배)?\s*(?:[을를이가]\s*)?(?:이상|이하|초과|미만|넘|웃도|밑도"
    r"|못\s*미치|안\s*되))\S*\s*"
    r"(?:시도|시군구|지역|곳|도시|구|군|시)(?:들)?(?:은|는|이|가|을|를)?(?=\s|[?.!]|$)"
)


# 값 하나의 기준 ('20%를 넘는' · '100만 명 이상인' · '1명이 안 되는')
CUT = re.compile(
    rf"(?P<n>\d+\.\d+|{KOREAN_NUMBER})\s*(?P<unit>%|퍼센트|프로|명|건|가구|세대|세)?\s*(?:[을를이가]\s*)?"
    r"(?:(?P<ge>이상)|(?P<le>이하)|(?P<gt>초과|넘|웃도)|(?P<lt>미만|밑도|못\s*미치|안\s*되))"
    r"[가-힣]*(?=\s*(?:시도|시군구|지역|곳|도시)(?![가-힣]{2}))"
)


def fixed_plan(question: str, parsed: dict) -> dict | None:
    """사전 지표 하나의 값이 기준을 넘는(밑도는) 지역을 묻는 질문의 계획. 할 일이 정해져 있어 LLM
    없이 세운다. 기준이 둘이거나 다른 조건이 있으면 None (LLM이 계획한다)"""
    from app.services import qa
    from app.services.ask import rephrase
    from app.services.statistics import indicators

    name = str(parsed.get("indicator") or "")
    spec = indicators.spec(name) if name else None
    if spec is None or parsed.get("type") != "rank" or parsed.get("start_year"):
        return None
    if len(parsed.get("indicators") or []) > 1 or not FILTER_SCOPE.search(question):
        return None
    cut = CUT.search(question)
    if cut is None or not rephrase.plain(CUT.sub(" ", question)):
        return None
    unit = "%" if cut["unit"] in ("퍼센트", "프로") else cut["unit"]
    if unit and (unit == "%") != (spec.get("unit") == "%"):
        return None  # '고령인구가 20% 넘는': 수에 비율 기준을 대지 않는다
    value = float(cut["n"]) if "." in cut["n"] else qa.birth_ratio_count(cut["n"])
    key = next(k for k in ("ge", "le", "gt", "lt") if cut[k])
    years = [str(parsed["year"])] if parsed.get("year") else ["latest"]
    steps = [
        {"op": "get", "indicator": 0, "regions": "all", "years": years},
        {"op": "filter", "of": 0, "cond": {key: value}},
    ]
    return {"steps": steps, "answer": {"step": 1, "with": []}}


# ---------------------------------------------------------------- 복합 판별
@llm_calls.staged("composite_gate")
async def _gate(question: str) -> dict | None:
    result, _ = await search_llm.ask_json(
        MODEL, prompt.GATE_SYSTEM, f"질문: {question}", prompt.GATE_SCHEMA, 120
    )
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


async def is_composite(question: str, trace: dict | None = None) -> bool:
    """복합 질문인가 (Gemma 판별). 판별이 실패하면 아님.
    잘못 잡은 것은 계획 뒤 simple_plan 이 지금 경로로 돌려보낸다"""
    try:
        out = await _gate(question)
    except Exception as e:
        if busy(e):
            raise
        if trace is not None:
            trace["composite_gate"] = {"error": f"{type(e).__name__}: {e}"[:160]}
        return False
    if trace is not None:
        trace["composite_gate"] = out
    return bool(out and out.get("composite"))


def busy(e: BaseException) -> bool:
    """HCX 호출 제한. 복합인지 · 어떻게 계산할지 모르는 채로 지금 경로의 답(복합이 아닌 다른 모양의
    답)을 내지 않고 그대로 올려 '잠시 후 다시'로 답한다 (api/routes/ask.py 가 429 로 바꾼다)"""
    return isinstance(e, HcxError) and e.is_rate_limit


def simple_plan(steps: list[dict]) -> bool:
    """get 말고 연산이 하나뿐이고 앞 step 의 지역을 되가리키지 않으면 지금 경로가 하는 일이다.
    조건 거르기(filter)는 지금 경로에 없어 하나뿐이어도 단순하지 않다"""
    others = [s for s in steps if s.get("op") != "get"]
    back = any(isinstance(s.get("regions"), dict) for s in steps)
    # 걸러내기('전국보다 높은 시도') · 서로 다른 두 지표 합치기('주민에 등록외국인까지 더하면')는
    # 연산이 하나여도 지금 경로가 못 한다
    # 같은 지표끼리 합치기(부울경 합 · 3년치 합)는 지금 경로가 한다
    ind = {i: s.get("indicator") for i, s in enumerate(steps) if s.get("op") == "get"}

    def own(s: dict) -> bool:
        if s.get("op") == "rank" and (s.get("top_pct") is not None or s.get("assumed")):
            return False  # 상위 N% 는 지금 경로가 못 하고, '많은 편'(3곳)은 정한 기준을 밝혀야 한다
        if s.get("op") in ("rank", "change"):
            return True
        if s.get("op") == "aggregate" and s.get("how") == "sum":
            return True  # 지역 합 · 여러 해 합 하나는 지금 경로가 지역 · 해마다 값과 함께 답한다
        return s.get("op") == "combine" and ind.get(s.get("a"), -1) == ind.get(s.get("b"), -2)

    return len(others) <= 1 and all(own(s) for s in others) and not back


# ---------------------------------------------------------------- 계획 (LLM)
def user_text(question: str, spans: list[str], problems: list[str] | None = None) -> str:
    lines = [f"질문: {question}", "지표 목록:"]
    lines += [f"  {i}: {s}" for i, s in enumerate(spans)]
    if problems:
        lines.append("앞서 낸 계획의 틀린 점 (고쳐서 다시 낸다): " + " · ".join(problems))
    return "\n".join(lines)


@llm_calls.staged("composite_plan")
async def _plan(text: str) -> dict | None:
    result, _ = await search_llm.ask_json(MODEL, prompt.SYSTEM, text, prompt.SCHEMA, MAX_TOKENS)
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


async def plan(question: str, spans: list[str], record: dict) -> dict | None:
    """계획 1회 + 틀리면 1회 다시. 쓸 수 있는 {"steps", "answer"} 또는 None"""
    problems: list[str] = []
    for _ in range(2):
        raw = await _plan(user_text(question, spans, problems or None))
        record.setdefault("raw", []).append(raw)
        if raw is None:
            problems = ["JSON 이 아님"]
            continue
        steps, problems = plan_steps.normalize(raw.get("steps"), len(spans), raw.get("answer"))
        if steps is not None:
            fixed = plan_steps.ground_comparison(question, steps, spans)
            fixed = fixed or plan_steps.ground_combine(question, steps)
            fixed = [*fixed, *plan_steps.ground_change(question, steps, spans)]
            if fixed:
                record.setdefault("fixed", []).extend(fixed)
        if steps is not None:
            years = {
                str(year)
                for step in steps
                for year in [
                    *composite_result._years(step.get("years")),
                    step.get("from"),
                    step.get("to"),
                ]
                if isinstance(year, (str, int)) and timeref.BARE_YEAR.fullmatch(str(year))
            }
            if not (extra := years - set(timeref.BARE_YEAR.findall(question))):
                return {"steps": steps, "answer": raw.get("answer") or {}}
            problems = [f"질문에 없는 연도: {', '.join(sorted(extra))}. latest-N을 사용하세요."]
        record.setdefault("problems", []).append(problems)
    return None


# ---------------------------------------------------------------- 들어가는 곳
def dictionary_handoff(name: str) -> dict:
    """사전 지표 하나만 쓰는 계획의 꾸러미 (통계표를 찾지 않는다)"""
    target = {"span": name, "dict": name, "question": name, "scope": "in"}
    return {"handoff": {"status": "ok", "targets": [target]}}


async def answer(
    question: str, parsed: dict, found: dict, trace: dict, fixed: dict | None = None
) -> dict | None:
    """복합 질문의 답. 계획을 못 세우거나 값을 못 내면 None (지금 경로의 답이 그대로 나간다).
    fixed: LLM 없이 세운 계획 (fixed_plan)"""
    from app.services import qa

    progress.now(progress.COMPUTE)

    h = (found or {}).get("handoff") or {}
    targets = [t for t in h.get("targets") or [] if (t.get("scope") or "in") == "in"]
    if not targets or h.get("status") not in ("ok", "partial_match"):
        return None
    if len(targets) == 1 and not targets[0].get("span"):
        # 지표 하나짜리 꾸러미는 지표 이름(span) 없이 질문 전체가 지표 글이 된다. 그대로 get 하면
        # '최근 5년 … 상위 3곳'을 지표로 찾아 사전 지표(총인구)를 못 쓰고 엉뚱한 표를 뒤진다.
        # 질문 이해의 지표가 사전에 있으면 그 이름으로 가져온다
        from app.services.statistics import indicators

        name = str(parsed.get("indicator") or "")
        if name and indicators.spec(name) is not None:
            targets = [{**targets[0], "span": name, "dict": name, "question": name}]
    spans = [composite_lookup._span(t) for t in targets]
    measures = [i for i in (h.get("plan") or {}).get("indicators") or [] if i.get("scope") != "out"]
    if len(targets) == 1 and not targets[0].get("span") and len(measures) == 1:
        # 지표 하나인 검색 꾸러미에는 지표 구절이 없어 질문 전체가 지표 이름이 된다. 그러면 계획이
        # '…인구 증가율…'을 이미 비율인 지표로 읽어 변화 계산(change)을 빼먹는다: 검색 계획이 읽은
        # 측정 구절('인구')을 준다
        said = measures[0].get("span") or ""
        if said and said in question:
            # 값을 가져오는 쪽(Getter)도 같은 측정으로: 계획과 다른 지표 값을 가져오지 않게
            spans, targets = [said], [{**targets[0], "span": said, "dict": measures[0].get("dict")}]
    record: dict[str, Any] = {"spans": spans}
    trace["composite"] = record
    try:
        p = fixed or await plan(question, spans, record)
    except Exception as e:  # LLM 실패
        if busy(e):
            raise
        record["error"] = f"{type(e).__name__}: {e}"[:200]
        flow.add("복합 계획", "실패", record["error"])
        return None
    if p is None:
        flow.add("복합 계획", "계획 없음", " · ".join((record.get("problems") or [[]])[-1])[:200])
        return None
    record["steps"] = p["steps"]
    if simple_plan(p["steps"]):
        flow.add("복합 계획", "단순", "연산이 하나뿐 → 지금 경로")
        return None
    flow.add("복합 계획", "steps", " → ".join(s["op"] for s in p["steps"]))
    if bases := plan_steps.change_bases(question, p["steps"], spans):
        from app.agent.plan import dict_name

        # 변화 말은 change 가 계산한다: 값은 변화 전 측정으로 가져온다 ('인구 증가율' → '인구')
        spans, targets = list(spans), list(targets)
        for i, base in bases.items():
            old, asked = spans[i], targets[i].get("question") or question
            asked = asked.replace(old, base)
            spans[i] = base
            targets[i] = {**targets[i], "span": base, "dict": dict_name(base), "question": asked}
            record.setdefault("fixed", []).append(f"get 측정 '{old}' → '{base}'")
    getter = composite.Getter(question, parsed, found, targets, trace)
    getter.districts = any(s["op"] == "parent" for s in p["steps"])
    asked_regions = [r for r in parsed.get("regions") or [] if r]
    if asked_regions and not any(s["op"] in ("rank", "filter", "pick") for s in p["steps"]):
        # 질문이 지역을 정했고(춘천시) 계획에 지역을 고르는 연산이 없으면, 계획이 get 을
        # '전체 지역'으로 두어도 그 지역만 가져온다 (시도 순위로 답하지 않게)
        for s in p["steps"]:
            if s["op"] == "get" and s.get("regions", "all") == "all":
                s["regions"] = list(asked_regions)
        getter.pinned = list(asked_regions)
    getter.need_nation = any(
        s.get("op") == "filter"
        and (cond := s.get("cond") or {})
        and next(iter(cond)) in ("above", "below")
        # 기준이 앞 step 의 값({"from_step": k})이면 전국 값은 필요 없다
        and not isinstance(cond[next(iter(cond))], dict)
        and (not isinstance(cond[next(iter(cond))], str) or cond[next(iter(cond))] == NATION)
        for s in p["steps"]
    )
    try:
        out, all_ = await plan_exec.run(
            {"indicators": targets, **p}, getter, trace, up=composite_result.up_region
        )
    except PlanError as e:
        record["failed"] = {"step": e.step, "code": e.code, "why": e.why}
        flow.add("복합 계산", e.code, f"step {e.step}: {e.why}"[:200])
        return None
    except Exception as e:
        if busy(e):
            raise
        logger.exception("복합 계산 실패")
        return None
    record["gets"] = getter.calls
    if scope := RANKED_SCOPE.search(question):
        steps = p["steps"]
        candidates = [
            set(t.regions())
            for step, t in zip(steps, all_, strict=True)
            if step["op"] == "rank"
            and step.get("top") == int(scope[2])
            and bool(step.get("ascending")) == (scope[1] == "하위")
        ]
        if not any(set(out.regions()) == regions for regions in candidates):
            flow.add("복합 계산", "실패", "계산 결과의 지역과 요청한 순위의 지역이 다름")
            return None
    level = getter._level(out.regions())
    result = composite_result._result(out, getter, level)
    result["notes"] += composite_result._parents(all_)
    if listed := composite_result._listed(p["steps"], (p.get("answer") or {}).get("step")):
        result["listed"] = {**listed, "count": len(out.regions())}
    leads = composite_result._lead(all_, p["steps"], (p.get("answer") or {}).get("with") or [])
    kept_notes = []
    for t in all_:
        if kept := t.meta.get("total_only"):
            # 더하려던 칸이 다른 쪽의 계 칸에 이미 들어 있어 계 값만 썼다 (plan_exec.combine)
            note = (
                f"'{kept['part']}'은(는) '{kept['dim']} {kept['total']}'에 이미 들어 있어 "
                f"더하지 않고 '{kept['total']}' 값으로 답했습니다."
            )
            if note not in kept_notes:
                kept_notes.append(note)
    leads[:0] = kept_notes
    if out.meta.get("from_to"):
        # 변화 표는 전 · 후 값까지: "서울 41.36% → 45.83% (+4.47%p)"
        leads.append(
            "지역별 전 → 후: "
            + ", ".join(f"{r} {composite_result._cell(out, r)}" for r in out.regions()[:10])
        )
    if assumed := composite_result._assumed(p["steps"], all_):
        result["assumed"] = assumed
    time_notes = getter.time_notes
    if times := composite_result._times(all_):
        # 두 자료의 최신 해가 달라 같은 해로 맞췄거나(또는 못 맞춰 각 해를 밝힘): "최신 2025년
        # 기준" 안내는 맞지 않는다
        result["times"] = times
        time_notes = times
    elif "~" in str(result.get("as_of") or "") and time_notes:
        # 여러 해 답(5년 합 · 매년)에 "2025년 기준으로 답했습니다"를 그대로 두면 판정이
        # "한 해만 봤다"고 건다. 기간을 밝힌다
        last = str(result["as_of"]).rstrip("년").split("~")[-1]
        time_notes = [f"{result['as_of']} 값으로 답했습니다 (가장 최근 자료인 {last}년까지)"]
    if unranked := result.get("unranked"):
        leads.append(f"값이 없어 순위에서 뺀 곳: {', '.join(unranked)}")
    result["notes"] = [
        *assumed,
        *result["notes"],
        *leads,
        *time_notes,
        "질문을 계산 순서로 나눠 차례로 계산했습니다",
    ]
    # 답 판정이 "걸러내기 · 변화량이 빠졌다"고 틀리게 걸지 않도록 계산 순서를 결과에 남긴다
    result["steps_text"] = plan_exec.describe_steps(p["steps"], all_)
    if result.get("year") and not qa._says_year(question):
        # 단순 답처럼 연도를 말하지 않은 질문은 가장 최근 자료로 답했다고 밝힌다: 이 안내가 없으면
        # 판정이 답의 연도를 올해와 견주어 '기간이 다름'으로 막는다
        qa._add_latest_note(parsed, result)
    flow.add("복합 계산", "ok", f"get {getter.calls}회 · step {len(p['steps'])}")
    text = f"{qa.summary(result)}\n\n{qa.render(result)}".strip()
    return {
        "status": "ok",
        "answer": text,
        "parsed": {**parsed, "indicators": spans, "composite": True, "grounded": True},
        "result": result,
        "sources": qa.sources(result),
        "trace": trace,
    }


_MOVED = {
    "Getter": "app.services.calculation.plans.composite_lookup",
    "_assumed": "app.services.calculation.plans.composite_result",
    "_cond_text": "app.services.calculation.plans.composite_result",
    "_is_sido": "app.services.calculation.plans.composite_result",
    "_lead": "app.services.calculation.plans.composite_result",
    "_listed": "app.services.calculation.plans.composite_result",
    "_parents": "app.services.calculation.plans.composite_result",
    "_result": "app.services.calculation.plans.composite_result",
    "_times": "app.services.calculation.plans.composite_result",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
