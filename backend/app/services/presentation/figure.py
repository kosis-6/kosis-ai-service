"""질문 유형마다 다른 result를 대표 수치(figure) 한 가지 형식으로 바꾼다.

화면의 수치 강조, 계산 근거 표시, 보고서 담기는 여기서 만든 figure만 읽는다. 새로 계산하지 않고
result에 이미 있는 값만 옮긴다.
"""

import re
from typing import Any


def _when(r: dict) -> str | None:
    if r.get("period_label") or r.get("as_of"):
        return str(r.get("period_label") or r.get("as_of"))
    if r.get("year") is not None:
        return f"{r['year']}년"
    return None


def _ages(parsed: dict | None) -> str | None:
    bands = (parsed or {}).get("ages") or []
    words = []
    for band in bands:
        try:
            lo, hi = band
        except (TypeError, ValueError):
            words.append(str(band))
            continue
        if lo is not None and hi is None:
            words.append(f"{lo}세 이상")
        elif lo is None and hi is not None:
            words.append(f"{hi}세 이하")
        elif lo == hi:
            words.append(f"{lo}세")
        else:
            words.append(f"{lo}~{hi}세")
    return ", ".join(words) or None


def is_projection(r: dict) -> bool:
    """결과만 보고 추계값인지 판단한다 (DB 조회 없음)."""
    if isinstance(r.get("is_projection"), bool):
        return r["is_projection"]
    if r.get("scenario") or r.get("future_after"):
        return True
    return "추계" in str(r.get("basis") or "")


def _region(r: dict, rows: list[dict]) -> str | None:
    if r.get("region"):
        return str(r["region"])
    if r.get("level"):
        return str(r["level"])
    names = [x["label"] for x in rows]
    return ", ".join(names) or None


def _operands(r: dict) -> list[dict]:
    return [
        {
            "label": str(o.get("label") or ""),
            "value": o.get("value"),
            "unit": str(o.get("unit") or ""),
            "conditions": None,
            "tbl_id": o.get("tbl_id") or r.get("tbl_id"),
        }
        for o in r.get("operands") or []
    ]


def _value_kind(r: dict) -> str:
    op = r.get("op")
    if op in ("−", "-"):
        return "diff"
    if op == "+" or r.get("members"):
        return "sum"
    if r.get("kind") == "ratio" or r.get("unit") == "%":
        return "ratio"
    return "value"


def _cells(r: dict) -> tuple[str, Any, list[dict], dict | None] | None:
    """한 분류의 칸끼리 견준 답(연령대 순위 · 남녀 비교 · 응답 비율): 칸마다 한 줄.

    답의 대표 값은 1위 칸의 값이나 두 칸의 차이라, 그대로 두면 지표 전체의 값처럼 읽힌다.
    """
    op = r.get("parts_op") or {}
    cells = [c for c in r["categories"] if c.get("value") is not None]
    if len(cells) < 2 or any("values" in c for c in r["categories"]):
        return None
    if op["op"] != "rank":
        return "compare", None, [{"label": c["label"], "value": c["value"]} for c in cells], None
    kept = [c for c in cells if c["label"] in (op.get("ranked") or [x["label"] for x in cells])]
    kept.sort(key=lambda c: c["value"] if op.get("low") else -c["value"])
    rows = [{"label": c["label"], "value": c["value"], "rank": i} for i, c in enumerate(kept, 1)]
    return "ranking", None, rows, None


def _shape(r: dict) -> tuple[str, Any, list[dict], dict | None] | None:
    """결과의 모양에서 대표 수치를 읽는다.

    Returns:
        (kind, 대표 값, rows, change). 모르는 모양이면 None.
    """
    if r.get("categories") and (r.get("parts_op") or {}).get("op") in ("rank", "list", "compare"):
        return _cells(r)
    if r.get("series"):
        rows = [{"label": f"{s['year']}년", "value": s.get("value")} for s in r["series"]]
        return "series", rows[-1]["value"], rows, r.get("change")
    if r.get("values"):
        rows = [{"label": v["region"], "value": v.get("value")} for v in r["values"]]
        return "compare", None, rows, None
    if r.get("ranking") and r.get("filtered"):
        rows = [{"label": v["region"], "value": v.get("value")} for v in r["ranking"]]
        return "compare", None, rows, None
    if r.get("ranking"):
        rows = [
            {"label": v["region"], "value": v.get("value"), "rank": v.get("rank")}
            for v in r["ranking"]
        ]
        target = (r.get("target") or {}).get("value")
        return "ranking", target, rows, None
    if r.get("parts"):
        rows = [
            {"label": p["label"], "value": p.get("share"), "count": p.get("count")}
            for p in r["parts"]
        ]
        return "parts", None, rows, None
    if "value" in r:
        rows = [{"label": m["region"], "value": m.get("value")} for m in r.get("members") or []]
        return _value_kind(r), r.get("value"), rows, None
    return None


