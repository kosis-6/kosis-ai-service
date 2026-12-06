"""세 워크플로우(기존 · 대화 계층 · askflow)와 통합안 그림 네 장을 SVG로 만든다.

python docs/three_workflows_draw.py docs/  →  three_workflows_{1..4}_*.svg
PNG 는 Edge headless 로 찍는다 (같은 폴더의 three_workflows_png.sh).
"""

import sys
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
FONT = "'Malgun Gothic','Noto Sans KR',sans-serif"
ARROW = "#5d5570"

KIND = {  # 바탕, 테두리, 굵기, 점선
    "llm": ("#ffd9e0", "#e0809a", 1.6, False),
    "code": ("#f3f0fa", "#8a7aaa", 1.6, False),
    "rule": ("#ffe8d4", "#d4782a", 2.2, False),
    "end": ("#ffffff", "#222222", 2.0, False),
    "answer": ("#e1f4e5", "#3e9a55", 2.2, False),
    "missing": ("#f4f4f4", "#9a9a9a", 1.6, True),
    # 통합안: 어디서 가져오나
    "conv": ("#e2eeff", "#3b78c4", 2.0, False),
    "askflow": ("#e1f4e5", "#3e9a55", 2.0, False),
    "legacy": ("#ffe8d4", "#d4782a", 2.0, False),
    "new": ("#fff4c2", "#c9a000", 2.2, False),
    "drop": ("#f4f4f4", "#9a9a9a", 1.4, True),
}


class Fig:
    def __init__(self, w, h, title, subtitle=""):
        self.w, self.h, self.parts, self.nodes = w, h, [], {}
        self.text(28, 40, title, 22, True, "#222", "start")
        if subtitle:
            self.text(28, 66, subtitle, 14, False, "#555", "start")

    def text(self, x, y, s, size=14, bold=False, color="#222", anchor="middle", deco=""):
        weight = 700 if bold else 400
        self.parts.append(
            f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{color}" '
            f'text-anchor="{anchor}" font-family="{FONT}"{deco}>{escape(s)}</text>'
        )

    def band(self, x, y, w, h, label, fill="#faf8fd", stroke="#cfc6e0"):
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="1.4" stroke-dasharray="6 4"/>'
        )
        self.text(x + 14, y + 22, label, 13, True, "#6a5f80", "start")

    def node(self, key, cx, cy, w, h, title, subs=(), kind="code", tag=None, strike=False):
        fill, stroke, sw, dashed = KIND[kind]
        x, y = cx - w / 2, cy - h / 2
        dash = ' stroke-dasharray="6 4"' if dashed else ""
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="{sw}"{dash}/>'
        )
        lines = [(title, True, 15)] + [(s, False, 12.5) for s in subs]
        heights = [21] + [18] * len(subs)
        top = cy - sum(heights) / 2 - 4
        deco = ' text-decoration="line-through"' if strike else ""
        for (s, bold, size), step in zip(lines, heights, strict=True):
            top += step
            color = "#222" if bold else "#444"
            self.text(cx, top, s, size, bold, "#777" if strike else color, deco=deco)
        if tag:
            tw = 12 + 12.5 * len(tag)
            self.parts.append(
                f'<rect x="{x + w - tw - 6}" y="{y - 22}" width="{tw}" height="20" rx="10" '
                f'fill="#fff" stroke="{stroke}" stroke-width="1.2"/>'
            )
            self.text(x + w - tw / 2 - 6, y - 7, tag, 11.5, True, stroke)
        self.nodes[key] = (cx, cy, w, h)

    def at(self, key, side):
        cx, cy, w, h = self.nodes[key]
        return {
            "top": (cx, cy - h / 2),
            "bottom": (cx, cy + h / 2),
            "left": (cx - w / 2, cy),
            "right": (cx + w / 2, cy),
        }[side]

    def edge(self, pts, label=None, lpos=None, dashed=False, color=ARROW, anchor="start"):
        pts = [self.at(*p) if isinstance(p[0], str) else p for p in pts]
        d = "M " + " L ".join(f"{x},{y}" for x, y in pts)
        dash = ' stroke-dasharray="6 4"' if dashed else ""
        self.parts.append(
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.8"{dash} '
            f'marker-end="url(#arr)"/>'
        )
        if label:
            lx, ly = lpos or ((pts[-2][0] + pts[-1][0]) / 2 + 8, (pts[-2][1] + pts[-1][1]) / 2)
            for i, line in enumerate(label.split("\n")):
                self.text(lx, ly + i * 16, line, 12.5, False, "#5d5570", anchor)

    def warn(self, key, s, side="left"):
        x, y = self.at(key, side)
        if side == "left":
            self.text(x - 14, y + 5, s, 12.5, True, "#c0392b", "end")
        else:
            self.text(x + 14, y + 5, s, 12.5, True, "#c0392b", "start")

    def legend(self, y, items):
        x = 28
        for kind, name in items:
            fill, stroke, sw, dashed = KIND[kind]
            dash = ' stroke-dasharray="4 3"' if dashed else ""
            self.parts.append(
                f'<rect x="{x}" y="{y - 13}" width="26" height="18" rx="5" fill="{fill}" '
                f'stroke="{stroke}" stroke-width="{sw}"{dash}/>'
            )
            self.text(x + 34, y + 1, name, 13, False, "#333", "start")
            x += 46 + 13.5 * len(name)

    def save(self, name):
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
            f'viewBox="0 0 {self.w} {self.h}">'
            '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" '
            f'markerHeight="8" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
            f'fill="{ARROW}"/></marker></defs>'
            f'<rect width="{self.w}" height="{self.h}" fill="#ffffff"/>' + "".join(self.parts) + "</svg>"
        )
        (OUT / name).write_text(svg, encoding="utf-8")


