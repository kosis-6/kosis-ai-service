import { describe, expect, it } from "vitest";
import { chartSvg, stillHtml } from "./report";

describe("채팅 화면 차트를 뜬 그림 (12/10)", () => {
  it("범례 색 표시는 SVG 색 막대로 바꾸고 style · 말풍선 자리는 지운다", () => {
    const node =
      '<ul class="parts-legend chart-legend"><li><span class="line-key" style="background: rgb(36, 89, 65);"></span>서울특별시</li></ul>' +
      '<div class="recharts-wrapper" style="width: 720px"><svg width="720" height="248"><path stroke="#245941"></path></svg>' +
      '<div class="recharts-tooltip-wrapper" style="visibility: hidden"></div></div>';
    const html = stillHtml(node);
    expect(html).toContain('<svg class="key-svg key-line"');
    expect(html).toContain('fill="rgb(36, 89, 65)"');
    expect(html).not.toContain("style=");
    expect(html).not.toContain("recharts-tooltip-wrapper");
    expect(html).toContain("서울특별시");
  });

  it("떠 둔 그림이 있으면 그 그림을, 없으면 보고서 그림(SVG)을 쓴다", () => {
    const chart = { type: "line", title: "고령인구 비율", unit: "%", rows: [{ label: "2021", value: 16.8 }, { label: "2025", value: 20.4 }] } as never;
    const shots = new Map([[chart, '<svg data-shot="1"></svg>']]);
    expect(chartSvg(chart, {}, shots)).toContain('class="chart-shot"');
    expect(chartSvg(chart, {}, shots)).toContain('data-shot="1"');
    expect(chartSvg(chart)).not.toContain("chart-shot");
  });
});
