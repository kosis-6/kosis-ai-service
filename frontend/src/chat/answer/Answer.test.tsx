import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { AskResponse } from "../../api/types";
import { Answer, answerParts, splitNotes, withoutCalculationNotes } from "./Answer";

function render(data: AskResponse, busy = false) {
  return renderToStaticMarkup(
    <Answer data={data} busy={busy} onSend={vi.fn()} onOthers={vi.fn()} onAskAgain={vi.fn()} />,
  );
}

const base: AskResponse = {
  status: "clarify_question", answer: "이사 범위를확인할게요.", parsed: {}, result: {}, sources: [],
};

describe("질문 의미 확인", () => {
  it("이사 범위 선택지를 표시하고 처리 중이면 비활성화한다", () => {
    const data: AskResponse = {
      ...base,
      clarification: {
        kind: "move_scope", prompt: base.answer,
        options: ["지역 안에서의 이사도 포함", "지역 밖으로 나간 이사만"],
      },
    };
    const html = render(data, true);
    expect(html).toContain("지역 안에서의 이사도 포함");
    expect(html).toContain("지역 밖으로 나간 이사만");
    expect(html.match(/disabled=""/g)).toHaveLength(2);
  });

  it("보고서에 담을 답 고르기는 여러 개를 고른 뒤 한 번에 보낸다", () => {
    const html = render({
      ...base, status: "report", answer: "어떤 내용을 보고서에 담을까요?",
      clarification: {
        kind: "report_choice", prompt: "어떤 내용을 보고서에 담을까요?",
        options: ["서울 고령인구 비율", "부산 고령인구 비율"], multiple: true,
      },
    });
    expect(html.match(/aria-pressed="false"/g)).toHaveLength(2);
    expect(html).toContain("여러 개를 함께 고를 수 있어요.");
    expect(html).toContain("모두 고르기");
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>담을 내용을 고르세요<\/button>/);
  });

  it("여러 개 고르기가 아닌 선택지는 누르면 바로 보낸다", () => {
    const html = render({
      ...base, status: "report", answer: "담을까요?",
      clarification: { kind: "report_choice", prompt: "담을까요?", options: ["담기", "그만두기"] },
    });
    expect(html).not.toContain("aria-pressed");
    expect(html).not.toContain("담을 내용을 고르세요");
  });

  it("지역 이름을 묻는 경우 임의의 선택지를 만들지 않는다", () => {
    const html = render({
      ...base, answer: "어느 지역인가요?",
      clarification: { kind: "local_region", prompt: "어느 지역인가요?", options: [] },
    });
    expect(html).toContain("어느 지역인가요?");
    expect(html).not.toContain("<button");
  });
});

it("답마다 보고서 버튼을 두지 않는다 (보고서는 대화창 [보고서]에서 답을 골라 만든다)", () => {
  const data: AskResponse = {
    status: "ok", answer: "인구는 10명입니다.", parsed: {}, sources: [],
    result: { status: "ok", value: 10 }, reportable: true, turn_id: 1,
  };
  expect(render(data)).not.toContain("보고서");
});

describe("직전 답을 다시 쓰는 응답", () => {
  const chart = { type: "line" as const, title: "출생아 수", unit: "명", category: "연도", rows: [] };
  const answer = "핵심 문장입니다.\n\n- 2020년: 1명\n출처: 통계청 (기준)";
  const data: AskResponse = {
    status: "ok", answer, parsed: {}, sources: [], chart, result: { status: "ok", reused: true },
  };

  it("더 자세히(detail)는 차트가 있어도 수치와 계산식을 펼친다", () => {
    expect(render(data)).not.toContain("open=\"\"");
    expect(render({ ...data, request_type: "detail" })).toContain("open=\"\"");
  });

  it("출처(source)는 말풍선의 통계표 주소를 링크로 만든다", () => {
    const html = render({
      ...data, chart: null, request_type: "source",
      answer: "직전 답은 아래 통계표의 수치로 만들었습니다.\n통계표: https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_X",
    });
    expect(html).toContain("href=\"https://kosis.kr/statHtml/statHtml.do?orgId=101&amp;tblId=DT_X\"");
    expect(html).not.toContain("수치와 계산식 보기");
  });

  it("인사(chat)는 말풍선만 보여 준다", () => {
    const html = render({ ...data, status: "chat", request_type: "chat", chart: null, answer: "네. 이어서 질문해 주세요." });
    expect(html).toContain("네. 이어서 질문해 주세요.");
    expect(html).not.toContain("보고서 보기");
  });
});

