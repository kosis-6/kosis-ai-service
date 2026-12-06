import { describe, expect, it } from "vitest";
import { blocks } from "./Markdown";

describe("blocks", () => {
  it("표 · 목록 · 문단을 나눈다", () => {
    const text = [
      "고령인구 비율이 가장 높은 곳은 **부산광역시**입니다.",
      "",
      "| 지역 | 고령인구 비율 | 높은 순위 |",
      "|---|---|---|",
      "| 부산광역시 | 23.2% | 1위 |",
      "| 대구광역시 | 19.9% | 2위 |",
      "",
      "- 2024년 기준",
      "- 주민등록인구",
    ].join("\n");
    expect(blocks(text)).toEqual([
      { kind: "p", lines: ["고령인구 비율이 가장 높은 곳은 **부산광역시**입니다."] },
      {
        kind: "table",
        head: ["지역", "고령인구 비율", "높은 순위"],
        rows: [
          ["부산광역시", "23.2%", "1위"],
          ["대구광역시", "19.9%", "2위"],
        ],
      },
      { kind: "ul", items: ["2024년 기준", "주민등록인구"] },
    ]);
  });

  it("구분 줄이 없는 | 줄은 문단으로 둔다", () => {
    expect(blocks("a | b |")).toEqual([{ kind: "p", lines: ["a | b |"] }]);
  });
});
