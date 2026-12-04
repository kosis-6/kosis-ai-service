import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type RefObject } from "react";
import { clampWidth, readSidebar, saveSidebar, SIDEBAR, type SidebarState } from "../chat/history/sidebar";
import { Icon } from "./Icon";

/** 넓은 화면 왼쪽 사이드바의 너비 · 열림 (채팅 · 관리자 화면이 같은 값을 쓴다) */
export type Sidebar = {
  side: SidebarState;
  setSide: (update: (s: SidebarState) => SidebarState) => void;
  toggle: (open: boolean) => void;
  closeRef: RefObject<HTMLButtonElement | null>;
  openRef: RefObject<HTMLButtonElement | null>;
};

export function useSidebar(): Sidebar {
  const [side, setSide] = useState<SidebarState>(readSidebar);
  const closeRef = useRef<HTMLButtonElement>(null);
  const openRef = useRef<HTMLButtonElement>(null);
  const toggled = useRef(false);

  useEffect(() => saveSidebar(side), [side]);
  // 닫기 · 열기 버튼은 누르면 사라지므로 반대쪽 버튼으로 초점을 옮긴다
  useEffect(() => {
    if (!toggled.current) return;
    toggled.current = false;
    (side.open ? closeRef : openRef).current?.focus();
  }, [side.open]);

  function toggle(open: boolean) {
    toggled.current = true;
    setSide((s) => ({ ...s, open }));
  }
  return { side, setSide, toggle, closeRef, openRef };
}

/** 사이드바 안(팀명 오른쪽)의 닫기 버튼 */
export function SidebarClose({ sidebar }: { sidebar: Sidebar }) {
  return (
    <button
      type="button"
      className="side-toggle"
      ref={sidebar.closeRef}
      aria-label="사이드바 닫기"
      title="사이드바 닫기"
      aria-controls="sidebar"
      aria-expanded={sidebar.side.open}
      onClick={() => sidebar.toggle(false)}
    >
      <Icon name="panelClose" size={18} />
    </button>
  );
}

/** 사이드바를 닫았을 때 헤더 왼쪽에 생기는 열기 버튼 (좁은 화면에는 사이드바가 없어 안 보인다) */
export function SidebarOpen({ sidebar }: { sidebar: Sidebar }) {
  if (sidebar.side.open) return null;
  return (
    <button
      type="button"
      className="side-toggle only-wide"
      ref={sidebar.openRef}
      aria-label="사이드바 열기"
      title="사이드바 열기"
      aria-controls="sidebar"
      aria-expanded={false}
      onClick={() => sidebar.toggle(true)}
    >
      <Icon name="panelOpen" size={18} />
    </button>
  );
}

/** 사이드바와 본문 사이의 너비 조절 손잡이: 끌기 · 좌우 화살표(Shift는 3배) · Home/End · 두 번 누르면 처음 너비 */
export function SidebarResize({ sidebar }: { sidebar: Sidebar }) {
  const { side, setSide } = sidebar;

  function start(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    e.preventDefault();
    const handle = e.currentTarget;
    const startX = e.clientX;
    const startWidth = side.width;
    handle.setPointerCapture(e.pointerId);
    document.body.classList.add("resizing");
    const move = (ev: globalThis.PointerEvent) =>
      setSide((s) => ({ ...s, width: clampWidth(startWidth + ev.clientX - startX) }));
    const end = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", end);
      handle.removeEventListener("pointercancel", end);
      document.body.classList.remove("resizing");
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
  }

  function byKey(e: KeyboardEvent<HTMLDivElement>) {
    const step = e.shiftKey ? SIDEBAR.step * 3 : SIDEBAR.step;
    const next: Record<string, (w: number) => number> = {
      ArrowLeft: (w) => w - step,
      ArrowRight: (w) => w + step,
      Home: () => SIDEBAR.min,
      End: () => SIDEBAR.max,
    };
    const to = next[e.key];
    if (!to) return;
    e.preventDefault();
    setSide((s) => ({ ...s, width: clampWidth(to(s.width)) }));
  }

  return (
    <div
      className="side-resize only-wide"
      role="separator"
      aria-orientation="vertical"
      aria-controls="sidebar"
      aria-label="사이드바 너비 (좌우 화살표로 조절)"
      aria-valuemin={SIDEBAR.min}
      aria-valuemax={SIDEBAR.max}
      aria-valuenow={side.width}
      title="끌어서 너비 조절 · 두 번 누르면 처음 너비"
      tabIndex={0}
      hidden={!side.open}
      onPointerDown={start}
      onKeyDown={byKey}
      onDoubleClick={() => setSide((s) => ({ ...s, width: SIDEBAR.width }))}
    />
  );
}