SEX_WORD = {"남": "남성", "여": "여성"}
SEX_SAID = re.compile(r"남자|여자|남성|여성|남녀|남아|여아")
AGE_SAID = re.compile(r"\d+\s*세|세\s*이상|세\s*미만|고령|노인|청년|유소년|아동|청소년")


def name_of(
    period: str | None, region: str | None, sex: str | None, ages: str | None, indicator: str
) -> str:
    """기간, 지역, 성별, 연령, 지표를 이어 수치 이름을 만든다.

    이름이 같으면 보고서 비교가 같은 지표로 보므로 성별과 연령도 넣는다. 지표 이름에 이미 있는 말은
    다시 붙이지 않는다.
    """
    who = []
    if sex and not SEX_SAID.search(indicator):
        who.append(SEX_WORD.get(sex, sex))
    if ages and not AGE_SAID.search(indicator):
        who.append(ages)
    return " ".join(x for x in (period, region, *who, indicator) if x)


def _leaves(r: dict) -> list[dict]:
    if not r.get("split"):
        return [r]
    return [leaf for p in r["split"] for leaf in _leaves(p)]


def _leaf_label(r: dict) -> dict[str, str | None]:
    """묶음의 한 값을 가르는 조건: 지역 · 성별 · 월 · 시점."""
    sex = r.get("sex")
    return {
        "region": str(r["region"]) if r.get("region") else None,
        "sex": SEX_WORD.get(str(sex), str(sex)) if sex not in (None, "계") else None,
        "month": str(r["month_label"]) if r.get("month_label") else None,
        "period": _when(r),
    }


def _merged(r: dict) -> dict | None:
    """지표 하나를 지역, 성별, 월로 나눈 묶음을 값마다 한 줄인 결과로 합친다.

    Returns:
        합친 결과. 지표가 여럿이거나, 값마다 여러 줄이거나, 나눈 기준을 알 수 없으면 None.
    """
    leaves = _leaves(r)
    if len(leaves) < 2 or any(x.get("status") != "ok" for x in leaves):
        return None
    if any(k in x for x in leaves for k in ("series", "values", "ranking", "parts", "split")):
        return None
    if any("value" not in x or x.get("op") or x.get("members") for x in leaves):
        return None
    first = leaves[0]
    for key in ("indicator", "subject", "unit", "kind"):
        if len({str(x.get(key) or "") for x in leaves}) > 1:
            return None
    marks = [_leaf_label(x) for x in leaves]
    varies = [k for k in ("region", "sex", "month", "period") if len({m[k] for m in marks}) > 1]
    if not varies:
        return None
    labels = [" ".join(m[k] for k in varies if m[k]) for m in marks]
    if len(set(labels)) < len(labels) or not all(labels):
        return None
    same = {k: marks[0][k] for k in ("region", "sex", "period") if k not in varies}
    tbl_ids = [x["tbl_id"] for x in leaves if x.get("tbl_id")]
    return {
        **{k: first[k] for k in ("indicator", "subject", "unit", "kind", "basis") if k in first},
        "status": "ok",
        "region": same.get("region"),
        "sex": next((s for s, w in SEX_WORD.items() if w == same.get("sex")), None),
        "period_label": same.get("period"),
        "values": [
            {"region": label, "value": x.get("value")}
            for label, x in zip(labels, leaves, strict=True)
        ],
        "tbl_id": tbl_ids[0] if tbl_ids else None,
        "extra_sources": [{"tbl_id": t} for t in tbl_ids[1:]],
        "is_projection": any(is_projection(x) for x in leaves),
    }


