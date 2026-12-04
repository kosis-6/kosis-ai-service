"""후보 통계표의 분류 칸을 선택하고 필요한 경우 보완 조회한다."""

from __future__ import annotations

import asyncio

from starlette.concurrency import run_in_threadpool

from app.services.table_binding import cell_pick, dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_answer
from app.services.table_binding.dynamic.candidates import dynamic_handoff
from app.services.table_binding.dynamic.columns import dynamic_labels, dynamic_selection


class CandidateCells:
    def __init__(
        self, question: str, understanding: dict, semaphore: asyncio.Semaphore, budget: list[int]
    ):
        self.question = question
        self.understanding = understanding
        self.semaphore = semaphore
        self.budget = budget

    def wants_binding(self, entry: dict, res, ask, sub: dict) -> bool:
        from app.core.config import get_settings

        return (
            get_settings().binding_use
            and res is None
            and ask is None
            and entry.get("kind") == "picked"
            and bool(sub["dynamic"])
            and bool(sub["dynamic"][-1].get("skip"))
            # 질문한 칸이 비공개(X)면 그 표의 답은 비공개 안내다: 다른 칸을 이어 더하지 않는다
            and sub["dynamic"][-1].get("flag") != "X"
        )

    async def with_binding(self, entry: dict, q_used: dict, sub: dict, slots: dict, notice):
        from app.services.table_binding import binding

        tbl_id = entry["tbl_id"]
        forced = {int(k): v for k, v in (sub["dynamic"][-1].get("forced") or {}).items()}
        try:
            b = await run_in_threadpool(binding.bind, tbl_id, self.question, q_used, slots, forced)
            plan = await run_in_threadpool(binding.retry_plan, b, self.question, q_used)
        except Exception:
            dynamic_schema.logger.exception("잇기로 다시 계산할 칸 만들기 실패: %s", tbl_id)
            return None, None
        if plan is not None and dynamic_schema.only_counted_unit(b, entry.get("tbl_nm") or ""):
            # (12/01) 잇기가 이은 것이 표가 세는 대상의 합계 칸뿐이다 ('가구 수'의 '가구' →
            # '가구-계'). 무엇을 세는지 말했을 뿐 질문의 조건을 이은 것이 아니다: 이 칸으로 답하면
            # 조건을 버린 전체 값이 나간다. 규칙 칸 고르기와 같은 기준으로 칸 고르기 LLM 에 넘긴다
            sub["dynamic"][-1]["binding_skip"] = "세는 대상의 합계 칸만 이어짐"
            return None, None
        if plan is None:
            sub["dynamic"][-1]["binding_skip"] = (
                b.status if b.status != binding.BOUND else "연산 둘"
            )
            if (ask := binding.ask_of(b)) is not None:
                return await self.first_option(
                    entry, q_used, sub, slots, notice, ask, "binding+first"
                )
            if b.status == binding.PARTIAL:
                sub["_partial"] = (b, sub["dynamic"][-1])
            return None, None
        return await self.run_binding(entry, plan, q_used, sub, slots, notice, "binding")

    async def run_binding(self, entry, plan, q_used, sub, slots, notice, by):
        slots_b = {
            **slots,
            "cells_by_binding": True,
            "binding_multi": plan.multi,
            "binding_quiet": plan.quiet,
        }
        res, ask = await dynamic_indicator._try(
            entry["tbl_id"],
            entry.get("org_id"),
            self.question,
            plan.parsed,
            sub,
            plan.forced,
            slots_b,
            notice,
            self.semaphore,
        )
        sub["dynamic"][-1]["by"] = by
        sub["dynamic"][-1]["binding_plan"] = plan.to_dict()
        said_sex = q_used.get("sex")
        if res is not None and said_sex in ("남", "여") and plan.parsed.get("sex") != said_sex:
            res["parsed"] = {**(res.get("parsed") or {}), "sex": said_sex}
        return res, ask

    async def first_option(
        self, entry, q_used, sub, slots, notice, ask: dynamic_selection.Ask, by: str
    ):
        """칸을 못 골랐을 때 되묻지 않는다: 첫 후보 칸으로 답하고 후보를 settled 에
        남긴다.
        표를 건너뛰면 정답 표를 두고 떠나는 것이라 그렇게도 하지 않는다"""
        if slots.get("table_chosen"):
            # 통계표를 찾던 질문이다: 아무 칸 값이나 내지 않고 고른 표를 안내한다
            sub["dynamic"][-1]["first_skip"] = f"고른 표의 {ask.dim_name}을 정하지 못함 → 표 안내"
            return None, None
        code, name = ask.options[0]
        names = " · ".join(n for _, n in ask.options[: dynamic_selection.MAX_ASK_OPTIONS])
        preset = [
            {
                "dim_no": ask.dim_no,
                "col": "item_id" if ask.dim_no == 0 else f"c{ask.dim_no}_id",
                "dim_name": ask.dim_name,
                "chosen": code,
                "options": [[c, n] for c, n in ask.options],
            }
        ]
        note = f"{ask.dim_name}의 '{names}' 중 {name}으로 답했습니다 (정하지 못함)"
        res, _ask = await dynamic_indicator._try(
            entry["tbl_id"],
            entry.get("org_id"),
            self.question,
            q_used,
            sub,
            {**ask.forced, ask.dim_no: code},
            {**slots, "preset_settled": preset},
            ". ".join(n for n in (notice, note) if n),
            self.semaphore,
        )
        sub["dynamic"][-1]["by"] = by
        sub["dynamic"][-1]["first_option"] = f"{ask.dim_name}: {name} (후보 {len(ask.options)})"
        return res, None  # 되묻기는 내지 않는다

    async def with_recell(self, entry: dict, q_used: dict, sub: dict, slots: dict, notice):
        from app.core.config import get_settings
        from app.services.table_binding import binding, recell

        partial = sub.pop("_partial", None)
        if partial is None:
            return None, None
        b, step = partial
        # recell이 뜻으로도 잇지 못하면, 남은 조건이 모두 칸 고르기일 때 첫 후보로 답한다
        # (되묻지 않음)
        fallback = binding.ask_of(b, unsaid=True)

        async def no_recell():
            if fallback is None:
                return None, None
            return await self.first_option(
                entry, q_used, sub, slots, notice, fallback, "recell+first"
            )

        if not get_settings().binding_recell:
            return await no_recell()
        left = dynamic_handoff._recell_budget.get()
        if left is None:
            left = [dynamic_handoff.MAX_RECELL]
            dynamic_handoff._recell_budget.set(left)
        if left[0] <= 0:
            step["recell_skip"] = f"질문당 recell 상한({dynamic_handoff.MAX_RECELL}회)"
            return await no_recell()
        left[0] -= 1
        try:
            fixed = await recell.fix(
                self.question, entry.get("tbl_nm"), b, self.understanding.get("topic"), step
            )
            plan = None
            if fixed is not None:
                plan = await run_in_threadpool(
                    binding.retry_plan, fixed.binding, self.question, q_used, True
                )
        except Exception:
            dynamic_schema.logger.exception("recell 실패: %s", entry["tbl_id"])
            return await no_recell()
        if plan is None:
            if fallback is not None:
                step["recell_skip"] = f"뜻으로도 잇지 못함 → 첫 후보 ({fallback.dim_name})"
            return await no_recell()
        notice = ". ".join(n for n in (notice, fixed.notice) if n) or None
        res, ask = await self.run_binding(entry, plan, q_used, sub, slots, notice, "binding+recell")
        return dynamic_handoff._mark_broader(res, fixed.broad), ask

    async def llm_then_binding(self, entry, q_used, sub, slots_llm, lines, picked):
        from app.services.table_binding import binding

        tbl_id = entry["tbl_id"]
        try:
            b = await run_in_threadpool(
                binding.bind, tbl_id, self.question, q_used, slots_llm, picked.forced
            )
            plan = await run_in_threadpool(binding.retry_plan, b, self.question, q_used)
        except Exception:
            dynamic_schema.logger.exception("칸 고르기 LLM 뒤 잇기 실패: %s", tbl_id)
            return None, None
        if plan is None:
            ask = binding.ask_of(b)
            if ask is not None:
                notice_llm = ". ".join(lines) or None
                return await self.first_option(
                    entry, q_used, sub, slots_llm, notice_llm, ask, "cell_llm+binding+first"
                )
            if sub["dynamic"]:
                sub["dynamic"][-1]["binding_skip"] = b.status
            return None, None
        slots_b = {
            **slots_llm,
            "cells_by_binding": True,
            "binding_multi": plan.multi,
            "binding_quiet": plan.quiet,
        }
        res, ask = await dynamic_indicator._try(
            tbl_id,
            entry.get("org_id"),
            self.question,
            plan.parsed,
            sub,
            plan.forced,
            slots_b,
            ". ".join(lines) or None,
            self.semaphore,
        )
        sub["dynamic"][-1]["by"] = "cell_llm+binding"
        sub["dynamic"][-1]["binding_plan"] = plan.to_dict()
        sub["dynamic"][-1]["read_as"] = [list(p) for p in picked.read_as]
        said_sex = q_used.get("sex")
        if res is not None and said_sex in ("남", "여") and plan.parsed.get("sex") != said_sex:
            res["parsed"] = {**(res.get("parsed") or {}), "sex": said_sex}
        return res, ask

    async def with_cell_llm(self, entry: dict, q_used: dict, sub: dict, slots: dict, notice):
        if self.budget[0] <= 0:
            if sub["dynamic"]:
                sub["dynamic"][-1]["cell_llm_skip"] = (
                    f"질문당 칸 고르기 LLM 상한({dynamic_handoff.MAX_CELL_LLM}회)"
                )
            return None, None
        tbl_id = entry["tbl_id"]
        try:
            dims, region_dim, _ = await run_in_threadpool(dynamic_indicator.schema, tbl_id)
            groups = dynamic_labels.llm_groups(self.question, dims, region_dim)
        except Exception:
            dynamic_schema.logger.exception("칸 고르기 LLM에 보낼 칸 만들기 실패: %s", tbl_id)
            return None, None
        from app.core.config import get_settings

        if groups and get_settings().handoff_cell_llm:
            self.budget[0] -= 1
        picked = await cell_pick.choose(
            self.question, self.understanding, entry.get("tbl_nm"), groups, sub["dynamic"][-1]
        )
        if picked is None:
            return None, None
        if dropped := dynamic_labels.drop_unasked_picks(
            self.question, picked, groups, entry.get("tbl_nm") or ""
        ):
            sub["dynamic"][-1]["cell_llm_dropped"] = dropped
        together = None
        if picked.together is not None:
            # 한 분류의 칸 여럿을 함께 골랐다 ('낮 인구가 밤 인구의 몇 배' → 주간 · 상주 인구):
            # 질문의 말이 견주기 · 더하기일 때만 그 칸들로 계산한다
            op = dynamic_selection._multi_op(self.question)
            if op not in dynamic_answer.TOGETHER_OPS:
                sub["dynamic"][-1]["cell_llm_skip"] = "칸 여럿을 골랐는데 견주거나 더하는 말이 없음"
                return None, None
            together = (picked.together[0], list(picked.together[1]), op)
        preset: list[dict] = []
        first_notes: list[str] = []
        if slots.get("table_chosen") and any(len(g.cells) > 1 for g in picked.unsure):
            sub["dynamic"][-1]["cell_llm_skip"] = "고른 표의 칸을 정하지 못함 → 표 안내"
            return None, None
        if picked.unsure:
            # 칸 고르기 LLM 이 못 고른 분류: 묻지 않고 표도 버리지 않는다.
            # 합계로 채우면 비율의 분자까지 합계가 되어 100%가 되므로(통근 중 자가용) 합계가
            # 아니라 첫 후보 칸으로 답하고 후보를 settled 에 남긴다. 후보가 없는 분류면 건너뛴다
            cut = (sub["dynamic"][-1].get("cell_llm") or {}).get("result") == cell_pick.UNSURE_CUT
            if cut or any(not g.cells for g in picked.unsure):
                # 응답이 잘려 아무 정보도 없거나 후보가 없는 분류: 첫 후보를 고를 근거가 없다
                sub["dynamic"][-1]["cell_llm_skip"] = "정하지 못한 분류: " + ", ".join(
                    g.name for g in picked.unsure
                )
                return None, None
            for g in picked.unsure:
                code, name = g.cells[0]
                picked.forced[g.no] = code
                names = " · ".join(n for _, n in g.cells[: dynamic_selection.MAX_ASK_OPTIONS])
                preset.append(
                    {
                        "dim_no": g.no,
                        "col": "item_id" if g.no == 0 else f"c{g.no}_id",
                        "dim_name": g.name,
                        "chosen": code,
                        "options": [[c, n] for c, n in g.cells],
                    }
                )
                first_notes.append(f"{g.name}의 '{names}' 중 {name}으로 답했습니다 (정하지 못함)")
            sub["dynamic"][-1]["cell_llm_first"] = [g.name for g in picked.unsure]
        slots_llm = {
            **slots,
            "read_as": picked.read_as,
            "check_target": False,
            "cells_by_llm": True,
            **({"preset_settled": preset} if preset else {}),
            **({"binding_multi": together} if together else {}),
        }
        lines = [n for n in (notice, picked.notice(), *first_notes) if n]
        if get_settings().binding_use and together is None:
            res, ask = await self.llm_then_binding(entry, q_used, sub, slots_llm, lines, picked)
            if res is not None and res.get("status") == "ok":
                return res, ask
        res, ask = await dynamic_indicator._try(
            tbl_id,
            entry.get("org_id"),
            self.question,
            q_used,
            sub,
            picked.forced,
            slots_llm,
            ". ".join(lines) or None,
            self.semaphore,
        )
        sub["dynamic"][-1]["by"] = dynamic_answer.TOGETHER_BY if together else "cell_llm"
        sub["dynamic"][-1]["read_as"] = [list(p) for p in picked.read_as]
        return res, ask
