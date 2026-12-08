import { describe, expect, it } from "vitest";
import { bundleBody, chartSvg, niceTicks } from "./report";
import type { Report } from "./reports";

const report = (over: Partial<NonNullable<Report["content"]>> = {}): Report => ({
  id: 1, session_id: "A_1", title: "통계 분석 보고서", purpose: null, status: "ready", items: [{ turn_id: 1 }],
  content: {
    summary: [{ text: "요약" }], analysis: [], limits: [],
    items: [{ id: "r1", turn_id: 1, question: "서울 출생아 수", value_text: "12,345명", sources: [] }],
    ...over,
  },
});

describe("보고서 화면 안전", () => {
  it("외부 입력을 HTML로 실행하지 않고 위험한 출처 링크를 제외한다", () => {
    const html = bundleBody(report({
      summary: [{ text: "<script>alert(1)</script>" }],
      items: [{
        id: "r1", turn_id: 1, question: '<img src=x onerror="alert(1)">', value_text: "1명",
        sources: [{ name: "<악성>", basis: '"기준"', url: "javascript:alert(1)" }],
      }],
    }), new Date());
    expect(html).not.toContain("<script>");
    expect(html).not.toContain("<img");
    expect(html).not.toContain("javascript:");
    expect(html).toContain("&lt;script&gt;");
    expect(html).toContain("&lt;악성&gt;");
  });

  it("안전한 출처는 통계표 링크를 단다", () => {
    const html = bundleBody(report({
      items: [{
        id: "r1", turn_id: 1, question: "q", value_text: "1명",
        sources: [{ name: "통계표", basis: "2024년", url: "https://kosis.kr/table" }],
      }],
    }), new Date());
    expect(html).toContain('<a href="https://kosis.kr/table" rel="noopener noreferrer">통계표 보기</a>');
  });
});

describe("보고서 차트", () => {
  it("추이 그래프에서 결측 구간의 선을 연결하지 않는다", () => {
    const svg = chartSvg({
      type: "line", title: "추이", unit: "명", category: "연도",
      rows: [{ label: "2020", value: 10 }, { label: "2021", value: null }, { label: "2022", value: 30 }],
    });
    expect(svg.match(/<polyline /g)).toHaveLength(2);
    expect(svg).not.toContain("NaN");
  });

  it("막대 보기로 요청한 추이를 막대로 보존하고, 음수도 너비가 음수가 되지 않는다", () => {
    const svg = chartSvg({
      type: "line", view: "bar", title: "추이", unit: "명", category: "연도",
      rows: [{ label: "2020", value: 10 }, { label: "2021", value: null }, { label: "2022", value: -5 }],
    });
    expect(svg.match(/<rect /g)).toHaveLength(2);
    expect(svg).not.toContain("<polyline ");
    expect(svg).not.toMatch(/(width|height)="-/);
  });

  it("표로 보기로 요청한 차트는 그리지 않는다 (수치 표가 대신한다)", () => {
    expect(chartSvg({ type: "bar", view: "table", title: "t", unit: "명", category: "지역", rows: [{ label: "서울", value: 1 }] })).toBe("");
  });

  it("지역이 선 색보다 많으면 지역마다 작은 그래프로 그린다 (색을 돌려 쓰지 않는다)", () => {
    const series = Array.from({ length: 8 }, (_, i) => `지역${i}`);
    const svg = chartSvg({
      type: "line", title: "인구", unit: "명", category: "연도", series,
      rows: [2023, 2024].map((y) => ({ label: String(y), value: null, values: series.map((_, i) => y + i) })),
    });
    expect(svg.match(/class="report-cell"/g)).toHaveLength(8);
    expect(svg).toContain("세로축은 지역마다");
  });

  it("비교 · 순위 막대는 한 색, 구성비 조각만 색을 나눈다 (화면 차트와 같음)", () => {
    const rows = [{ label: "가", value: 1 }, { label: "나", value: 2 }];
    const bars = chartSvg({ type: "bar", title: "t", unit: "명", category: "지역", rows });
    expect(new Set(bars.match(/<rect [^>]*fill="([^"]+)"/g)?.map((m) => m.match(/fill="([^"]+)"/)![1])).size).toBe(1);
    const parts = chartSvg({ type: "parts", title: "t", unit: "%", category: "항목", rows });
    expect(new Set(parts.match(/<rect [^>]*fill="([^"]+)"/g)?.map((m) => m.match(/fill="([^"]+)"/)![1])).size).toBe(2);
  });
});