describe("보고서 제안 칩 · 에이전트가 만든 보고서", () => {
  const ok: AskResponse = {
    status: "ok", answer: "서울 1인 가구는 1명입니다.", parsed: {}, sources: [], result: { status: "ok", value: 1 },
    report_offer: { topic: "서울특별시 1인 가구 수", count: 3 },
  } as AskResponse;
  const with_ = (d: AskResponse, extra: object) => renderToStaticMarkup(
    <Answer data={d} busy={false} onSend={vi.fn()} onOthers={vi.fn()} onAskAgain={vi.fn()} {...extra} />,
  );

  it("[보고서]를 쓸 수 있을 때만 만들기 · 고르기 · 괜찮아요 칩을 보여 준다", () => {
    const html = with_(ok, { onReport: vi.fn() });
    for (const word of ["서울특별시 1인 가구 수", "3개로 보고서를 만들까요?", "만들기", "고르기", "괜찮아요"]) {
      expect(html).toContain(word);
    }
    expect(with_(ok, {})).not.toContain("만들까요");
  });

  it("에이전트가 만든 보고서는 [보고서 보기]로 앱 안에서 연다 (만들기 전이면 버튼 없음)", () => {
    const made = { ...ok, report_offer: null, status: "report", request_type: "report", answer: "만들었어요." } as AskResponse;
    expect(with_({ ...made, report: { id: 1, status: "ready" } } as AskResponse, { onShowReport: vi.fn() })).toContain("보고서 보기");
    expect(with_({ ...made, report: { id: 1, status: "draft" } } as AskResponse, { onShowReport: vi.fn() })).not.toContain("보고서 보기");
  });

  it("새 질문이 거절돼도 함께 생성한 보고서와 요약을 표시한다", () => {
    const html = with_({
      ...ok,
      report_offer: null,
      status: "no_region_level",
      request_type: "new",
      answer: "앞에서 본 내용입니다.\n\n읍면동 단위로는 이 통계가 집계되지 않습니다.",
      report_ref: { id: 5, status: "ready" },
      talk_summary: { answer: "앞에서 본 내용입니다.", first: "summary", asked: "해운대동 혼인 건수" },
    }, { onShowReport: vi.fn() });
    expect(html).toContain("앞에서 본 내용입니다.");
    expect(html).toContain("읍면동 단위");
    expect(html).toContain("보고서 보기");
  });
});

describe("※ 안내는 답 본문과 떼어 따로 보여 준다", () => {
  it("※ 줄만 안내 목록으로 옮기고 본문은 그대로 둔다", () => {
    expect(splitNotes("부산 인구는 줄었습니다.\n- 매년 감소\n※ 주민등록 기준입니다.\n※ 2025년이 최근입니다.")).toEqual({
      body: "부산 인구는 줄었습니다.\n- 매년 감소",
      notes: ["주민등록 기준입니다.", "2025년이 최근입니다."],
    });
    expect(splitNotes("※ 안내만 있음")).toEqual({ body: "", notes: ["안내만 있음"] });
  });

  it("요약 답의 ※ 안내가 말풍선 본문이 아니라 안내 목록에 들어간다", () => {
    const html = render({
      status: "ok", request_type: "summary", parsed: {}, result: {}, sources: [],
      answer: "부산광역시의 총인구는 감소했습니다.\n※ 총인구는 주민등록에 올라 있는 내국인 수입니다.",
    });
    expect(html).toContain('<ul class="answer-notes"><li>총인구는 주민등록에 올라 있는 내국인 수입니다.</li></ul>');
    expect(html).not.toContain("※");
  });
});