# ── 1. 기존 Workflow ──────────────────────────────────────────────────
f = Fig(1100, 1120, "① 기존 Workflow", "질문 해석과 흐름을 코드 규칙이 정한다 · develop")
C = 470
f.node("q", C, 110, 300, 44, "사용자 질문", kind="end")
f.node("rep", C, 190, 360, 52, "보고서 요청인가", ["report_router.wants · 정규식"], kind="rule")
f.node("turn", C, 300, 420, 92, "요청 종류 정하기  turn_dispatch._turn",
       ["new · change · chart · summary · reply · unclear · report", "if 57개 · 출구 32개",
        "이어 묻기 규칙 98개 · 해석 정규식 362개"], kind="rule")
f.node("chart", 900, 230, 270, 52, "차트 모양만 바꾸기", ["차트 단어 정규식 · 40자 이하만"], kind="rule")
f.node("other", 900, 310, 270, 52, "요약 · 인사 · 범위 밖", ["정해 둔 안내 문구"], kind="rule")
f.node("clar", 900, 390, 270, 52, "되묻기", ["이어 묻기 복원 실패 시에도"], kind="rule")
f.edge([("turn", "right"), (800, 300), (800, 230), ("chart", "left")])
f.edge([("turn", "right"), ("other", "left")])
f.edge([("turn", "right"), (800, 300), (800, 390), ("clar", "left")])
f.node("sep", C, 420, 380, 52, "질문 나누기  separate_measures", ["연도 · 지역만 나눈 질문에 넘김"], kind="rule")
f.band(200, 470, 540, 430, "검색 그래프 (LangGraph)")
f.node("und", C, 530, 380, 52, "질문 이해", ["HCX · 지표 · 지역 · 시점 슬롯"], kind="llm")
f.node("fix", C, 610, 380, 52, "사전 · 규칙 보정", ["일상어 사전 (강아지→개) · 코드 보정"], kind="rule")
f.node("ret", C, 690, 380, 52, "통계표 검색", ["글자 규칙 + 표 벡터"], kind="code")
f.node("rev", C, 770, 380, 52, "표 · 칸 고르기", ["llm_pick"], kind="llm")
f.node("calc", C, 850, 380, 52, "조회 · 계산 · 판정", ["merge · settle · judge"], kind="code")
f.node("tpl", C, 950, 400, 52, "코드 템플릿 답 + 자동 차트", ["charts.build: 결과 모양 보고 무조건"], kind="rule")
f.node("ans", C, 1040, 300, 44, "답", kind="answer")
for a, b in [("q", "rep"), ("rep", "turn"), ("turn", "sep"), ("sep", "und"), ("und", "fix"),
             ("fix", "ret"), ("ret", "rev"), ("rev", "calc"), ("calc", "tpl"), ("tpl", "ans")]:
    f.edge([(a, "bottom"), (b, "top")])