describe("보고서의 새 보기", () => {
  it("산점도는 지역마다 점 하나와 짧은 이름을 그린다", () => {
    const svg = chartSvg({
      type: "scatter", title: "2024년 고령인구 비율 · 합계출산율", unit: "", category: "지역",
      series: ["고령인구 비율", "합계출산율"], units: ["%", "명"],
      rows: [
        { label: "서울특별시", value: null, values: [19.4, 0.58] },
        { label: "부산광역시", value: null, values: [23.9, 0.68] },
        { label: "대구광역시", value: null, values: [null, 0.75] },
      ],
    });
    expect(svg.match(/<circle /g)).toHaveLength(2); // 값이 빠진 지역은 점이 없다
    expect(svg).toContain(">서울<");
    expect(svg).not.toContain("NaN");
  });

  it("증감 보기는 늘어남 · 줄어듦을 다른 색과 부호로 그린다", () => {
    const svg = chartSvg({
      type: "line", view: "change", title: "출생아 수", unit: "명", category: "연도",
      rows: [{ label: "2022", value: 10 }, { label: "2023", value: 7 }, { label: "2024", value: 9 }],
    });
    expect(svg).toContain(">-3<");
    expect(svg).toContain(">+2<");
    expect(new Set(svg.match(/<rect [^>]*fill="([^"]+)"/g)?.map((m) => m.match(/fill="([^"]+)"/)![1])).size).toBe(2);
    expect(svg).not.toMatch(/(width|height)="-/);
  });

  it("지도 보기는 보고서에서 지역별 막대로 그리고 그렇다고 밝힌다", () => {
    const svg = chartSvg({ type: "bar", view: "map", title: "t", unit: "명", category: "지역", rows: [{ label: "서울특별시", value: 1 }] });
    expect(svg).toContain("지도 대신 지역별 막대");
    expect(svg.match(/<rect /g)).toHaveLength(1);
  });
});

describe("지표 여럿을 함께 물은 답", () => {
  it("결과 두 개를 답 하나의 칸에 표 두 개로 그리고 질문 · 출처는 한 번만 쓴다", () => {
    const html = bundleBody(report({
      items: [
        { id: "r1", turn_id: 7, question: "서울 출생아 수랑 1인 가구 수", value_text: "47,445명",
          figure: { kind: "value", label: "2020년 서울특별시 출생아 수", value: 47445, unit: "명" },
          sources: [{ name: "출처", basis: "2020년" }] },
        { id: "r2", turn_id: 7, question: "서울 출생아 수랑 1인 가구 수", value_text: "1,390,701가구",
          figure: { kind: "value", label: "2020년 서울특별시 1인가구", value: 1390701, unit: "가구" },
          sources: [{ name: "출처", basis: "2020년" }] },
      ],
    }), new Date());
    expect(html.match(/<section class="result">/g)).toHaveLength(1);
    expect(html.match(/<table>/g)).toHaveLength(2);
    expect(html).toContain("<h4>2020년 서울특별시 출생아 수</h4>");
    expect(html.match(/서울 출생아 수랑 1인 가구 수/g)).toHaveLength(1);
  });
});