describe("답 본문: 핵심 문장 · 들여쓴 목록 · 수치 형광펜", () => {
  const busan =
    "부산광역시의 출생아 수는 2021년 14,446명, 2025년 14,010명입니다. 2021년 대비 436명 감소했습니다(증감률 -3.02%). 출생아 수는 2023년까지 감소하다가 이후 증가했습니다.";

  it("첫 수치 문장을 핵심으로, 나머지 문장을 목록으로 나눈다 (소수점에서는 나누지 않는다)", () => {
    expect(answerParts(busan)).toEqual({
      preface: [],
      lead: "부산광역시의 출생아 수는 2021년 14,446명, 2025년 14,010명입니다.",
      points: ["2021년 대비 436명 감소했습니다(증감률 -3.02%).", "출생아 수는 2023년까지 감소하다가 이후 증가했습니다."],
    });
  });

  it("수치 앞의 대신 답한다는 안내는 앞 안내로 두고, '- ' 줄은 목록으로 잇는다", () => {
    expect(answerParts("표에 33~38세 구간이 없어 가장 가까운 35~39세 값으로 답합니다.\n2025년 서울의 35~39세 인구는 23,825명입니다.\n- 매년 감소했습니다.")).toEqual({
      preface: ["표에 33~38세 구간이 없어 가장 가까운 35~39세 값으로 답합니다."],
      lead: "2025년 서울의 35~39세 인구는 23,825명입니다.",
      points: ["매년 감소했습니다."],
    });
  });

  it("단위가 붙은 수치만 칠하고 연도 · 나이 · '1명당'은 칠하지 않는다", () => {
    const html = render({ status: "ok", parsed: {}, result: {}, sources: [], answer: busan });
    const marked = [...html.matchAll(/<mark class="num">([^<]*)<\/mark>/g)].map((m) => m[1]);
    expect(marked).toEqual(["14,446명", "14,010명", "436명", "-3.02%"]);
    const rate = render({ status: "ok", parsed: {}, result: {}, sources: [], answer: "65세 이상 가임여성 1명당 0.721명입니다." });
    expect([...rate.matchAll(/<mark class="num">([^<]*)<\/mark>/g)].map((m) => m[1])).toEqual(["0.721명"]);
  });
});

describe("표 안내는 항상 (새 흐름)", () => {
  const card = (tbl_id: string, tbl_nm: string) => ({
    tbl_id, tbl_nm, org_nm: "기관", survey_nm: "조사", period: "2000~2024", url: "https://kosis.kr/x",
  });
  it("답하지 못한 답에도 고른 표와 다른 후보 버튼을 보인다", () => {
    const html = render({
      status: "failed", answer: "값을 낼 수 없었습니다.", parsed: {}, result: {}, sources: [],
      tables: { status: "ok", recommendations: [card("T1", "귀화 표"), card("T2", "국적 취득 표")] },
    });
    expect(html).toContain("관련 통계표");
    expect(html).toContain("귀화 표");
    expect(html).toContain("다른 통계표 1개 더 보기");
  });
  it("수치 답은 쓴 표 카드 뒤에 관련 통계표 버튼을 둔다", () => {
    const html = render({
      status: "ok", answer: "인구는 10명입니다.", parsed: {}, result: {}, sources: [],
      tables: { status: "ok", recommendations: [card("T1", "쓴 표")], related: [card("T2", "후보 표")] },
    });
    expect(html).toContain("이 수치의 통계표");
    expect(html).toContain("관련 통계표 1개 보기");
  });
});