f.warn("turn", "한계 1·2·3: 틀 밖의 말은 맴돎")
f.warn("sep", "아파트 조건 빠짐")
f.warn("fix", "한계 4: 단어 하나에 지표가 바뀜")
f.warn("tpl", "한계 5: 딱딱한 답 · 차트 판단 없음")
f.legend(1095, [("llm", "LLM"), ("code", "코드"), ("rule", "규칙으로 정함 (문제 지점)"),
                ("answer", "답")])
f.save("three_workflows_1_legacy.svg")

# ── 2. 대화 계층 ──────────────────────────────────────────────────────
f = Fig(1100, 875, "② 대화 계층", "LLM이 말을 이해하고 도구를 고른다 · 엔진은 기존 것을 그대로 부름 · exp/conversation-agent-1205")
C = 470
f.node("q", C, 115, 440, 52, "사용자 말", ["+ 앞 대화 요약 6턴 + 오늘 날짜"], kind="end")
f.node("main", C, 215, 440, 70, "Main LLM",
       ["JSON으로 행동 고르기 (call · answer) · 최대 4번", "이어 묻기 · 새 질문 · 다시 쓰기 · 복합 질문 나누기"], kind="llm")
f.node("direct", 900, 215, 250, 62, "답 쓰기", ["인사 · 소개는 도구 없이 바로", "도구 결과가 오면 그것만 근거로"], kind="llm")
f.edge([("main", "right"), ("direct", "left")], "answer", (722, 205), anchor="middle")
Y = 380
f.node("qs", 200, Y, 250, 62, "query_statistics", ["혼자 읽히는 질문 1문장", "시점 · 모호한 지역 그대로"], kind="code")
f.node("ld", 450, Y, 220, 62, "lookup_definition", ["산출식 + 지표 사전"], kind="code")
f.node("rr", 680, Y, 210, 62, "reuse_last_result", ["앞 엔진 세션 (출처 · 요약)"], kind="code")
f.node("mc", 910, Y, 230, 62, "make_chart", ["결과 id · 모양 · 기간 · 겹침", "값은 엔진 결과에서만"], kind="code")
for k in ("qs", "ld", "rr", "mc"):
    f.edge([("main", "bottom"), (f.at(k, "top")[0], 290), (k, "top")])
f.text(C + 12, 304, "call (독립 요청은 동시에)", 12.5, False, "#5d5570", "start")
f.node("eng", 200, 510, 290, 92, "기존 엔진 전체",
       ["ask_session.handle (새 세션)", "검색 · 칸 · 계산 · 판정", "엔진 안 규칙 · 사전은 그대로"], kind="rule")
f.edge([("qs", "bottom"), ("eng", "top")])
f.warn("eng", "한계 4 남음", "right")
f.edge([("eng", "left"), (30, 510), (30, 215), ("main", "left")], dashed=True)
f.text(40, 170, "도구 결과를 붙여 다시 판단 (최대 4번)", 12.5, False, "#5d5570", "start")
f.node("chk", C, 640, 440, 62, "숫자 대조 (코드)",
       ["답의 숫자가 도구 결과 · 앞 대화 · 질문에 있는가", "없으면 다시 쓰기 1번 → 그래도면 엔진 답"], kind="code")
f.edge([("direct", "right"), (1060, 215), (1060, 640), ("chk", "right")], "answer", (1000, 600), anchor="end")
f.node("ans", C, 760, 360, 62, "답 + 차트",
       ["LLM이 쓴 답은 말풍선에 전부", "차트는 make_chart를 불렀을 때만"], kind="answer")
