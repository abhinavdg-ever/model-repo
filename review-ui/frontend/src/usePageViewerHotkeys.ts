import { useEffect } from "react";

type Options = {
  enabled?: boolean;
  pageCount: number;
  setPageIndex: (updater: (i: number) => number) => void;
  zoomBy: (delta: number) => void;
  setZoom: (zoom: number) => void;
  zoomStep: number;
  isFullscreen: boolean;
  onExitFullscreen?: () => void;
};

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  return target.isContentEditable;
}

/** Esc exits fullscreen (pages and zoom: FolderViewer's keys since 2026-12-15). */
export function usePageViewerHotkeys({
  enabled = true,
  pageCount,
  setPageIndex,
  zoomBy,
  setZoom,
  zoomStep,
  isFullscreen,
  onExitFullscreen,
}: Options) {
  useEffect(() => {
    if (!enabled || pageCount <= 0) return;

    function onKey(e: KeyboardEvent) {
      // 2026-12-16 (user): Escape clears what is selected first -- an open box, a highlighted field, a dropdown, the
      // unsaved prompt (each marks the key handled) or selected text -- and only then leaves the full view.
      if (e.key === "Escape" && isFullscreen && !e.defaultPrevented) {
        if (isTypingTarget(e.target)) {
          (e.target as HTMLElement).blur();
          e.preventDefault();
          return;
        }
        const selection = window.getSelection();
        if (selection && !selection.isCollapsed && selection.toString().trim()) {
          selection.removeAllRanges();
          e.preventDefault();
          return;
        }
      }
      if (e.defaultPrevented || isTypingTarget(e.target)) return;

      // 2026-12-15 (user: "down button shouldn't change pages"): pages (Left / Right) and zoom moved to
      // FolderViewer's own keys; Up / Down belong to the ground-truth fields. Only Esc is left here.
      void setPageIndex; void zoomBy; void setZoom; void zoomStep;
      switch (e.key) {
        case "Escape":
          if (isFullscreen) {
            e.preventDefault();
            onExitFullscreen?.();
          }
          break;
        default:
          break;
      }
    }

    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [
    enabled,
    pageCount,
    setPageIndex,
    zoomBy,
    setZoom,
    zoomStep,
    isFullscreen,
    onExitFullscreen,
  ]);
}
