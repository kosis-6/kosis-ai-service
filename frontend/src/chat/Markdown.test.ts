import { describe, expect, it } from "vitest";
import { blocks, plain } from "./Markdown";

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
      { kind: "ul", items: [{ text: "2024년 기준" }, { text: "주민등록인구" }] },
    ]);
  });

  it("구분 줄이 없는 | 줄은 문단으로 둔다", () => {
    expect(blocks("a | b |")).toEqual([{ kind: "p", lines: ["a | b |"] }]);
  });

  it("바깥 | 가 없는 표와 대시 하나짜리 구분 줄도 표로 본다", () => {
    expect(blocks(["항목 | 값 | 뜻", "-|-|-", "p | 0.001 | 유의"].join("\n"))).toEqual([
      { kind: "table", head: ["항목", "값", "뜻"], rows: [["p", "0.001", "유의"]] },
    ]);
    expect(blocks(["| 항목 | 값 |", "|-|-|", "| 평균 | 45.7 |"].join("\n"))).toEqual([
      { kind: "table", head: ["항목", "값"], rows: [["평균", "45.7"]] },
    ]);
  });

  it("들여쓴 줄은 앞 항목의 하위 목록", () => {
    const text = ["- 모양", "  - 왜도 -0.03", "  - 첨도 -0.78", "- 결론"].join("\n");
    expect(blocks(text)).toEqual([
      {
        kind: "ul",
        items: [
          { text: "모양", sub: { kind: "ul", items: [{ text: "왜도 -0.03" }, { text: "첨도 -0.78" }] } },
          { text: "결론" },
        ],
      },
    ]);
  });

  it("가로줄(---)은 표 구분 줄이 아니다", () => {
    expect(blocks(["제목", "---"].join("\n"))).toEqual([{ kind: "p", lines: ["제목", "---"] }]);
  });
});

describe("plain", () => {
  it("미리보기용으로 마크다운 기호를 걷어 낸다", () => {
    expect(plain("**세종**(1.028)과 *전남*, `p`, [KOSIS](https://kosis.kr)")).toBe("세종(1.028)과 전남, p, KOSIS");
    expect(plain(["| 순위 | 시도 |", "|---|---|", "| 1 | 세종 |"].join("\n"))).toBe("순위 · 시도\n1 · 세종");
    expect(plain("## 결론\n- 5 * 3 = 15")).toBe("결론\n5 * 3 = 15");
  });
});