def figure_of(result: dict | None, parsed: dict | None = None) -> dict | None:
    r = result or {}
    if r.get("status") == "ok" and r.get("split"):
        if (merged := _merged(r)) is None:
            return None
        r = merged
    if r.get("status") != "ok":
        return None
    shape = _shape(r)
    if shape is None:
        return None
    kind, value, rows, change = shape
    unit = str(r.get("unit") or "")
    if kind == "parts":
        unit = "%"
    period = _when(r)
    if kind == "series" and rows:
        first, last = rows[0]["label"], rows[-1]["label"]
        plain = all(re.fullmatch(r"\d{4}년", label) for label in (first, last))
        period = f"{first[:-1] if plain else first}~{last}"
    sex = r.get("sex")
    conditions = {
        "region": _region(r, rows),
        "period": period,
        "sex": None if sex in (None, "계") else str(sex),
        "ages": _ages(parsed),
        "population": None,
    }
    indicator = str(r.get("subject") or r.get("indicator") or "")
    label = name_of(period, conditions["region"], conditions["sex"], conditions["ages"], indicator)
    tbl_ids = [r["tbl_id"]] if r.get("tbl_id") else []
    tbl_ids += [s["tbl_id"] for s in r.get("extra_sources") or [] if s.get("tbl_id")]
    return {
        "label": label,
        "indicator": indicator,
        "value": value,
        "unit": unit,
        "kind": kind,
        "conditions": conditions,
        "is_projection": is_projection(r),
        "formula": r.get("formula"),
        "operands": _operands(r),
        "rows": rows,
        "change": change,
        "tbl_ids": list(dict.fromkeys(tbl_ids)),
        **({"axis": axis} if (axis := (r.get("parts_op") or {}).get("axis")) and rows else {}),
    }


def figures_of(result: dict | None, parsed: dict | None = None) -> list[dict] | None:
    """답의 대표 수치 목록.

    지표 하나면 [figure], 지표 여럿을 함께 물은 묶음이면 지표마다, 남녀로 나눈 추이 · 지역별 값 ·
    연령대별 인구면 성별마다 하나. 한 지표라도 figure 를 만들지 못하면 None (일부만 담지 않는다).
    교집합 답은 결론('둘 다 상위 3곳인 곳')이 figure 에 없어 담지 않는다.
    """
    r = result or {}
    if (single := figure_of(r, parsed)) is not None:
        return [single]
    if r.get("status") != "ok" or not r.get("split") or r.get("joined"):
        return None
    if r.get("split_by") not in (None, "indicator"):
        return None
    figs = [figure_of(p, parsed) for p in r["split"]]
    if len(figs) < 2 or any(f is None for f in figs):
        return None
    names = [(f["indicator"], f["conditions"]["sex"]) for f in figs if f]
    if len(set(names)) < len(names):
        return None
    return [f for f in figs if f]


def figures(res: dict | None) -> list[dict]:
    """응답이나 담은 snapshot의 대표 수치들을 준다.

    figures가 없는 기록은 figure 하나를 쓴다.
    """
    res = res or {}
    if res.get("figures"):
        return list(res["figures"])
    return [res["figure"]] if res.get("figure") else []


ALSO_MISSING = "also_missing"
JOINED = "joined"


def why_not(res: dict) -> str | None:
    """보고서에 담지 못하는 이유 가운데 사용자에게 따로 알릴 것을 찾는다.

    reports._turn이 이 이유를 안내 문구로 바꾼다.
    """
    if res.get("status") != "ok":
        return None
    if res.get("also_missing"):
        return ALSO_MISSING
    if (res.get("result") or {}).get("joined"):
        return JOINED
    return None


def _legacy_judge_ok(res: dict) -> bool:
    """예전 대화에 저장된 판정 기록이 있으면 당시의 보고서 포함 기준을 적용한다."""
    record = (res.get("trace") or {}).get("answer_judge")
    if not record:
        return True
    if record.get("replaced"):
        return True
    if record.get("overruled"):
        return True
    first = record.get("first") or {}
    return first.get("verdict") == "ok"


def reportable(res: dict) -> bool:
    """보고서에 담을 수 있는 답인지 본다. figure를 붙인 뒤에 부른다."""
    figs = figures(res)
    if not figs or res.get("status") != "ok":
        return False
    if (res.get("result") or {}).get("reused"):
        return False
    if res.get("also_missing"):
        return False
    for fig in figs:
        if not fig["tbl_ids"]:
            return False
        if fig["value"] is None:
            if not fig["rows"] or any(x.get("value") is None for x in fig["rows"]):
                return False
        if any(o["value"] is None for o in fig["operands"]):
            return False
    return _legacy_judge_ok(res)
