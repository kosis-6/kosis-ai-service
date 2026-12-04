import { describe, expect, it } from "vitest";
import { splitAnswer } from "../answer/Answer";
import {
  DOWN_STEPS,
  LINE_COLORS,
  MAP_STEPS,
  MAX_OVERLAP,
  NO_DATA,
  UP_STEPS,
  binOf,
  changeRows,
  changeUnit,
  chartViews,
  difference,
  mapName,
  mapScale,
  quantileBreaks,
  shortRegion,
  PART_COLORS,
  axisTick,
  changeText,
  fitsLabel,
  formatValue,
  labelWidth,
  pairRows,
  panels,
  pyramidRows,
  pyramidStep,
  rowLabel,
  seriesMax,
  seriesRows,
  shortUnit,
  withUnit,
} from "./chartFormat";

describe("차트 숫자", () => {
  it("값은 자릿수 쉼표로, 없으면 줄표", () => {
    expect(formatValue(9331828)).toBe("9,331,828");
    expect(formatValue(0.581)).toBe("0.581");
    expect(formatValue(null)).toBe("–");
  });
  it("짧은 단위만 값 옆에 붙인다", () => {
    expect(withUnit(23.9, "%")).toBe("23.9%");
    expect(withUnit(238317, "명")).toBe("238,317명");
    expect(withUnit(0.581, "가임여성 1명당 명")).toBe("0.581");
    expect(shortUnit(null)).toBe("");
  });
  it("축 눈금은 만 이상이 있는 축에서만 줄여 쓴다", () => {
    expect(axisTick(20000, 60000)).toBe("2만");
    expect(axisTick(500, 900)).toBe("500");
    expect(axisTick(0.5, 1.2)).toBe("0.5");
  });
  it("연도 행은 '년'을 붙인다", () => {
    expect(rowLabel({ category: "연도" }, { label: "2024" })).toBe("2024년");
    expect(rowLabel({ category: "지역" }, { label: "서울특별시" })).toBe("서울특별시");
  });
  it("이름 칸은 가장 긴 이름에 맞추되 넓이를 제한한다", () => {
    expect(labelWidth([{ label: "서울특별시" }])).toBe(73);
    expect(labelWidth([{ label: "가".repeat(40) }])).toBe(168);
    expect(labelWidth([])).toBe(48);
  });
  it("구성비 색은 서버가 보내는 조각 수(6개)만큼 있고, 좁은 조각에는 글자를 넣지 않는다", () => {
    expect(PART_COLORS).toHaveLength(6);
    expect(fitsLabel(8.96)).toBe(false);
    expect(fitsLabel(19.44)).toBe(true);
  });
});

describe("여러 꺾은선", () => {
  const chart = {
    series: ["서울특별시", "부산광역시"],
    rows: [
      { label: "2022", value: null, values: [0.59, null] },
      { label: "2023", value: null, values: [0.55, -0.66] },
    ],
  };
  it("행을 연도와 지역별 칸(s0, s1)으로 바꾸고, 없는 값은 비운다", () => {
    expect(seriesRows(chart)).toEqual([
      { year: 2022, s0: 0.59, s1: null },
      { year: 2023, s0: 0.55, s1: -0.66 },
    ]);
  });
  it("축 눈금은 모든 지역 값 중 가장 큰 절댓값으로 정한다", () => {
    expect(seriesMax(chart)).toBe(0.66);
  });
  it("선 색은 서버가 보내는 선 수(6개)만큼 있다", () => {
    expect(LINE_COLORS).toHaveLength(6);
  });
});

describe("답변 나누기", () => {
  it("첫 문단은 말풍선, 나머지에서 출처 줄은 뺀다", () => {
    const answer = [
      "2024년 부산광역시의 고령인구 비율은 23.9%입니다.",
      "",
      "※ 계산식: 65세 이상 인구 ÷ 총인구 × 100",
      "출처: 국가데이터처, 주민등록인구 (DT_1B04006)",
      "통계표: https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_1B04006",
    ].join("\n");
    expect(splitAnswer(answer)).toEqual({
      lead: "2024년 부산광역시의 고령인구 비율은 23.9%입니다.",
      detail: "※ 계산식: 65세 이상 인구 ÷ 총인구 × 100",
    });
  });
  it("한 문단뿐이면 나머지는 없다", () => {
    expect(splitAnswer("지역별 인구통계 질문에만 답할 수 있습니다.")).toEqual({
      lead: "지역별 인구통계 질문에만 답할 수 있습니다.",
      detail: "",
    });
  });
});

describe("지역마다 작은 그래프", () => {
  const chart = {
    series: ["서울", "세종"],
    rows: [
      { label: "2018", value: null, values: [100, null] },
      { label: "2019", value: null, values: [90, 30] },
      { label: "2020", value: null, values: [95.5, 33] },
    ],
  };

  it("지역마다 연도별 점과 처음 대비 마지막 증감률을 만든다", () => {
    const [seoul, sejong] = panels(chart);
    expect(seoul.points.map((p) => p.value)).toEqual([100, 90, 95.5]);
    expect(seoul.change).toBe(-4.5);
    expect(sejong.change).toBe(10);
    expect(changeText(seoul.change)).toBe("-4.5%");
    expect(changeText(sejong.change)).toBe("+10%");
    expect(changeText(null)).toBe("");
  });

  it("겹쳐 그리는 선은 색 개수까지", () => {
    expect(MAX_OVERLAP).toBe(LINE_COLORS.length);
  });
});