describe("보고서의 남녀 그래프", () => {
  const base = {
    title: "2025년 전국 연령대별 남녀 인구", unit: "명", category: "연령대", series: ["남자", "여자"],
    rows: [{ label: "0~4세", value: 5, values: [3, 2] }, { label: "5~9세", value: 9, values: [4, 5] }],
  };
  const bars = (svg: string) => [...svg.matchAll(/<rect x="([\d.]+)" y="[\d.]+" width="([\d.]+)" height="(?:15|16|20)"/g)].map((m) => [Number(m[1]), Number(m[2])]);

  it("피라미드는 남녀를 가운데에서 마주 놓고, 나이가 많은 쪽이 위다", () => {
    const svg = chartSvg({ ...base, type: "pyramid", views: ["pyramid", "bar", "stack", "table"] });
    const [men, women] = bars(svg);
    expect(men[0] + men[1]).toBeLessThan(women[0]);
    expect(svg.indexOf("5~9세")).toBeLessThan(svg.indexOf("0~4세"));
  });

  it("누적은 여자를 남자 뒤에 잇고 합을 쓴다", () => {
    const svg = chartSvg({ ...base, type: "group", view: "stack" });
    const [men, women] = bars(svg);
    expect(women[0]).toBeCloseTo(men[0] + men[1] + 2);
    expect(svg).toContain(">9</text>");
  });

  it("묶음 막대는 값이 없는 쪽을 그리지 않는다", () => {
    const rows = [{ label: "서울특별시", value: null, values: [18.7, null] }];
    const svg = chartSvg({ ...base, rows, type: "group", unit: "%", views: ["bar", "table"] });
    expect(bars(svg)).toHaveLength(1);
    expect(svg).not.toContain("NaN");
  });
});

describe("기준선 (chart.refs: 평균 · 중앙값 등)", () => {
  const bar = {
    type: "bar" as const, title: "시도별 비율", unit: "%", category: "지역",
    rows: [{ label: "가", value: 10 }, { label: "나", value: 30 }],
  };
  it("가로 막대에 점선과 이름, 아래에 값 줄을 그린다", () => {
    const svg = chartSvg({ ...bar, refs: [{ label: "평균", value: 20 }, { label: "중앙값", value: 21 }] });
    expect(svg.match(/stroke-dasharray="5 4"/g)).toHaveLength(2);
    expect(svg).toContain(">평균</text>");
    expect(svg).toContain("기준선: 평균 20% · 중앙값 21%");
  });
  it("기준선 값이 막대보다 크면 축을 늘린다 (선이 그림 밖으로 나가지 않음)", () => {
    // 막대 축: x(n) = 150 + n / 최댓값 × 500. 기준선 60이 최댓값이 되어 축 끝(650)에 놓인다
    const svg = chartSvg({ ...bar, refs: [{ label: "목표", value: 60 }] });
    expect(svg).toContain('<line x1="650" y1="15" x2="650"');
  });
  it("기준선이 없으면 아무것도 덧붙이지 않는다", () => {
    expect(chartSvg(bar)).not.toContain("기준선");
  });
});

describe("단위가 값 앞에 오는 꼴 ('100명당 0.49')", () => {
  it("보고서 기준선 줄도 단위를 값 앞에 둔다", () => {
    const svg = chartSvg({
      type: "bar", title: "조혼인율", unit: "천명당", category: "지역",
      rows: [{ label: "가", value: 4.2 }, { label: "나", value: 3.1 }], refs: [{ label: "전국", value: 3.8 }],
    });
    expect(svg).toContain("기준선: 전국 천명당 3.8");
    expect(svg).not.toContain("3.8천명당");
  });
});

