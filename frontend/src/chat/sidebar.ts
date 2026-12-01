/** 넓은 화면 왼쪽 사이드바의 너비 · 열림. 브라우저에 남겨 다음에 열어도 같은 모양으로 둔다 */
export const SIDEBAR = { key: "six.sidebar", min: 200, max: 400, width: 248, step: 16 } as const;

export type SidebarState = { width: number; open: boolean };

type Store = Pick<Storage, "getItem" | "setItem">;

const browserStore = (): Store | undefined => (typeof localStorage === "undefined" ? undefined : localStorage);

export function clampWidth(width: number): number {
  return Math.min(SIDEBAR.max, Math.max(SIDEBAR.min, Math.round(width)));
}

export function readSidebar(store: Store | undefined = browserStore()): SidebarState {
  try {
    const saved = JSON.parse(store?.getItem(SIDEBAR.key) ?? "null");
    const width = typeof saved?.width === "number" && Number.isFinite(saved.width) ? clampWidth(saved.width) : SIDEBAR.width;
    return { width, open: saved?.open !== false };
  } catch {
    return { width: SIDEBAR.width, open: true };
  }
}

export function saveSidebar(state: SidebarState, store: Store | undefined = browserStore()): void {
  try {
    store?.setItem(SIDEBAR.key, JSON.stringify(state));
  } catch {
    // 저장소를 쓸 수 없으면 이번 화면에서만 유지한다
  }
}