describe("자기 점검 · 검정 그림 (새 흐름)", () => {
  const ok: AskResponse = { status: "ok", answer: "고친 답 10명입니다.", parsed: {}, result: {}, sources: [] };
  it("고친 답이면 위에 안내와 접힌 처음 답을 보인다", () => {
    const html = render({ ...ok, reflection: { note: "앗, 연도를 잘못 봤어요. 다시 계산했습니다.", first_text: "처음 답 9명입니다." } });
    expect(html).toContain("앗, 연도를 잘못 봤어요");
    expect(html).toContain("처음 답 보기");
    expect(html).toContain("처음 답 9명입니다.");
  });
  it("검정 결과는 p값 · 귀무가설 · 그림(img) · 주의를 보인다", () => {
    const html = render({ ...ok, analysis: [{ title: "추세 검정", h0: "추세 없음", p: 0.0002, alpha: 0.05, how: "맨-켄달", caveats: ["전수 자료라 p값은 참고"], svg: "<svg><script>x()</script></svg>" }] });
    expect(html).toContain("p &lt; 0.001");
    expect(html).toContain("귀무가설: 추세 없음");
    expect(html).toContain('<img class="analysis-svg"');
    expect(html).not.toContain("<script>");
    expect(html).toContain("전수 자료라 p값은 참고");
  });
});

it("자기 점검 번호가 있으면 첫 답을 먼저 그리고 그 아래에 '점검 중'을 띄운다", () => {
  const html = render({ status: "ok", answer: "첫 답 10명입니다.", parsed: {}, result: {}, sources: [], reflect_id: "abc" });
  expect(html.indexOf("첫 답 10명입니다.")).toBeLessThan(html.indexOf("답을 한 번 더 점검하고 있어요"));
});

it("예/아니요 결론 문장은 숫자가 없어도 핵심 문장으로 (작은 앞 안내로 두지 않음)", () => {
  const parts = answerParts("아니요, 두 지역 모두 출생아 수는 줄었지만 혼인 건수는 늘었습니다. 춘천시는 출생아 수가 26명 줄었습니다.");
  expect(parts.preface).toEqual([]);
  expect(parts.lead).toBe("아니요, 두 지역 모두 출생아 수는 줄었지만 혼인 건수는 늘었습니다.");
  expect(parts.points).toEqual(["춘천시는 출생아 수가 26명 줄었습니다."]);
  expect(answerParts("표에 해당 구간이 없어 가까운 구간으로 답합니다. 인구는 10명입니다.").preface).toHaveLength(1);
});