describe("인사이트 보고서의 예측 · 검정 결과", () => {
  const insight = (analysis: unknown[]) =>
    bundleBody(
      report({
        kind: "insight", topic: "서울 인구", insights: [], data: [],
        ...({ analysis } as unknown as Partial<NonNullable<Report["content"]>>),
      }),
      new Date(),
    );

  it("근거 자료 앞에 제목 · 표 · 그림 · 주의를 싣는다", () => {
    const html = insight([{
      title: "분포 모양 검정", kind: "distribution_fit", question: "서울 인구 정규분포인가",
      rows: [["p", "< 0.001", "<b>정규분포 아님</b>"]], caveats: ["건수가 커서 p는 참고로만"], svg: "<svg></svg>",
    }]);
    expect(html.indexOf("<h2>예측 · 검정 결과</h2>")).toBeLessThan(html.indexOf("<h2>근거 자료</h2>"));
    expect(html).toContain("분포 모양 검정");
    expect(html).toContain("&lt;b&gt;정규분포 아님&lt;/b&gt;");
    expect(html).toContain('class="analysis-svg"');
    expect(html).toContain("건수가 커서 p는 참고로만");
    expect(html).not.toContain("실제 값 아님");
  });

  it("예측은 실제 값이 아님을 제목 옆에 밝힌다", () => {
    expect(insight([{ title: "2030년 인구 예측", kind: "forecast", rows: [] }])).toContain("실제 값 아님 — 지난 추세로 예측");
  });

  it("검정 · 예측이 없으면 절을 만들지 않는다", () => {
    expect(insight([])).not.toContain("예측 · 검정 결과");
  });
});

describe("검정 결과 이름", () => {
  it("같은 검정이 여럿이면 결과 이름(label)으로 가른다", () => {
    const html = bundleBody(
      report({
        kind: "insight", topic: "서울 인구", insights: [], data: [],
        ...({ analysis: [
          { title: "분포 모양 검정", label: "남자 연령 분포", kind: "distribution_fit", rows: [] },
          { title: "분포 모양 검정", label: "여자 연령 분포", kind: "distribution_fit", rows: [] },
        ] } as unknown as Partial<NonNullable<Report["content"]>>),
      }),
      new Date(),
    );
    expect(html).toContain('<span class="analysis-label">남자 연령 분포</span>');
    expect(html).toContain('<span class="analysis-label">여자 연령 분포</span>');
  });
});

describe("인사이트 보고서 블록 (사용자가 원한 모양)", () => {
  it("뜻을 제목으로, 숫자 근거를 그 아래에 · 질문 문구는 싣지 않는다", () => {
    const html = bundleBody(
      report({
        kind: "insight", title: "마포구 가구와 인구",
        blocks: [
          { type: "text", text: "인구와 1인가구가 다르게 움직였습니다.", refs: ["i1"] },
          { type: "insight", n: 1, id: "i1", headline: "인구가 줄어도 1인가구는 늘었습니다", statement: "1인가구 +17.1%, 총인구 -3.5%" },
          { type: "heading", text: "결론" },
          { type: "list", items: [{ text: "두 지표가 반대로 움직였습니다.", refs: ["i1"] }] },
        ],
        insights: [], data: [{ label: "마포구 1인가구 수", cells: [{ where: "마포구 2024", text: "82,000가구" }] }],
        missing: ["주택 수"],
      }),
      new Date(),
    );
    expect(html).toContain("<h1>마포구 가구와 인구</h1>");
    expect(html.indexOf("인구가 줄어도 1인가구는 늘었습니다")).toBeLessThan(html.indexOf("근거 · 1인가구 +17.1%"));
    expect(html).toContain('<h2>결론</h2>');
    expect(html).toContain('(인사이트 1)');
    expect(html).toContain("더 보면 좋을 자료");
    expect(html).not.toContain("대화에서 물은 것");
  });

  it("12/07 전 보고서(blocks 없음)도 인사이트 문장을 싣는다", () => {
    const html = bundleBody(
      report({ kind: "insight", topic: "옛 주제", insights: [{ id: "i1", kind: "change", statement: "A가 늘었습니다." }], data: [] }),
      new Date(),
    );
    expect(html).toContain("<h1>옛 주제</h1>");
    expect(html).toContain("A가 늘었습니다.");
  });
});