f.edge([("chk", "bottom"), ("ans", "top")])
f.legend(850, [("llm", "LLM"), ("code", "코드"), ("rule", "기존 규칙이 남은 곳"), ("answer", "답")])
f.save("three_workflows_2_conversation.svg")

# ── 3. askflow ────────────────────────────────────────────────────────
f = Fig(1100, 1060, "③ askflow (세진님)", "엔진을 다시 짬: 판단은 LLM, 코드는 고치지 않고 이유를 돌려준다 · exp/askflow-redesign-1205")
C = 430
f.node("q", C, 110, 380, 52, "질문", ["+ 앞에서 되물은 것 (pending)"], kind="end")
f.node("route", C, 200, 380, 56, "① 갈래 나누기  route", ["수치 · 표 안내 / 되묻기 / 거절 3종"], kind="llm")
f.node("stop1", 870, 200, 260, 52, "되묻기 · 거절 → 끝", ["인사 · 인과 · 범위 밖도 여기서"], kind="end")
f.edge([("route", "right"), ("stop1", "left")])
f.node("search", C, 300, 380, 62, "② 검색  search",
       ["LLM이 검색어로 다시 씀 (사전 펼치기 끔)", "기존 검색 10 + bge-m3 임베딩 10"], kind="llm")
f.node("pick", C, 400, 380, 56, "③ 표 고르기  pick", ["중심 표 1 + 다음 후보 5"], kind="llm")
f.node("stop2", 870, 400, 260, 44, "범위 밖 → 끝", kind="end")
f.edge([("pick", "right"), ("stop2", "left")])
f.node("plan", 330, 510, 240, 62, "④ 계산 계획  plan", ["필요한 값 · 연산 단계", "시점은 정해진 꼴 (last_year)"], kind="llm")
f.node("pchk", 640, 510, 260, 62, "계획 검사 (코드)", ["비율 합산 · 단순 평균 금지", "질문에 없는 연도 · 후보 밖 표"], kind="code")
f.edge([("plan", "right"), ("pchk", "left")])
f.edge([(640, 541), (640, 575), (330, 575), ("plan", "bottom")], "이유 붙여 다시 (최대 3번)", (400, 593), dashed=True)
f.node("cells", 330, 660, 240, 62, "⑤ 칸 고르기  cells", ["값마다 실제 DB 칸", "고른 표 → 후보 5 → 재검색"], kind="llm")
f.node("cchk", 640, 660, 260, 62, "칸 검사 (코드)", ["이름 → 코드 · 상위 · 하위 겹침", "안 정한 축 · 오래된 표"], kind="code")
f.edge([("cells", "right"), ("cchk", "left")])
f.edge([(640, 691), (640, 725), (330, 725), ("cells", "bottom")], "다시 고름", (400, 743), dashed=True)
f.warn("cells", "외국인 도시별 실패 지점")
f.node("comp", C, 820, 380, 62, "⑥ 계산  compute (코드만)", ["조회 · 단위 · 반올림 · 연산 48개", "숫자는 여기서만 만든다"], kind="code")
f.node("facts", C, 920, 520, 56, "facts", ["값 · 단위 · 시점 · 지역 · 출처 · 계산식 · 바꾼 조건(changed) · 빠진 것(missing)"], kind="answer")
f.node("miss", 870, 920, 260, 56, "⑦ 답 쓰기 · ⑧ 판정", ["멀티턴 · /ask 연결도 아직 없음"], kind="missing")
f.edge([("facts", "right"), ("miss", "left")], dashed=True)
f.edge([("q", "bottom"), ("route", "top")])
f.edge([("route", "bottom"), ("search", "top")])
f.edge([("search", "bottom"), ("pick", "top")])
f.edge([("pick", "bottom"), (330, 450), ("plan", "top")])
f.edge([(640, 575), (720, 575), (720, 610), (330, 610), ("cells", "top")])
f.edge([(640, 725), (720, 725), (720, 770), (C, 770), ("comp", "top")])
f.edge([("comp", "bottom"), ("facts", "top")])
f.legend(1030, [("llm", "LLM"), ("code", "코드"), ("end", "끝"), ("answer", "결과"), ("missing", "아직 없음")])
f.save("three_workflows_3_askflow.svg")