describe("출처 + 이렇게 구했어요 한 카드 (통합판 provenance)", () => {
  const card = { tbl_id: "T2", tbl_nm: "주민등록 표", org_nm: "행정안전부", survey_nm: "주민등록인구현황", period: "2008~2026", url: "https://kosis.kr/x" };
  const t1 = { id: "T1", name: "고령자 표", org: "국가데이터처", survey: "인구총조사", url: "https://kosis.kr/t1" };
  const prov = {
    id: "S2", kind: "lookup" as const, input: "전라남도 노인 인구 비율",
    values: [
      {
        id: "old", asked_period: "최신", read_periods: ["2025년"], cells: ["전라남도 · 2025년 = 485,330명"], more: 0,
        table: t1, item: "인구",
        axes: [{ axis: "행정구역", cells: ["전라남도"] }, { axis: "연령", cells: ["65~69세", "70~74세", "75~79세", "외 5개"] }],
      },
      { id: "all", asked_period: "최신", read_periods: [], cells: [], more: 0, not_found: true },
    ],
    steps: [{ id: "s1", n: 1, op: "ratio", op_ko: "비율", goal: "고령인구 비율", args: { scale: 100 }, in: [{ kind: "value" as const, n: 1 }, { kind: "value" as const, n: 2 }], result: ["전라남도 · 2025년 = 27.29%"], more: 0 }],
    changed: ["all: 최신 달 202611 값이 없어 연간 최신 2025년 값"],
  };
  const ok = (extra = {}) => render({
    status: "ok", answer: "27.29%입니다.", parsed: {}, result: {}, sources: [],
    tables: { status: "ok", recommendations: [card] }, provenance: [prov], ...extra,
  });
  it("쓴 표를 모두 왼쪽에, 값 → 계산 → 결과를 오른쪽에 한 카드로", () => {
    const html = ok();
    expect(html).toContain("ribbon");
    expect(html).toContain("이 수치의 통계표 2개");
    expect(html).toContain("고령자 표");
    expect(html).toContain("주민등록 표");
    expect(html).toContain("인구 · 전라남도 · 65~69세, 70~74세 외 6개");
    expect(html).toContain("485,330명");
    expect(html).toContain("찾지 못함");
    expect(html).toContain("① ÷ ② × 100");
    expect(html).toContain("27.29%");
    expect(html).not.toContain("LLM 목표");
    expect(html).toContain("② 최신 달 202611 값이 없어 연간 최신 2025년 값");
    expect(html).toContain("자세히 보기");
    expect(html).not.toContain("함께 쓴 통계표");
  });
  it("못 냈거나 되물은 답에도 같은 카드 (기록에 표가 있으면 그 표만)", () => {
    const html = render({
      status: "clarify", answer: "총인구를 찾지 못했어요.", parsed: {}, result: {}, sources: [],
      tables: { status: "ok", recommendations: [card] }, provenance: [prov],
    });
    expect(html).toContain("관련 통계표");
    expect(html).toContain("고령자 표");
    expect(html).not.toContain("주민등록 표");
  });
  it("연이은 값의 합은 범위로 (①~④ 합)", () => {
    const v = (id: string) => ({ id, asked_period: "최신", read_periods: [], cells: ["1"], more: 0, item: id });
    const html = render({
      status: "ok", answer: "합 4", parsed: {}, result: {}, sources: [],
      provenance: [{ id: "S1", kind: "lookup", values: ["a", "b", "c", "d"].map(v), steps: [{ id: "s1", n: 1, op: "add", op_ko: "더하기", in: [1, 2, 3, 4].map((n) => ({ kind: "value" as const, n })), result: ["4"], more: 0 }] }],
    });
    expect(html).toContain("①~④ 합");
  });
  it("기록이 없으면 표 카드만 그대로", () => {
    const html = render({
      status: "ok", answer: "10명입니다.", parsed: {}, result: {}, sources: [],
      tables: { status: "ok", recommendations: [card] },
    });
    expect(html).not.toContain("ribbon");
    expect(html).toContain("이 수치의 통계표");
  });
  const withNotes = "고령인구 비율은 27.29%입니다.\n\n**계산 기준**\n- 고령인구 비율: 65세 이상 인구 ÷ 총인구 × 100\n\n※ 인구총조사 기준입니다.";
  it("카드가 계산을 보여 주면 답 끝의 계산 기준은 화면에서 뺀다 (※ 안내는 그대로)", () => {
    const html = ok({ answer: withNotes, full_answer: true });
    expect(html).not.toContain("계산 기준");
    expect(html).not.toContain("65세 이상 인구 ÷ 총인구");
    expect(html).toContain("27.29%");
    expect(html).toContain("인구총조사 기준입니다.");
  });
  it("카드가 없거나 카드에 계산이 없으면 계산 기준을 그대로 보인다", () => {
    const plain = render({ status: "ok", answer: withNotes, full_answer: true, parsed: {}, result: {}, sources: [] });
    expect(plain).toContain("계산 기준");
    const lookupOnly = ok({ answer: withNotes, full_answer: true, provenance: [{ ...prov, steps: [] }] });
    expect(lookupOnly).toContain("계산 기준");
  });
  it("계산 기준 묶음만 떼고 앞뒤 글은 그대로 둔다", () => {
    expect(withoutCalculationNotes(withNotes)).toBe("고령인구 비율은 27.29%입니다.\n\n※ 인구총조사 기준입니다.");
    expect(withoutCalculationNotes("27.29%입니다.\n\n**계산 기준**\n- 비율: ① ÷ ②")).toBe("27.29%입니다.");
    expect(withoutCalculationNotes("27.29%입니다.")).toBe("27.29%입니다.");
  });
});