describe("인사이트 보고서 그래프 (12/08)", () => {
  const chart = (over: Record<string, unknown> = {}) => ({
    type: "bar", title: "시도별 인구", category: "지역", unit: "명",
    rows: [{ label: "서울특별시", value: 10 }, { label: "부산광역시", value: 5 }], ...over,
  }) as never;
  const insight = (items: Report["items"]): Report => ({
    id: 1, session_id: "A_1", title: "t", purpose: null, status: "ready", items,
    content: { kind: "insight", title: "제목", blocks: [], insights: [], data: [] } as never,
  });

  it("담은 답마다 그래프를 질문과 함께 그리고, 여러 그래프 · 표 보기도 처리한다", () => {
    const html = bundleBody(insight([
      { turn_id: 1, snapshot: { question: "시도별 인구는?", chart: chart() } },
      { turn_id: 2, snapshot: { question: "두 그래프", chart: chart({ title: "첫째" }), charts: [chart({ title: "첫째" }), chart({ title: "둘째" })] } },
      { turn_id: 3, snapshot: { question: "표로 본 답", chart: chart({ view: "table" }) } },
    ]), new Date("2026-12-08T00:00:00Z"));
    expect(html).toContain("<h2>그래프</h2>");
    expect(html).toContain("시도별 인구는?");
    expect(html).toContain("첫째");
    expect(html).toContain("둘째");
    expect(html).not.toContain("표로 본 답");
  });

  it("그래프가 없으면 그래프 절을 두지 않는다", () => {
    expect(bundleBody(insight([{ turn_id: 1, snapshot: { question: "q" } }]), new Date())).not.toContain("<h2>그래프</h2>");
  });

  it("지도 보기는 불러 둔 경계로 지도를 그리고, 없으면 막대로 대신한다", () => {
    const shape = { level: "시도", viewBox: "0 0 10 10", source: "출처 SGIS", regions: [
      { code: "11", name: "서울특별시", d: "M0 0L1 1Z" }, { code: "21", name: "부산광역시", d: "M2 2L3 3Z" }, { code: "29", name: "광주광역시", d: "M4 4L5 5Z" },
    ] } as never;
    const map = chart({ view: "map", map: { level: "시도", rows: [{ label: "서울특별시", value: 10 }, { label: "부산광역시", value: 5 }] } });
    const drawn = chartSvg(map, { 시도: shape });
    expect(drawn).toContain('class="report-map"');
    expect(drawn.match(/<path /g)?.length).toBe(3);
    expect(drawn).toContain("자료 없음"); // 광주는 값이 없어 범례에 '자료 없음'
    expect(drawn).toContain("출처 SGIS");
    expect(drawn).not.toContain("style=");
    expect(chartSvg(map)).toContain("지도 대신 지역별 막대");
  });
});

describe("보고서 그래프 바탕 · 격자 (12/08)", () => {
  it("막대 · 추이 그래프에 화면처럼 바탕 판과 보기 좋은 눈금의 격자선을 그린다", () => {
    const bar = chartSvg({ type: "bar", title: "인구", category: "지역", unit: "명", rows: [{ label: "서울", value: 940 }, { label: "부산", value: 330 }] } as never);
    expect(bar).toContain('class="chart-panel"');
    expect(bar).toContain('stroke="#e1e9df"');
    expect(bar).toContain(">500<");
    const line = chartSvg({ type: "line", title: "추이", category: "연도", unit: "명", rows: [{ label: "2020", value: 10 }, { label: "2024", value: 40 }] } as never);
    expect(line).toContain('class="chart-panel"');
    expect(line).toContain(">20<");
  });

  it("눈금은 1 · 2 · 2.5 · 5 간격으로 값 범위를 바깥에서 덮는다", () => {
    expect(niceTicks(0, 940)).toEqual([0, 200, 400, 600, 800, 1000]);
    expect(niceTicks(-30, 50)).toEqual([-40, -20, 0, 20, 40, 60]);
  });
});
