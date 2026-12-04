import { describe, expect, it } from "vitest";
import type { MapShape } from "../maps";
import { bundleBody, mapLevels } from "./report";
import { axisTicks, chartSvg } from "./reportChart";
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

  const square = (code: string, name: string, x: number) => ({ code, name, d: `M${x} 0L${x + 10} 0 ${x + 10} 10 ${x} 10Z` });
  const sido: MapShape = {
    level: "시도", viewBox: "0 0 100 100", source: "행정경계 출처",
    regions: [square("11", "서울특별시", 0), square("26", "부산광역시", 20), square("51", "강원특별자치도", 40)],
  };
  const map = { level: "시도" as const, rows: [{ label: "서울특별시", value: 5 }, { label: "강원도", value: 2 }] };
  const mapped = { type: "bar" as const, view: "map" as const, title: "t", unit: "명", category: "지역", rows: map.rows, map };

  it("지도 보기는 지역마다 칠한 지도로 그리고, 값이 없는 지역과 경계 출처를 밝힌다", () => {
    const svg = chartSvg(mapped, { 시도: sido });
    expect(svg.match(/<path /g)).toHaveLength(3);
    expect(svg).toContain("강원특별자치도: 2 명"); // 예전 이름도 지금 지도의 자리에
    expect(svg).toContain("자료 없음");
    expect(svg).toContain("행정경계 출처");
  });

  it("지도 경계를 불러오지 못하면 지역별 막대로 그린다", () => {
    const svg = chartSvg(mapped);
    expect(svg).not.toContain("<path ");
    expect(svg.match(/<rect /g)).toHaveLength(2);
  });

  it("지도로 그릴 그래프가 있을 때만 그 경계를 먼저 불러오게 한다", () => {
    expect(mapLevels(report({ charts: [mapped, mapped] }))).toEqual(["시도"]);
    expect(mapLevels(report({ charts: [{ ...mapped, view: "bar" }] }))).toEqual([]);
  });

  const shares = { type: "parts" as const, title: "구성비", unit: "%", category: "항목", count_unit: "가구", rows: [{ label: "1인", value: 60, count: 6 }, { label: "2인", value: 40, count: 4 }] };

  it("원그래프로 본 구성비는 원그래프로, 막대로 본 구성비는 나눈 막대 하나로 그린다", () => {
    const pie = chartSvg({ ...shares, view: "pie" });
    expect(pie.match(/<circle /g)).toHaveLength(2);
    expect(pie).toContain("60% · 6가구");
    const bar = chartSvg(shares);
    expect(bar).not.toContain("<circle ");
    expect(bar.match(/height="44" fill/g)).toHaveLength(2);
  });

  it("항목이 많은 구성비를 원그래프로 보면 묶은 조각으로 그린다", () => {
    const rows = Array.from({ length: 7 }, (_, i) => ({ label: `${i + 1}인`, value: 100 / 7 }));
    const pie = [{ label: "1인", value: 60 }, { label: "그 밖 6개", value: 40 }];
    const svg = chartSvg({ ...shares, type: "bar", view: "pie", rows, pie, note: "전체 7개 중 일부만 그렸습니다." });
    expect(svg.match(/<circle /g)).toHaveLength(2);
    expect(svg).toContain("그 밖 6개");
    expect(svg).not.toContain("일부만");
  });

  it("한 조각이 100%인 원그래프도 그린다", () => {
    const svg = chartSvg({ ...shares, view: "pie", rows: [{ label: "전체", value: 100 }] });
    expect(svg.match(/<circle /g)).toHaveLength(1);
    expect(svg).not.toContain("NaN");
  });

  it("꺾은선의 세로축은 값의 범위에 맞추고, 막대의 세로축은 0부터 둔다", () => {
    expect(axisTicks([9_267_084, 9_857_426], false)[0]).toBeGreaterThan(9_000_000);
    expect(axisTicks([9_267_084, 9_857_426], true)[0]).toBe(0);
    expect(axisTicks([0.632, 0.836], false).every((t) => String(t).length <= 5)).toBe(true);
    expect(axisTicks([3, 3], false).length).toBeGreaterThan(1);
  });
});

describe("보고서의 전체 요약", () => {
  it("제목 다음에 개요와 전체 요약을 두고, 비교 그래프를 결과별 내용 앞에 싣는다", () => {
    const html = bundleBody(report({
      scope: [{ name: "대상 지역", value: "서울 · 부산" }],
      overview: [{ text: "첫 문장입니다." }, { text: "둘째 문장입니다." }],
      charts: [{ type: "bar", title: "총인구 비교", unit: "명", category: "지역", rows: [{ label: "서울", value: 2 }, { label: "부산", value: 1 }] }],
    }), new Date());
    const order = ["서울 · 부산", "<h2>전체 요약</h2>", "첫 문장입니다. 둘째 문장입니다.", "<h2>핵심 수치</h2>", "<h2>주요 결과</h2>", "총인구 비교", "<h2>결과별 내용</h2>"].map((t) => html.indexOf(t));
    expect(order).not.toContain(-1);
    expect(order).toEqual([...order].sort((a, b) => a - b));
  });

  it("전체 요약이 없는 예전 보고서도 그대로 열린다", () => {
    const html = bundleBody(report(), new Date());
    expect(html).not.toContain("전체 요약");
    expect(html).toContain("<h2>요약</h2>");
  });

  it("지역이 아닌 칸끼리 견준 결과는 그 분류 이름으로 표를 만들고, 핵심 수치에 1위를 쓴다", () => {
    const figure = { kind: "compare", label: "2025년 전국 1인 가구", unit: "가구", axis: "연령대", rows: [{ label: "20대", value: 3 }, { label: "70세 이상", value: 5 }] };
    const html = bundleBody(report({ items: [{ id: "r1", turn_id: 1, question: "q", figure }] }), new Date());
    expect(html).toContain("<th>연령대</th>");
    expect(html).toContain("<dd>1위 70세 이상 5가구</dd>");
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