# ── 4. 통합안 ─────────────────────────────────────────────────────────
f = Fig(1300, 1320, "④ 통합안: 대화는 대화 계층, 엔진은 askflow, 지식 · 정확성은 기존에서",
        "색 = 어디서 가져오나 · A~E = 잇는 지점")
C = 420
f.node("q", C, 120, 440, 52, "사용자 말", ["+ 앞 대화 + 오늘 날짜"], kind="end")
f.node("main", C, 220, 480, 92, "대화 계층 LLM",
       ["이어 묻기 · 새 질문 · 다시 쓰기 · 조건 유지한 채 나누기",
        "되묻기 · 표 안내 · 인사 · 인과 · 범위 밖 (엔진 route 전부)",
        "엔진에 보낼 질문을 끝까지 정리해서 한 문장으로"], kind="conv", tag="대화 계층")
f.edge([("q", "bottom"), ("main", "top")])
f.edge([("main", "bottom"), (C, 330)],
       "A  최종 정리된 1문장\n표 조회 · 계산 질문만\n지역 확정 · 시점은 그대로",
       (C - 14, 286), anchor="end")
f.band(150, 330, 540, 470, "엔진 = askflow (갈래 나누기 없음)")
# 지역 확정 도구: LLM은 사용자가 쓴 말을 넘기고, 공식 이름은 코드가 준다
f.node("region", 1005, 345, 390, 70, "resolve_region (지역 확정 · 코드)",
       ["말한 그대로 → 공식 이름 1개 / 후보 여럿 / 없음", "LLM은 지역 이름을 직접 쓰지 않음"],
       kind="new", tag="새로 + 기존 자료")
f.edge([("region", "left"), (740, 345), (740, 250), (660, 250)], "①", (748, 300), dashed=False)
f.node("search", C, 398, 440, 56, "검색",
       ["LLM 검색어 재작성 + 기존 검색 + 임베딩"], kind="askflow", tag="askflow")
f.node("pick", C, 480, 440, 50, "표 고르기", ["중심 표 1 + 후보 5"], kind="askflow", tag="askflow")
f.node("plan", C, 565, 440, 56, "계획 ⇄ 계획 검사", ["이유를 돌려줘 다시 · 시점 꼴은 코드가 계산"], kind="askflow", tag="askflow")
f.node("cells", C, 655, 440, 62, "칸 고르기 ⇄ 칸 검사",
       ["+ 지역 연혁 · 옛 이름 맞춤 (바꾼 조건에 기록)", "+ '하위 전부'는 코드가 펼침"], kind="askflow", tag="askflow + 기존")
f.node("comp", C, 750, 440, 56, "계산 (코드만)", ["연산 48개 · 단위 보정 · 반올림"], kind="askflow", tag="askflow + 기존")
for a, b in [("search", "pick"), ("pick", "plan"), ("plan", "cells"), ("cells", "comp")]:
    f.edge([(a, "bottom"), (b, "top")])
f.edge([(C, 330), ("search", "top")])
# 표 안내: 대화 계층이 검색 · 표 고르기까지만 부른다
f.edge([("main", "left"), (130, 220), (130, 480), ("pick", "left")], dashed=True)
f.text(20, 392, "표 안내", 12.5, True, "#5d5570", "start")
f.text(20, 409, "검색 · 표 고르기", 12.5, False, "#5d5570", "start")
f.text(20, 426, "까지만 부름", 12.5, False, "#5d5570", "start")
f.edge([("comp", "bottom"), (C, 860)],
       "B  facts (shown · changed · missing)\n    / 못 찾음 · 부족한 조건 (예: 시도 단위까지만)", (C + 14, 818))
