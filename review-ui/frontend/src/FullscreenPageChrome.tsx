import {
  Camera,
  ChevronLeft,
  ChevronRight,
  Download,
  Minimize2,
  RotateCcw,
  RotateCw,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import PageJump from "./PageJump";

type Props = {
  pageIndex: number;
  pageCount: number;
  zoom: number;
  zoomMin: number;
  zoomMax: number;
  onZoomOut: () => void;
  onZoomIn: () => void;
  onZoomReset: () => void;
  onPrev: () => void;
  onNext: () => void;
  onJump: (pageIndex: number) => void;
  onExitFullscreen: () => void;
  label?: string;
  onDownload?: () => void;
  downloadLabel?: string;
  downloading?: boolean;
  /** The chart's name, shown on the bar (2026-12-08, user). */
  chartName?: string;
  /** Screenshot of the page as shown, then a comment box (2026-12-08, user). */
  onScreenshot?: () => void;
  /** View-only rotation of the page in degrees, and a turn by +-90 (2026-12-20, user). */
  rotation?: number;
  onRotate?: (by: number) => void;
};

/** Controls shown while the page stage is fullscreen: a small bar fixed at the bottom middle of the page
 * (2026-12-16, user: "minimize and keep bottom middle"; was draggable). */
export default function FullscreenPageChrome({
  pageIndex,
  pageCount,
  zoom,
  zoomMin,
  zoomMax,
  onZoomOut,
  onZoomIn,
  onZoomReset,
  onPrev,
  onNext,
  onJump,
  onExitFullscreen,
  label,
  onDownload,
  downloadLabel,
  downloading = false,
  chartName,
  onScreenshot,
  rotation = 0,
  onRotate,
}: Props) {
  return (
    <div className="fs-chrome" role="toolbar" aria-label="Fullscreen page controls">

      {chartName ? (
        <span className="fs-chrome-chart" title={`Chart ${chartName}`}>
          {chartName}
        </span>
      ) : null}

      <div className="fs-chrome-group">
        <button type="button" onClick={onZoomOut} disabled={zoom <= zoomMin} aria-label="Zoom out" title="Zoom out (-)">
          <ZoomOut size={16} />
        </button>
        <button type="button" className="zoom-reset" onClick={onZoomReset} title="Reset zoom (0)">
          {Math.round(zoom * 100)}%
        </button>
        <button type="button" onClick={onZoomIn} disabled={zoom >= zoomMax} aria-label="Zoom in" title="Zoom in (+)">
          <ZoomIn size={16} />
        </button>
      </div>

      <div className="fs-chrome-group">
        <button type="button" onClick={onPrev} disabled={pageIndex <= 0} aria-label="Previous page" title="Previous (←)">
          <ChevronLeft size={16} />
        </button>
        <PageJump
          pageIndex={pageIndex}
          pageCount={pageCount}
          onJump={onJump}
          className="fs-chrome-label"
          suffix={label ? ` · ${label}` : undefined}
        />
        <button
          type="button"
          onClick={onNext}
          disabled={pageCount === 0}
          aria-label="Next page"
          title={pageIndex >= pageCount - 1 ? "Save (last page)" : "Next (→)"}
        >
          <ChevronRight size={16} />
        </button>
      </div>

      {onRotate ? (
        <div className="fs-chrome-group">
          <button type="button" onClick={() => onRotate(-90)} aria-label="Rotate left" title="Rotate left (Shift+R or [; view only)">
            <RotateCcw size={16} />
          </button>
          {/* 2026-12-23 (user: "Can the rotation on zoom show up as 0 for no change"): always shown, 0° until turned. */}
          <button type="button" className="zoom-reset" onClick={() => rotation && onRotate(-rotation)}
                  title={rotation ? "Reset rotation (view only: not saved as ground truth)" : "View rotation (view only: not saved as ground truth)"}>
            {rotation}°
          </button>
          <button type="button" onClick={() => onRotate(90)} aria-label="Rotate right" title="Rotate right (R or ]; view only)">
            <RotateCw size={16} />
          </button>
        </div>
      ) : null}

      {onScreenshot ? (
        <button
          type="button"
          onClick={onScreenshot}
          aria-label="Screenshot with a comment"
          title="Screenshot with a comment (downloads a PNG)"
        >
          <Camera size={16} />
        </button>
      ) : null}

      {onDownload ? (
        <button
          type="button"
          onClick={onDownload}
          disabled={downloading}
          aria-label={downloadLabel ? `Download ${downloadLabel}` : "Download page"}
          title={downloadLabel || "Download page"}
        >
          <Download size={16} />
        </button>
      ) : null}

      <button
        type="button"
        className="fs-chrome-exit"
        onClick={onExitFullscreen}
        aria-label="Exit fullscreen"
        title="Exit fullscreen (Esc)"
      >
        <Minimize2 size={16} />
        Exit
      </button>
    </div>
  );
}
