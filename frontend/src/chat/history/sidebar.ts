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
  }
}