f.node("write", C, 895, 440, 62, "답 쓰기 (LLM)", ["facts만 보고 씀 · 템플릿은 대체 답으로만"], kind="conv", tag="대화 계층")
f.node("check", C, 1010, 480, 90, "검사 (코드)",
       ["숫자 대조: 답의 숫자가 facts에 있는가", "조건 대조: 물은 지역 · 시점 · 대상이 facts에 있는가",
        "공개: changed · missing을 답에 밝혔는가"], kind="new", tag="대화 계층 + 새로")
f.node("chart", C, 1125, 440, 56, "make_chart (필요할 때만)", ["결과 id → 기존 charts · reshape 재사용"], kind="conv", tag="대화 계층 + 기존")
f.node("ans", C, 1215, 360, 44, "답 + 차트", kind="answer")
f.edge([("write", "bottom"), ("check", "top")])
f.edge([("check", "bottom"), ("chart", "top")], "D  조회 결과 id로 그리기\n(값은 결과에서만)", (C - 14, 1070), anchor="end")
f.edge([("chart", "bottom"), ("ans", "top")])
f.edge([("check", "left"), (135, 1010), (135, 895), ("write", "left")], dashed=True)
f.text(20, 940, "E  못 맞추면", 12.5, True, "#5d5570", "start")
f.text(20, 957, "다시 쓰기", 12.5, False, "#5d5570", "start")
f.text(20, 974, "→ 밝히고 답", 12.5, False, "#5d5570", "start")
# 지식: 이어지는 엔진 단계와 같은 높이
KX = 1005
f.band(790, 420, 440, 520, "지식 자료 (기존) → LLM에게 참고로")
f.node("k3", KX, 480, 390, 50, "통계 기준 설명", ["catalog_notes (기준일 · 대상)"], kind="legacy")
f.node("k1", KX, 565, 390, 56, "지표 사전 · 산출식", ["mart.indicator_dict · indicators"], kind="legacy")
f.node("k2", KX, 655, 390, 62, "지역 연혁 · 옛 이름 · 별칭",
       ["강원도→강원특별자치도 · 전라북도→전북특별자치도", "region_map · preprocess_regions · slots"], kind="legacy")
f.node("k5", KX, 750, 390, 56, "단위 보정", ["unit_fixes"], kind="legacy")
f.text(KX, 815, "사전이 LLM 판단을 덮어쓰지 않는다", 13, True, "#d4782a")
f.text(KX, 835, "(문지기 → 참고 자료)", 13, False, "#d4782a")
f.edge([("k2", "right"), (1245, 655), (1245, 345), ("region", "right")], dashed=True, color="#d4782a")
for k, e in [("k3", "pick"), ("k1", "plan"), ("k2", "cells"), ("k5", "comp")]:
    f.edge([(k, "left"), (e, "right")], dashed=True, color="#d4782a")
f.text(728, 645, "C ②", 14, True, "#d4782a")
f.edge([("k1", "right"), (1260, 565), (1260, 220), ("main", "right")], "개념 설명", (1110, 212),
       dashed=True, color="#d4782a")
# 뺄 것
f.band(790, 960, 440, 290, "뺄 것 (기존)", "#f7f7f7", "#bbbbbb")
for i, (t, s) in enumerate([
    ("요청 종류 7개 · _turn 분기 · 이어 묻기 규칙 98개", "→ 대화 계층"),
    ("해석 정규식 362개 · 차트 단어 정규식", "→ 대화 계층"),
    ("질문 나누기 separate_measures", "→ 조건 유지한 채 대화 계층이 나눔"),
    ("일상어 사전 · 단어 바꿔 끼우기 (코드 보정)", "→ LLM이 검색어를 다시 씀"),
    ("자동 차트 · 코드 템플릿 답", "→ make_chart · 대체 답으로만"),
]):
    f.text(812, 1000 + i * 48, t, 13, True, "#777", "start", ' text-decoration="line-through"')
    f.text(812, 1018 + i * 48, s, 12.5, False, "#555", "start")
f.legend(1290, [("conv", "대화 계층"), ("askflow", "askflow"), ("legacy", "기존 (지식 · 정확성)"),
                ("new", "새로 만듦"), ("drop", "뺄 것")])
f.save("three_workflows_4_integration.svg")
print("ok")