describe("새 보기 도우미", () => {
  it("보기 목록은 서버가 정한 것을 따르고, 없으면 예전처럼 종류로 정한다", () => {
    expect(chartViews({ type: "bar", views: ["bar", "map", "table"] })).toEqual(["bar", "map", "table"]);
    expect(chartViews({ type: "line" })).toEqual(["line", "bar", "table"]);
    expect(chartViews({ type: "line", series: Array.from({ length: MAX_OVERLAP + 1 }, (_, i) => String(i)) })).toEqual(["line", "table"]);
    expect(chartViews({ type: "parts" })).toEqual(["bar", "table"]);
  });

  it("증감은 해마다 앞 해 대비, 지역별 꺾은선은 처음 대비 마지막 해 (큰 순)", () => {
    const single = changeRows({ rows: [{ label: "2022", value: 0.1 }, { label: "2023", value: 0.3 }, { label: "2024", value: null }] });
    expect(single).toEqual([
      { label: "2023", value: 0.2, from: "2022", to: "2023" }, // 부동소수 오차 없이
      { label: "2024", value: null, from: "2023", to: "2024" },
    ]);
    const multi = changeRows({
      series: ["서울", "부산"],
      rows: [
        { label: "2020", value: null, values: [10, 5] },
        { label: "2021", value: null, values: [8, null] },
        { label: "2022", value: null, values: [9, 9] },
      ],
    });
    expect(multi.map((r) => [r.label, r.value])).toEqual([["부산", 4], ["서울", -1]]);
    expect(changeUnit("%")).toBe("%p");
    expect(changeUnit("명")).toBe("명");
    expect(difference(23.9, 19.4)).toBe(4.5);
  });

  it("지도 색은 값 수가 비슷하게 나뉜 구간의 한 색 진하기", () => {
    const values = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];
    const breaks = quantileBreaks(values, 5);
    expect(breaks).toEqual([3, 5, 7, 9]);
    expect(binOf(1, breaks)).toBe(0);
    expect(binOf(9, breaks)).toBe(4);
    const scale = mapScale(values, "명");
    expect(scale.diverging).toBe(false);
    expect(scale.color(10)).toBe(MAP_STEPS[4]);
    expect(scale.color(null)).toBe(NO_DATA);
    expect(scale.legend).toHaveLength(5);
    // 값 종류가 적으면 구간도 적고 진한 쪽 단계를 쓴다
    expect(mapScale([5, 5, 9], "명").legend.map((l) => l.color)).toEqual(MAP_STEPS.slice(3));
  });

  it("늘고 준 값의 지도는 줄어듦 파랑 · 늘어남 빨강 (0이 가운데)", () => {
    const scale = mapScale([-30, -10, 5, 20, 40], "명");
    expect(scale.diverging).toBe(true);
    expect(scale.color(-30)).toBe(DOWN_STEPS[1]);
    expect(scale.color(5)).toBe(UP_STEPS[0]);
    expect(scale.color(40)).toBe(UP_STEPS[1]);
    expect(scale.color(0)).toBe(NO_DATA);
  });

  it("예전 지역 이름은 지도 이름으로, 이름표는 짧게", () => {
    expect(mapName("강원도")).toBe("강원특별자치도");
    expect(mapName("전라북도 전주시")).toBe("전북특별자치도 전주시");
    expect(mapName("경상북도 군위군")).toBe("대구광역시 군위군");
    expect(mapName("경상북도 포항시")).toBe("경상북도 포항시");
    expect(shortRegion("서울특별시")).toBe("서울");
    expect(shortRegion("경기도 수원시")).toBe("수원시");
    expect(shortRegion("세종특별자치시")).toBe("세종");
  });
});

describe("남녀 막대 · 인구 피라미드", () => {
  const rows = [
    { label: "0~4세", value: 5, values: [3, 2] },
    { label: "5~9세", value: null, values: [4, null] },
  ];
  it("한 행에 남녀 값과 합을 담고, 없는 값은 비운다", () => {
    expect(pairRows({ rows })).toEqual([
      { label: "0~4세", s0: 3, s1: 2, total: 5 },
      { label: "5~9세", s0: 4, s1: null, total: null },
    ]);
  });
  it("피라미드는 나이가 많은 쪽이 위, 남자는 왼쪽(음수)", () => {
    expect(pyramidRows({ rows }).map((r) => [r.label, r.s0, r.s1])).toEqual([
      ["5~9세", -4, null],
      ["0~4세", -3, 2],
    ]);
  });
  it("피라미드 가로축은 한쪽 두 칸에 가장 긴 막대가 들어간다", () => {
    expect(pyramidStep(2_177_711)).toBe(1_200_000);
    expect(pyramidStep(3_470)).toBe(2_000);
    expect(pyramidStep(10)).toBe(5);
    expect(pyramidStep(0)).toBe(1);
    for (const max of [1, 7, 99, 1234, 56789]) expect(pyramidStep(max) * 2).toBeGreaterThanOrEqual(max);
  });
});
