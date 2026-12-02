import { describe, expect, it } from "vitest";
import { clampWidth, readSidebar, saveSidebar, SIDEBAR } from "./sidebar";

function store(initial: Record<string, string> = {}) {
  const data = { ...initial };
  return {
    data,
    getItem: (key: string) => data[key] ?? null,
    setItem: (key: string, value: string) => {
      data[key] = value;
    },
  };
}

describe("사이드바 너비 · 열림", () => {
  it("너비는 최소 · 최대 사이로 맞춘다", () => {
    expect(clampWidth(100)).toBe(SIDEBAR.min);
    expect(clampWidth(999)).toBe(SIDEBAR.max);
    expect(clampWidth(300.4)).toBe(300);
  });

  it("저장한 값이 없거나 깨졌으면 기본 너비로 연다", () => {
    expect(readSidebar(store())).toEqual({ width: SIDEBAR.width, open: true });
    expect(readSidebar(store({ [SIDEBAR.key]: "{깨짐" }))).toEqual({ width: SIDEBAR.width, open: true });
    expect(readSidebar(undefined)).toEqual({ width: SIDEBAR.width, open: true });
  });

  it("저장한 너비 · 닫힘을 그대로 다시 읽는다 (범위 밖 너비는 맞춘다)", () => {
    const s = store();
    saveSidebar({ width: 320, open: false }, s);
    expect(readSidebar(s)).toEqual({ width: 320, open: false });
    expect(readSidebar(store({ [SIDEBAR.key]: JSON.stringify({ width: 9999 }) }))).toEqual({ width: SIDEBAR.max, open: true });
  });
});
