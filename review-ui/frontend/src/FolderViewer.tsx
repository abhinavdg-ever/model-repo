import { lastBlankOrJunk } from "./finalView";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  FileText,
  Maximize2,
  Menu,
  Minimize2,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  ScanSearch,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  getChartReview,
  saveChartGroundTruth,
  setChartReview as saveChartReviewMark,
  errorDetail,
  getFolder,
  getFolderExtractionPages,
  getFolderImaging,
  getFolderOcr,
  OCR_TAB_LABELS,
  pageImageUrl,
  retryPageImages,
  type ChartReview,
  type ExtractionPagesResponse,
  type ExtractionReviewResponse,
  type FolderDetail,
  type ImagingDocumentResponse,
  type ImagingPageResult,
  type PageGroundTruth,
  type OcrKind,
  type OcrSectionHeader,
  type OutputMode,
} from "./api";
import ImagingPanel, {
  encounterRole,
  encounterSection,
  noteSectionLabel,
  additionalSectionHeaders,
  fillDocDosForDownload,
  headerTier,
  type GroundTruthLeave,
  type ImagingTab,
} from "./ImagingPanel";
import { formatDuplicateDownload } from "./duplicateLabel";
import {
  formatMatchRatePercent,
  isUsableOcrPayload,
  matchRateTitle,
  matchRateToneClass,
  pageMatchRate,
} from "./ocrMatchRate";
import { ocrTextForFilename } from "./ocrPages";
import { prepareOcrLines } from "./ocrFormat";
import FullscreenPageChrome from "./FullscreenPageChrome";
import FullscreenShotPanel from "./FullscreenShotPanel";
import { captureVisiblePage, composeShot, downloadCanvas, shotFileName, type ShotInfo } from "./pageScreenshot";
import ChartDetails from "./ChartDetails";
import { CONFIDENCE_FIELDS, levelLabel, pageConfidence, type Level } from "./confidenceLevel";
import { LIVE_METRICS, matchBand, memberForDownload, scoreChart, type PageAccuracy } from "./accuracy";
import { isScoringAdmin } from "./clientView";
import PageJump from "./PageJump";
import { blankJunkTruth } from "./groundTruth";
import { useImagePan } from "./useImagePan";
import { ChartReviewContext, SetChartReviewContext } from "./chartFrozen";
import { usePageViewerHotkeys } from "./usePageViewerHotkeys";
import { loadEncounterReview } from "./ReviewTables";
import type { ChartRef } from "./chartSequence";
import { readSession } from "./session";

type Props = {
  folderId: string;
  initialMode?: OutputMode;
  /** The page number (page_number) to open at, e.g. from a Search result. */
  initialPage?: number;
  onBack: () => void;
  /** The chart after this one in the list it was opened from; null at the end. */
  findNextChart?: () => Promise<ChartRef | null>;
  onOpenNext?: (folderId: string) => void;
  onModeChange?: (mode: OutputMode) => void;
  onBindLeave?: (guard: ((run: () => void) => void) | null) => void;
  /** 2027-01-01 (user: Start): open straight in the expanded (full) view. */
  startFullView?: boolean;
  /** 2027-01-01 (user): after Accept / Reject marked the record Review Completed: open the next
   * allocated record, else go back to History. */
  onDecided?: () => void;
};

const OCR_TABS: OcrKind[] = ["preliminary", "final1", "final2"];
const ZOOM_MIN = 0.5;
const ZOOM_MAX = 3;
const ZOOM_STEP = 0.25;

const KIND_FILE_SUFFIX: Record<OcrKind, string> = {
  preliminary: "prelim",
  final1: "final1",
  final2: "final2",
};

function downloadTextFile(filename: string, text: string, mime = "text/plain;charset=utf-8") {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function downloadJsonFile(filename: string, data: unknown) {
  downloadTextFile(filename, JSON.stringify(data, null, 2), "application/json;charset=utf-8");
}

function findImagingPage(
  doc: ImagingDocumentResponse | null,
  page: { page_number: number; filename: string } | null,
): ImagingPageResult | null {
  if (!doc || !page) return null;
  const byFile = doc.pages.find(
    (p) => p.fileName.toLowerCase() === page.filename.toLowerCase(),
  );
  if (byFile) return byFile;
  return doc.pages.find((p) => p.pageNumber === page.page_number) ?? null;
}

/** A corrected file exists only when orientation or tilt was actually applied. */
/** How stage 1 corrected the page: turned (orientation) wins over straightened (tilt). */
/** Is Readable? = No on the page (2026-11-30, user): its readability, else an older run's visibility;
 * a blank page (Not Applicable) never is. */
function isNonReadable(page: ImagingPageResult | null | undefined): boolean {
  if (!page) return false;
  if ((page.blankOrJunk ?? "").trim().toLowerCase().startsWith("yes (blank") || page.readabilityRule === "R0") return false;
  return (page.isReadable ?? page.isVisible) === false;
}

function correctionKind(page: ImagingPageResult | null | undefined): "orientation" | "tilt" | null {
  if (!page) return null;
  const orient = Number(page.orientationAngle);
  const tilt = Number(page.tiltAngle);
  if (Number.isFinite(orient) && Math.abs(orient) >= 0.5) return "orientation";
  if (Number.isFinite(tilt) && Math.abs(tilt) >= 0.05) return "tilt";
  return null;
}

function pageNeedsCorrection(page: ImagingPageResult | null | undefined): boolean {
  if (!page) return false;
  const orient = Number(page.orientationAngle);
  const tilt = Number(page.tiltAngle);
  const turned = Number.isFinite(orient) && Math.abs(orient) >= 0.5;
  const skewed = Number.isFinite(tilt) && Math.abs(tilt) >= 0.05;
  return turned || skewed;
}

/** Azure Final2 is skipped for high-quality printed pages (billed stage). */
const FINAL2_QUALITY_SKIP_MESSAGE = "Skipped for High Quality Images";
const FINAL_OCR_BLANK_JUNK_SKIP_MESSAGE = "Skipped for Blank/Junk";

function isBlankOrJunkYes(page: ImagingPageResult | null): boolean {
  const v = (page?.blankOrJunk || "").trim().toLowerCase();
  return v.startsWith("yes");
}

/** The page's last Blank / Junk word: Final (LLM)'s answer, else Final's, else the stage's. */
function finalBlankOrJunkYes(page: ImagingPageResult | null): boolean {
  return lastBlankOrJunk(page).trim().toLowerCase().startsWith("yes");
}

/** The ground truth calls the page blank or junk (Yes (Blank) / Yes (Junk)). */
function isBlankOrJunkTruth(page: ImagingPageResult | null): boolean {
  if (!page?.groundTruth) return false;
  return (blankJunkTruth(page.groundTruth) ?? "").toLowerCase().startsWith("yes");
}

/** Infer Final2 quality-skip from imaging when JSON has no skippedReason yet. */
/** One page's extraction review from the chart-wide response: by file name, then
 * case-insensitively, then by stem (1.jpg ↔ 1.png). */
function extractionForPage(
  all: ExtractionPagesResponse | null,
  filename: string | undefined,
): ExtractionReviewResponse | null {
  if (!all || !filename) return null;
  const exact = all.pages[filename];
  if (exact) return exact;
  const want = filename.toLowerCase();
  const stem = want.replace(/\.[^.]+$/, "");
  for (const [name, review] of Object.entries(all.pages)) {
    const key = name.toLowerCase();
    if (key === want || key.replace(/\.[^.]+$/, "") === stem) return review;
  }
  return null;
}

function isFinal2QualitySkip(page: ImagingPageResult | null): boolean {
  if (!page || isBlankOrJunkYes(page)) return false;
  const type = (page.documentType || page.handwrittenOrPrinted || "").trim().toLowerCase();
  const tag = (page.pageQualityTag || "").trim().toLowerCase();
  return type === "printed" && tag === "high";
}

function isOcrSkipMessage(text: string): boolean {
  const t = text.trim();
  return (
    t === FINAL2_QUALITY_SKIP_MESSAGE ||
    t === FINAL_OCR_BLANK_JUNK_SKIP_MESSAGE ||
    t.startsWith("Skipped for ")
  );
}

export default function FolderViewer({
  folderId,
  initialMode = "ocr",
  initialPage,
  onBack,
  findNextChart,
  onOpenNext,
  onModeChange,
  onBindLeave,
  startFullView,
  onDecided,
}: Props) {
  const [folder, setFolder] = useState<FolderDetail | null>(null);
  const [pageIndex, setPageIndex] = useState(0);
  const [outputMode, setOutputMode] = useState<OutputMode>(initialMode);
  const [ocrTab, setOcrTab] = useState<OcrKind>("preliminary");
  const [showSectionHeaders, setShowSectionHeaders] = useState(false);
  const [imagingTab, setImagingTab] = useState<ImagingTab>("page");
  const [headerHighlight, setHeaderHighlight] = useState<"all" | number | null>(null);
  const [ocrByKind, setOcrByKind] = useState<Partial<Record<OcrKind, string>>>({});
  const [headersByKind, setHeadersByKind] = useState<
    Partial<Record<OcrKind, Record<string, OcrSectionHeader[]>>>
  >({});
  const [imagingDoc, setImagingDoc] = useState<ImagingDocumentResponse | null>(null);
  const [loadingFolder, setLoadingFolder] = useState(true);
  const [loadingOcr, setLoadingOcr] = useState(initialMode === "ocr");
  const [loadingImaging, setLoadingImaging] = useState(initialMode === "imaging");
  const [imagingError, setImagingError] = useState<string | null>(null);
  const [extractionPages, setExtractionPages] = useState<ExtractionPagesResponse | null>(null);
  const extractionFetchedRef = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [isFullscreen, setIsFullscreen] = useState(false);
  // Full View screenshot waiting for its comment (2026-12-08, user).
  const [shot, setShot] = useState<{ canvas: HTMLCanvasElement; preview: string; info: ShotInfo } | null>(null);
  const [shotError, setShotError] = useState<string | null>(null);
  // Fullscreen: the page results drawer on the right, collapsed on entry.
  const [fsResultsOpen, setFsResultsOpen] = useState(false);
  // 2026-12-16 (user): "Saving ground truth…" while the page being left is saved, then the move.
  const [, setSavingMove] = useState(false);
  const savingMoveRef = useRef(false);
  const [pendingLeave, setPendingLeave] = useState<(() => void) | null>(null);
  const [leaveBusy, setLeaveBusy] = useState(false);
  const groundTruthLeave = useRef<GroundTruthLeave | null>(null);
  // The fullscreen drawer's Page Details edits too (2026-10-28, user), with its own guard;
  // edits left unsaved when fullscreen closes are kept here until Save / Discard.
  const fsGroundTruthLeave = useRef<GroundTruthLeave | null>(null);
  const strandedLeave = useRef<GroundTruthLeave | null>(null);
  // Marked Reviewed in History: the chart's ground truth is frozen.
  const [chartReview, setChartReview] = useState<ChartReview | null>(null);
  const pageIndexRef = useRef(0);
  const [outputExpanded, setOutputExpanded] = useState(false);
  const [imageNaturalSize, setImageNaturalSize] = useState<{ w: number; h: number } | null>(
    null,
  );
  const [pageImageLoading, setPageImageLoading] = useState(true);
  // A page image failed (Blob sign-in failed and no local copy): the rest of the folder
  // still shows, with a bar above the images to load them again.
  const [imagesFailed, setImagesFailed] = useState(false);
  // The server's reason for the first failed image (an <img> cannot read it itself).
  const [imageFailReason, setImageFailReason] = useState<string | null>(null);
  const [imageAttempt, setImageAttempt] = useState(0);
  const [retryingImages, setRetryingImages] = useState(false);
  const [showCorrected, setShowCorrected] = useState(false);
  const [highlightBlankJunk, setHighlightBlankJunk] = useState(false);
  const [highlightDuplicate, setHighlightDuplicate] = useState(false);
  const [highlightNonReadable, setHighlightNonReadable] = useState(false);
  // 2026-12-05 (user): the ☰ menu can draw a separator in the thumbnails where an encounter starts.
  const [showEncounters, setShowEncounters] = useState(false);
  // 2026-11-19 (user): the ☰ menu can colour the thumbnails by page confidence.
  const [colorByConfidence, setColorByConfidence] = useState(false);
  // 2026-11-25 (user): colour by the page's confidence or by one metric's (e.g. Orientation:
  // High from 90%, Low under 60%), each by its own cuts.
  const [confidenceBasis, setConfidenceBasis] = useState("page");
  // 2026-11-30 (user): Color by Accuracy -- pages with ground truth, as the Accuracy View scores them.
  const [colorByAccuracy, setColorByAccuracy] = useState(false);
  const [accuracyBasis, setAccuracyBasis] = useState("overall");
  const [viewMenuOpen, setViewMenuOpen] = useState(false);
  const viewMenuRef = useRef<HTMLDivElement>(null);
  const [stageSize, setStageSize] = useState<{ w: number; h: number } | null>(null);
  const pageStageRef = useRef<HTMLDivElement>(null);
  const pageImageRef = useRef<HTMLImageElement>(null);
  // Fullscreen: a left / right pan stays for the rest of the chart, as the zoom does.
  const {
    resetPan,
    imageStyle,
    stageProps,
    stageClassName,
  } = useImagePan(zoom, `${folderId}:${pageIndex}:${showCorrected ? "c" : "o"}`, isFullscreen);

  function resetZoom() {
    setZoom(1);
    resetPan();
  }

  useEffect(() => {
    setImageNaturalSize(null);
    setPageImageLoading(true);
  }, [folderId, pageIndex, showCorrected, imageAttempt]);

  useEffect(() => {
    setImagesFailed(false);
    setImageFailReason(null);
  }, [folderId]);

  /** An image failed: show the bar, and ask the server once why (its ``detail``). */
  function imageFailed(url: string) {
    setImagesFailed(true);
    if (imageFailReason !== null) return;
    setImageFailReason("");
    fetch(url)
      .then(async (res) => {
        if (res.ok) return;
        let detail = "";
        try {
          detail = String(((await res.json()) as { detail?: unknown }).detail ?? "");
        } catch {
          /* not JSON */
        }
        setImageFailReason(detail || `${res.status} ${res.statusText}`);
      })
      .catch((err: unknown) => setImageFailReason(err instanceof Error ? err.message : String(err)));
  }

  // The Encounter tab's ground truth, fetched once the imaging results are in so the
  // tab opens without waiting (and without delaying the chart's own load).
  const imagingLoaded = imagingDoc != null;
  useEffect(() => {
    if (imagingLoaded) loadEncounterReview(folderId).catch(() => undefined);
  }, [folderId, imagingLoaded]);

  async function retryImages() {
    setRetryingImages(true);
    await retryPageImages();
    setImagesFailed(false);
    setImageFailReason(null);
    setImageAttempt((n) => n + 1);
    setRetryingImages(false);
  }

  // Cached images often skip onLoad — pick up natural size when the page flips.
  useEffect(() => {
    const img = pageImageRef.current;
    if (img?.complete && img.naturalWidth > 0) {
      setPageImageLoading(false);
      setImageNaturalSize({ w: img.naturalWidth, h: img.naturalHeight });
    }
  }, [folderId, pageIndex, folder, showCorrected]);

  // Fit the page image into the stage (document-processing pattern) so the
  // overlay container matches the displayed image — not a clipped wrap.
  useEffect(() => {
    const el = pageStageRef.current;
    if (!el) return;
    const measure = () => {
      const style = getComputedStyle(el);
      const padX =
        (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
      const padY =
        (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
      setStageSize({
        w: Math.max(0, el.clientWidth - padX),
        h: Math.max(0, el.clientHeight - padY),
      });
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [folderId, outputExpanded, isFullscreen, fsResultsOpen]);

  // 2026-12-20 (user: "in the full screen bar give option to rotate the image"): a view-only turn of the page
  // (0 / 90 / 180 / 270), back to 0 on the next page; it changes nothing stored.
  const [viewRotation, setViewRotation] = useState(0);
  useEffect(() => setViewRotation(0), [pageIndex, folderId]);
  const sideways = viewRotation % 180 !== 0;

  const fittedImageSize = useMemo(() => {
    if (!imageNaturalSize?.w || !imageNaturalSize?.h || !stageSize?.w || !stageSize?.h) {
      return null;
    }
    // Turned a quarter: the page's width runs down the stage, so it fits on the swapped sides.
    const fit = Math.min(
      stageSize.w / (sideways ? imageNaturalSize.h : imageNaturalSize.w),
      stageSize.h / (sideways ? imageNaturalSize.w : imageNaturalSize.h),
    );
    return {
      w: Math.max(1, imageNaturalSize.w * fit),
      h: Math.max(1, imageNaturalSize.h * fit),
    };
  }, [imageNaturalSize, stageSize, sideways]);

  useEffect(() => {
    setOutputMode(initialMode);
  }, [initialMode]);

  useEffect(() => {
    let cancelled = false;
    setLoadingFolder(true);
    setError(null);
    setPageIndex(0);
    setOcrTab("preliminary");
    setImagingTab("page");
    setHeaderHighlight(null);
    setImagingDoc(null);
    setOcrByKind({});
    setHeadersByKind({});
    setZoom(1);
    setShowCorrected(false);
    getFolder(folderId)
      .then((data) => {
        if (cancelled) return;
        setFolder(data);
        // Opened at a page (a Search result in a new tab): start there.
        const at = initialPage ? data.pages.findIndex((p) => p.page_number === initialPage) : -1;
        if (at > 0) setPageIndex(at);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load chart");
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingFolder(false);
      });
    return () => {
      cancelled = true;
    };
  }, [folderId]);

  // 2026-12-16 (user: "Escape should escape the selection first and then only exit the full screen"): full screen is
  // an in-page full view (the page stage fills the window), not the browser's Fullscreen API -- the browser always
  // left that on the first Escape, and its Keyboard Lock needs https. F11 still hides the browser's own bars.
  function setFullView(on: boolean) {
    {
      // Leaving fullscreen closes the drawer: its unsaved ground truth asks Save / Discard.
      if (!on && fsGroundTruthLeave.current?.dirty) {
        strandedLeave.current = fsGroundTruthLeave.current;
        setPendingLeave(() => () => undefined);
      }
      setIsFullscreen(on);
      // Entering fullscreen always starts at 100%; zoom then persists across pages.
      // 2026-11-29 (user): leaving it undoes the zoom / pan done there -- the page shows in
      // place at 100%.
      setZoom(1);
      resetPan();
      // 2026-12-16 (user): full screen opens with the page on the left and the results open on the right.
      if (on) setFsResultsOpen(true);
    }
  }

  // 2027-01-01 (user: Start): a record opened from the reviewer's queue opens in the expanded view.
  const startedFullRef = useRef(false);
  useEffect(() => {
    if (!startFullView || startedFullRef.current || !folder) return;
    startedFullRef.current = true;
    setFullView(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [startFullView, folder]);

  // Other panes ask whether the full view is up (the ground-truth keys go to the pane in view).
  useEffect(() => {
    if (isFullscreen) document.documentElement.dataset.fullView = "1";
    else delete document.documentElement.dataset.fullView;
    return () => {
      delete document.documentElement.dataset.fullView;
    };
  }, [isFullscreen]);

  pageIndexRef.current = pageIndex;

  // undefined while it is being looked up.
  const [nextChart, setNextChart] = useState<ChartRef | null | undefined>(undefined);
  useEffect(() => {
    if (!findNextChart) return;
    let cancelled = false;
    findNextChart()
      .then((next) => {
        if (!cancelled) setNextChart(next);
      })
      .catch(() => {
        if (!cancelled) setNextChart(null);
      });
    return () => {
      cancelled = true;
    };
    // Looked up once per chart: the viewer remounts on a new folderId.
  }, []);

  /** The editor holding unsaved ground truth: one left behind by fullscreen closing, the
   * fullscreen drawer, or the side pane. */
  function dirtyLeave(): GroundTruthLeave | null {
    for (const ref of [strandedLeave, fsGroundTruthLeave, groundTruthLeave]) {
      if (ref.current?.dirty) return ref.current;
    }
    return null;
  }

  /** 2026-12-25 (user): switching tab or mode with unsaved ground truth saves it first, as moving page does. */
  function saveIfDirtyThenLeave(run: () => void) {
    if (dirtyLeave()) saveThenLeave(run);
    else run();
  }

  function guardLeave(run: () => void) {
    if (!dirtyLeave()) {
      run();
      return;
    }
    setPendingLeave(() => run);
  }

  /** 2026-12-16 (user): leaving a page -- another page, the next chart, back to the list -- saves it first as it
   * stands ("Saving ground truth…"), under the signed-in user's name; a failed save falls back to the prompt. */
  function saveThenLeave(run: () => void) {
    const editor = (isFullscreen ? fsGroundTruthLeave.current : null) ?? groundTruthLeave.current;
    if (!editor?.autoSave) {
      guardLeave(run);
      return;
    }
    if (savingMoveRef.current) return; // one save at a time: a second click waits for it
    savingMoveRef.current = true;
    setSavingMove(true);
    void editor.autoSave()
      // A moment on the new "Last Updated By" before the next page opens (2026-12-16, user).
      .then((ok) => (ok ? new Promise<void>((done) => window.setTimeout(done, 700)).then(run) : guardLeave(run)))
      .finally(() => {
        savingMoveRef.current = false;
        setSavingMove(false);
      });
  }

  // 2027-01-01 (user: the UI requirement, "Accepting or rejecting a record"): Accept / Reject (Alt+A / Alt+R)
  // saves any field edits and the decision, marks the record Review Completed, then opens the next record
  // allocated to the user (onDecided). Not for viewers, nor on a record already Review Completed.
  const sessionRole = readSession()?.user.role;
  const canDecide = Boolean(onDecided) && sessionRole !== "viewer" && chartReview !== null && !chartReview.reviewed;
  const [deciding, setDeciding] = useState<"accept" | "reject" | null>(null);
  const [decideError, setDecideError] = useState<string | null>(null);
  const decidingRef = useRef(false);
  function decide(decision: "accept" | "reject") {
    if (!canDecide || decidingRef.current) return;
    decidingRef.current = true;
    setDeciding(decision);
    setDecideError(null);
    let started = false;
    saveThenLeave(() => {
      started = true;
      void (async () => {
        try {
          await saveChartGroundTruth(folderId, { memberDecision: decision });
          setChartReview(await saveChartReviewMark(folderId, true));
          onDecided?.();
        } catch (err) {
          setDecideError(errorDetail(err, `Could not ${decision} the record`));
        } finally {
          decidingRef.current = false;
          setDeciding(null);
        }
      })();
    });
    // A Save / Discard prompt that was cancelled leaves the buttons usable again.
    window.setTimeout(() => {
      if (!started && decidingRef.current && !savingMoveRef.current) {
        decidingRef.current = false;
        setDeciding(null);
      }
    }, 1500);
  }
  const decideRef = useRef(decide);
  decideRef.current = decide;
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (!event.altKey || event.ctrlKey || event.metaKey) return;
      // event.code: Alt+A on a Mac types "å", not "a".
      if (event.code === "KeyA" || event.code === "KeyR") {
        event.preventDefault();
        decideRef.current(event.code === "KeyA" ? "accept" : "reject");
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setChartReview(null);
    getChartReview(folderId)
      .then((review) => !cancelled && setChartReview(review))
      .catch(() => !cancelled && setChartReview(null));
    return () => {
      cancelled = true;
    };
  }, [folderId]);

  /** Each page's confidence level, in folder order (null: nothing to score). */
  const pageLevels = useMemo<(Level | null)[]>(
    () => (folder?.pages ?? []).map((p) => {
      const imaging = findImagingPage(imagingDoc, p);
      if (!imaging) return null;
      const conf = pageConfidence(imaging);
      if (confidenceBasis === "page") return conf.level;
      return conf.fields.find((field) => field.key === confidenceBasis)?.level ?? null;
    }),
    [folder, imagingDoc, confidenceBasis],
  );

  function goToPage(idx: number | ((i: number) => number)) {
    const current = pageIndexRef.current;
    const next = typeof idx === "function" ? idx(current) : idx;
    if (next === current) {
      // 2026-12-25 (user): Next on the last page saves it, as moving does (there is no page to move to).
      if (current === pageCount - 1) saveThenLeave(() => {});
      return;
    }
    const move = () => {
      setPageIndex(next);
      // 2026-12-21 (user: "zoom done should carry over to next page in both mode"): the zoom carries to the next
      // page in and out of full screen (the pan starts afresh on each page).
      resetPan();
    };
    saveThenLeave(move);
  }

  const page = folder?.pages[pageIndex] ?? null;
  // The stored Blank / Junk verdict, as every other view shows it (2026-10-31, user: a blank
  // page read "Yes (Blank)" here until the section headers loaded, then "Yes (Junk)").
  const displayImagingDoc = imagingDoc;
  // Where each encounter starts in the thumbnails (☰ Show Encounters): the staged encounters
  // (continuity.json -> encounters) when the chart has them, else the continuity documents.
  // Junk / blank pages outside any encounter never start one.
  const encounterStarts = useMemo(() => {
    const out = new Map<number, { label: string; title: string }>();
    if (!folder || !imagingDoc) return out;
    const staged = new Map<string, { seq: number; type: string | null; from: string | null; to: string | null }>();
    for (const enc of imagingDoc.encounters ?? []) {
      for (const name of enc.pages ?? []) {
        staged.set(String(name).trim().toLowerCase(), {
          seq: enc.seq, type: enc.encounter_label ?? enc.encounter_type ?? null,
          from: enc.dos_from ?? null, to: enc.dos_to ?? null,
        });
      }
    }
    let last: number | null = null;
    folder.pages.forEach((p, idx) => {
      const page = findImagingPage(imagingDoc, p);
      const hit = staged.size ? staged.get((page?.fileName ?? p.filename).trim().toLowerCase()) : undefined;
      const seq = hit ? hit.seq : staged.size ? null : page?.documentSeq ?? null;
      if (seq == null || seq === last) return;
      last = seq;
      const type = hit ? hit.type : (page?.finalPageType || page?.pageType || null);
      const from = hit ? hit.from : page?.finalDosFrom ?? null;
      const to = hit ? hit.to : page?.finalDosTo ?? null;
      const dos = from ? (to && to !== from ? `${from} to ${to}` : from) : "no DOS";
      const label = `${staged.size ? "Enc" : "Doc"} ${seq}`;
      out.set(idx, { label, title: `${label} from page ${p.page_number}: ${type || "type not found"}, ${dos}` });
    });
    return out;
  }, [folder, imagingDoc]);

  /** Each page's accuracy against its ground truth (the Accuracy View's scoreChart), by file name;
   * pages without ground truth are absent. */
  const pageAccuracy = useMemo<Map<string, PageAccuracy>>(() => {
    const out = new Map<string, PageAccuracy>();
    if (!imagingDoc) return out;
    try {
      for (const p of scoreChart(folderId, folderId, imagingDoc).pages) out.set(p.fileName.toLowerCase(), p);
    } catch {
      /* a chart the scorer cannot read: no colours */
    }
    return out;
  }, [folderId, imagingDoc]);
  const accuracyAvailable = pageAccuracy.size > 0 && isScoringAdmin();

  /** A page's accuracy colour: Overall by its streams (Good 5-7 / Fair 3-4 / Bad 0-2), a metric by
   * Match / Partial / No Match; null with no ground truth or nothing scored. */
  function accuracyColour(fileName: string | undefined): "high" | "medium" | "low" | null {
    const acc = fileName ? pageAccuracy.get(fileName.toLowerCase()) : undefined;
    if (!acc) return null;
    if (accuracyBasis === "overall") {
      if (acc.matches == null) return null;
      const band = matchBand(acc.matches);
      return band === "good" ? "high" : band === "fair" ? "medium" : "low";
    }
    const verdict = acc.scores[accuracyBasis as keyof typeof acc.scores];
    return verdict === "yes" ? "high" : verdict === "maybe" ? "medium" : verdict === "no" ? "low" : null;
  }
  const imagingPage = useMemo(
    () => findImagingPage(displayImagingDoc, page),
    [displayImagingDoc, page],
  );
  // 2026-12-12 (user): no Extracted (LLM) column -- Extracted is the stage tables' own value and the
  // LLM's answers show in Final (LLM). (Was: a second fetch in the other X-Extracted mode, admins.)
  const extractedPages = null;
  const canShowCorrected = pageNeedsCorrection(imagingPage);
  // Header boxes are measured on the image the OCR read, which is the corrected page when
  // stage 1 turned or straightened it. While they are drawn, show that image, or a tilted
  // original puts every box a little off its text.
  const headerBoxesOn =
    (outputMode === "imaging" && imagingTab === "additional" && headerHighlight != null) ||
    (outputMode === "ocr" && showSectionHeaders && (ocrTab === "final1" || ocrTab === "final2"));
  const useCorrected = (showCorrected || headerBoxesOn) && canShowCorrected;

  useEffect(() => {
    if (!viewMenuOpen) return;
    function onPointerDown(event: MouseEvent) {
      if (!viewMenuRef.current?.contains(event.target as Node)) setViewMenuOpen(false);
    }
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [viewMenuOpen]);

  function pageMarkClass(imaging: ImagingPageResult | null): string {
    const marks: string[] = [];
    // A duplicate has its own colour under either highlight; Blank/Junk marks only true
    // blank / junk pages (2026-10-26, user).
    const duplicate = imaging?.isDuplicate === true;
    if ((highlightBlankJunk || highlightDuplicate) && duplicate) marks.push("mark-duplicate");
    if (highlightBlankJunk && !duplicate) {
      // Both the pipeline and the ground truth: green. The pipeline only: amber. The
      // ground truth only (a blank / junk page the pipeline missed): red.
      // 2026-12-13 (user: "the hamburger show basis the final no"): the last word -- Final (LLM)'s verdict when
      // the LLM answered, else Final's, else the stage's.
      const ours = finalBlankOrJunkYes(imaging);
      const truth = isBlankOrJunkTruth(imaging);
      if (ours && truth) marks.push("mark-blank-junk");
      else if (ours) marks.push("mark-blank-junk mark-bj-ours");
      else if (truth) marks.push("mark-blank-junk mark-bj-truth");
    }
    // 2026-11-30 (user): Highlight Non-Readable -- Is Readable? = No (older runs: not visible); a
    // blank page is Not Applicable, never marked.
    if (highlightNonReadable && isNonReadable(imaging)) marks.push("mark-non-readable");
    // Show Corrected Orientation: the pages stage 1 corrected, an orientation fix darker than a tilt.
    const corrected = showCorrected ? correctionKind(imaging) : null;
    if (corrected) marks.push(corrected === "orientation" ? "mark-corrected mark-orient" : "mark-corrected mark-tilt");
    return marks.join(" ");
  }

  useEffect(() => {
    setHeaderHighlight(null);
  }, [folderId, page?.filename]);

  // Page 1 is almost always page_number 1: start its download with the
  // folder request so the first image is cached by the time <img> mounts.
  useEffect(() => {
    const img = new Image();
    img.src = pageImageUrl(folderId, 1, {
      corrected: showCorrected && pageNeedsCorrection(findImagingPage(imagingDoc, folder?.pages[0] ?? null)),
    });
  }, [folderId, showCorrected, imagingDoc, folder]);

  // Once the current page has loaded, warm the neighbours so flipping is instant.
  useEffect(() => {
    if (!folder || pageImageLoading) return;
    for (const idx of [pageIndex + 1, pageIndex - 1]) {
      const neighbour = folder.pages[idx];
      if (neighbour) {
        const neighbourImaging = findImagingPage(imagingDoc, neighbour);
        const img = new Image();
        img.src = pageImageUrl(folderId, neighbour.page_number, {
          corrected: useCorrected && pageNeedsCorrection(neighbourImaging),
        });
      }
    }
  }, [folder, folderId, pageIndex, pageImageLoading, useCorrected, imagingDoc]);

  const ocrFetchedRef = useRef<Set<OcrKind>>(new Set());
  const imagingFetchedRef = useRef(false);

  useEffect(() => {
    // Reset payloads when the chart changes. Imaging loads with the chart so the
    // page viewer knows which pages have an orientation or tilt correction.
    setImagingDoc(null);
    setOcrByKind({});
    setHeadersByKind({});
    setImagingError(null);
    setExtractionPages(null);
    extractionFetchedRef.current = false;
    ocrFetchedRef.current = new Set();
    imagingFetchedRef.current = false;
    setLoadingImaging(outputMode === "imaging");
    // Only reset on chart change — keep cached imaging when flipping OCR ↔ Imaging.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- outputMode read once per folderId
  }, [folderId]);

  // OCR / imaging fetches need only folderId, so they start in parallel with
  // getFolder instead of waiting for it.
  useEffect(() => {
    if (outputMode !== "ocr") {
      return;
    }
    if (ocrFetchedRef.current.has(ocrTab)) {
      return;
    }
    ocrFetchedRef.current.add(ocrTab);
    let cancelled = false;
    setLoadingOcr(true);
    setCopied(false);

    getFolderOcr(folderId, ocrTab)
      .then((data) => {
        if (cancelled) return;
        setOcrByKind((prev) => ({
          ...prev,
          [ocrTab]: data?.text?.trim() ? data.text : "",
        }));
        if (data?.section_headers_by_file) {
          setHeadersByKind((prev) => ({
            ...prev,
            [ocrTab]: data.section_headers_by_file,
          }));
        }
      })
      .catch(() => {
        if (!cancelled) {
          setOcrByKind((prev) => ({ ...prev, [ocrTab]: "" }));
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingOcr(false);
      });

    return () => {
      cancelled = true;
    };
  }, [folderId, outputMode, ocrTab]);

  const ocrFullText = ocrByKind[ocrTab] ?? "";
  const ocrMissingMessage = `No ${OCR_TAB_LABELS[ocrTab]} available.`;

  useEffect(() => {
    if (outputMode !== "imaging") {
      return;
    }
    const needFinal1 = !ocrFetchedRef.current.has("final1");
    const needFinal2 = !ocrFetchedRef.current.has("final2");
    if (!needFinal1 && !needFinal2) {
      return;
    }
    const kinds = (
      [
        needFinal1 ? "final1" : null,
        needFinal2 ? "final2" : null,
      ] as const
    ).filter((k): k is "final1" | "final2" => k != null);
    for (const k of kinds) ocrFetchedRef.current.add(k);

    let cancelled = false;
    setLoadingOcr(true);
    Promise.all(
      kinds.map(async (kind) => {
        try {
          const data = await getFolderOcr(folderId, kind);
          return [kind, data] as const;
        } catch {
          return [kind, null] as const;
        }
      }),
    )
      .then((entries) => {
        if (cancelled) return;
        setOcrByKind((prev) => {
          const next = { ...prev };
          for (const [kind, data] of entries) {
            if (next[kind] === undefined) {
              next[kind] = data?.text?.trim() ? data.text : "";
            }
          }
          return next;
        });
        setHeadersByKind((prev) => {
          const next = { ...prev };
          for (const [kind, data] of entries) {
            if (data?.section_headers_by_file) {
              next[kind] = data.section_headers_by_file;
            } else if (next[kind] === undefined) {
              next[kind] = {};
            }
          }
          return next;
        });
      })
      .finally(() => {
        if (!cancelled) setLoadingOcr(false);
      });
    return () => {
      cancelled = true;
    };
  }, [folderId, outputMode]);

  useEffect(() => {
    if (imagingFetchedRef.current) {
      return;
    }
    imagingFetchedRef.current = true;
    let cancelled = false;
    setLoadingImaging(true);
    setImagingError(null);
    getFolderImaging(folderId)
      .then((data) => {
        if (!cancelled) setImagingDoc(data);
      })
      .catch((err) => {
        if (!cancelled) {
          setImagingDoc(null);
          setImagingError(
            err instanceof Error ? err.message : "Failed to load imaging results",
          );
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingImaging(false);
      });
    return () => {
      cancelled = true;
    };
  }, [folderId]);

  // The whole chart's extraction (Section Headers, Page Numbers) in one request when the
  // chart opens, like the imaging results; changing page is then a lookup, not a fetch.
  useEffect(() => {
    if ((outputMode !== "imaging" && outputMode !== "ocr") || extractionFetchedRef.current) {
      return;
    }
    extractionFetchedRef.current = true;
    let cancelled = false;
    getFolderExtractionPages(folderId)
      .then((data) => {
        if (!cancelled) setExtractionPages(data);
      })
      .catch(() => {
        if (!cancelled) {
          extractionFetchedRef.current = false;
          setExtractionPages(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [folderId, outputMode]);

  const extraction = useMemo(
    () => extractionForPage(extractionPages, page?.filename),
    [extractionPages, page?.filename],
  );

  // One full-screen gate until folder + mode payload + first page image are ready.
  const bootComplete = useMemo(() => {
    if (error) return true;
    if (loadingFolder || !folder) return false;
    if (outputMode === "imaging") {
      if (loadingImaging || (!imagingDoc && !imagingError)) return false;
    } else if (loadingOcr || ocrByKind[ocrTab] === undefined) {
      return false;
    }
    if (folder.pages.length > 0 && pageImageLoading) return false;
    return true;
  }, [
    error,
    loadingFolder,
    folder,
    outputMode,
    loadingImaging,
    imagingDoc,
    imagingError,
    loadingOcr,
    ocrByKind,
    ocrTab,
    pageImageLoading,
  ]);
  const [bootDone, setBootDone] = useState(false);
  useEffect(() => {
    setBootDone(false);
  }, [folderId]);
  useEffect(() => {
    if (bootComplete) setBootDone(true);
  }, [bootComplete]);
  const showBootOverlay = !bootDone && !error;

  const pageOcrText = useMemo(() => {
    if (loadingOcr) return "";
    if (!page) return "";

    const resolveSkip = (chunk: string): string | null => {
      const t = chunk.trim();
      if (t === FINAL2_QUALITY_SKIP_MESSAGE) return FINAL2_QUALITY_SKIP_MESSAGE;
      if (t === FINAL_OCR_BLANK_JUNK_SKIP_MESSAGE) {
        return FINAL_OCR_BLANK_JUNK_SKIP_MESSAGE;
      }
      if (t.startsWith("Skipped for ")) return t;
      return null;
    };

    // Current imaging wins over a leftover Final2 file (e.g. skip_ocr kept
    // final2.json while quality re-ran to High+Printed).
    if (ocrTab === "final2" && isFinal2QualitySkip(imagingPage)) {
      return FINAL2_QUALITY_SKIP_MESSAGE;
    }

    if (ocrTab === "final1" || ocrTab === "final2") {
      // A blank / junk page still shows its Final OCR when that OCR ran (pages
      // judged in pass 2 have it); the skip note only stands in for missing text.
      const chunk = ocrFullText ? ocrTextForFilename(ocrFullText, page.filename) : "";
      const skip = resolveSkip(chunk);
      if (chunk.trim() && !skip) return chunk;
      if (isBlankOrJunkYes(imagingPage)) return FINAL_OCR_BLANK_JUNK_SKIP_MESSAGE;
      if (skip) return skip;
      if (ocrFullText) return `No OCR text found for ${page.filename}.`;
    }

    if (ocrTab === "final2" && page.has_final2_ocr && !ocrFullText) {
      return `No OCR text found for ${page.filename}.`;
    }

    if (!ocrFullText) return ocrMissingMessage;
    if (!isUsableOcrPayload(ocrFullText)) return ocrFullText;
    const chunk = ocrTextForFilename(ocrFullText, page.filename);
    return chunk || `No OCR text found for ${page.filename}.`;
  }, [
    loadingOcr,
    ocrFullText,
    ocrMissingMessage,
    page,
    ocrTab,
    imagingPage,
  ]);

  const showHeaderToggle = ocrTab === "final1" || ocrTab === "final2";

  const pageHeaderBoxes = useMemo(() => {
    if (!showSectionHeaders || !page) return [];
    // Don't overlay headers from a Final2 file the UI is treating as skipped.
    if (ocrTab === "final2" && isFinal2QualitySkip(imagingPage)) return [];
    if (
      (ocrTab === "final1" || ocrTab === "final2") &&
      isBlankOrJunkYes(imagingPage)
    ) {
      return [];
    }
    return additionalSectionHeaders(extraction).boxes;
  }, [showSectionHeaders, page, extraction, ocrTab, imagingPage]);

  /** Imaging → Section coordinates: Final2 first, else Final1; skip blank/junk. */
  const imagingSectionInfo = useMemo(() => {
    if (!page) {
      return {
        headers: [] as OcrSectionHeader[],
        source: null as "final1" | "final2" | null,
        skipped: false,
      };
    }
    if (isBlankOrJunkYes(imagingPage)) {
      return { headers: [] as OcrSectionHeader[], source: null, skipped: true };
    }
    const pick = (kind: "final1" | "final2"): OcrSectionHeader[] => {
      const byFile = headersByKind[kind] ?? {};
      return (
        byFile[page.filename] ??
        byFile[page.filename.toLowerCase()] ??
        []
      );
    };
    // High+Printed → Final2 was (or should be) skipped; prefer Final1 coords.
    const preferFinal1 = isFinal2QualitySkip(imagingPage);
    if (!preferFinal1) {
      const f2 = pick("final2");
      if (f2.length > 0) {
        return { headers: f2, source: "final2" as const, skipped: false };
      }
    }
    const f1 = pick("final1");
    if (f1.length > 0) {
      return { headers: f1, source: "final1" as const, skipped: false };
    }
    return { headers: [] as OcrSectionHeader[], source: null, skipped: false };
  }, [page, imagingPage, headersByKind]);

  const heronBoxes = useMemo(
    () => additionalSectionHeaders(extraction).boxes,
    [extraction],
  );

  const overlayBoxes = useMemo(() => {
    if (outputMode === "imaging" && imagingTab === "additional") {
      if (imagingSectionInfo.skipped || headerHighlight == null) return [];
      if (headerHighlight === "all") return heronBoxes;
      return heronBoxes[headerHighlight] ? [heronBoxes[headerHighlight]] : [];
    }
    if (outputMode === "ocr") {
      return pageHeaderBoxes.filter((b) => b.width > 0 && b.height > 0);
    }
    return [];
  }, [
    outputMode,
    imagingTab,
    imagingSectionInfo,
    headerHighlight,
    heronBoxes,
    pageHeaderBoxes,
  ]);

  const pageOcrLines = useMemo(() => {
    if (!showHeaderToggle || !pageOcrText || pageOcrText === ocrMissingMessage) {
      return null;
    }
    if (pageOcrText.startsWith("No OCR text found")) return null;
    if (isOcrSkipMessage(pageOcrText)) return null;
    const known = additionalSectionHeaders(extraction).names;
    return prepareOcrLines(pageOcrText, {
      showSectionHeaders,
      detectPlainHeaders: false,
      knownHeaders: known,
    });
  }, [
    showHeaderToggle,
    pageOcrText,
    ocrMissingMessage,
    showSectionHeaders,
    extraction,
  ]);

  const ocrMatch = useMemo(() => {
    if (!page) {
      return { rate: null, count: 0, engines: [], pairs: [] };
    }
    return pageMatchRate(ocrByKind, page.filename, OCR_TABS);
  }, [ocrByKind, page]);

  const pageQualityLabel = useMemo(() => {
    const raw = (imagingPage?.pageQualityTag || "").trim().toLowerCase();
    if (raw === "high" || raw === "medium" || raw === "low") {
      return raw.charAt(0).toUpperCase() + raw.slice(1);
    }
    return null;
  }, [imagingPage]);

  const canUseFull = isUsableOcrPayload(ocrFullText);
  const pageCount = folder?.pages.length ?? 0;
  const folderName = folder?.name ?? folderId;
  const suffix = KIND_FILE_SUFFIX[ocrTab];

  function changeMode(mode: OutputMode) {
    if (mode === outputMode) return;
    saveIfDirtyThenLeave(() => {
      if (mode === "imaging" && !imagingDoc && !imagingError) {
        setLoadingImaging(true);
      }
      if (mode === "ocr" && ocrByKind[ocrTab] === undefined) {
        setLoadingOcr(true);
      }
      setOutputMode(mode);
      onModeChange?.(mode);
    });
  }

  function openImagingTab(next: ImagingTab) {
    if (next === imagingTab) return;
    if (imagingTab === "page") {
      saveIfDirtyThenLeave(() => setImagingTab(next));
      return;
    }
    setImagingTab(next);
  }

  async function acceptLeave() {
    if (!pendingLeave) return;
    setLeaveBusy(true);
    const ok = await (dirtyLeave()?.accept() ?? Promise.resolve(true));
    setLeaveBusy(false);
    if (!ok) return;
    strandedLeave.current = null;
    const run = pendingLeave;
    setPendingLeave(null);
    run();
  }

  function discardLeave() {
    dirtyLeave()?.discard();
    strandedLeave.current = null;
    const run = pendingLeave;
    setPendingLeave(null);
    run?.();
  }

  // 2026-12-23 (user: "Sometime reviewer is saying that their inputs aren't recorded"): a refresh, closing the tab or
  // the browser's Back button with unsaved ground truth asks first (the browser's own prompt).
  useEffect(() => {
    const onUnload = (event: BeforeUnloadEvent) => {
      if (!dirtyLeave()) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onUnload);
    return () => window.removeEventListener("beforeunload", onUnload);
    // dirtyLeave reads refs only
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const guardLeaveRef = useRef(guardLeave);
  guardLeaveRef.current = guardLeave;
  // Leaving the chart from outside (the app's own navigation) saves the page first too (2026-12-16).
  const saveThenLeaveRef = useRef(saveThenLeave);
  saveThenLeaveRef.current = saveThenLeave;
  useEffect(() => {
    onBindLeave?.((run) => saveThenLeaveRef.current(run));
    return () => onBindLeave?.(null);
  }, [onBindLeave]);

  useEffect(() => {
    if (!pendingLeave) return;
    function onKey(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setPendingLeave(null);
    }
    // Capture: the prompt takes Escape before the full view would close.
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [pendingLeave]);

  function downloadFullOcr() {
    if (!canUseFull) return;
    downloadTextFile(`${folderName}_${suffix}.txt`, ocrFullText);
  }

  async function copyFullOcr() {
    if (!canUseFull) return;
    try {
      await navigator.clipboard.writeText(ocrFullText);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  }

  function downloadImagingDocJson() {
    if (!displayImagingDoc) return;
    const status =
      displayImagingDoc.verifications?.[0]?.finalStatus ??
      displayImagingDoc.verification?.finalStatus ??
      "";
    const pages = fillDocDosForDownload(displayImagingDoc.pages).map((p) => {
      // 2026-12-14 (user): the member as Final (LLM) has it, with the multiple-patients verdict.
      const member = memberForDownload(p, displayImagingDoc.manifest);
      return {
      chartName: folderName,
      pageName: p.fileName,
      memberName: member.name,
      memberID: p.memberId,
      confidence: p.memberConfidence,
      memberDob: member.dob,
      handwrittenOrPrinted: p.handwrittenOrPrinted,
      handwrittenOrPrintedConfidence: p.handwrittenOrPrintedConfidence ?? null,
      documentType: p.documentType ?? null,
      // 2026-11-29 (user): readability as Yes / No (an older run: its visibility).
      isReadable: /\bblank\b/i.test(String(p.blankOrJunk ?? "")) ? "Not Applicable" : yesNo(p.isReadable ?? p.isVisible),
      handwrittenAreaPct: p.handwrittenAreaPct ?? null,
      orientationAngle: p.orientationAngle,
      tiltAngle: p.tiltAngle,
      mirrored: p.mirrored,
      pageQualityTag: p.pageQualityTag ?? null,
      pageQualityConfidence: p.pageQualityConfidence,
      blankOrJunk: p.blankOrJunk ?? null,
      isDuplicate: p.isDuplicate ?? null,
      pageType: p.pageType,
      pageTypeConfidence: p.pageTypeConfidence,
      isCodeable: p.isCodeable ?? null,
      currentSequence: p.currentSequence ?? p.pageNumber,
      actualSequence: p.actualSequence ?? null,
      encounterType: p.encounterType ?? null,
      dosFrom: p.docDosFrom ?? p.dosFrom,
      dosTo: p.docDosTo ?? p.dosTo,
      dosConfidence: p.dosConfidence ?? null,
      member_verification_status: status,
      memberMatch: member.match,
      memberOtherNames: member.others,
    };
    });
    downloadJsonFile(`${folderName}_imaging.json`, pages);
  }

  function downloadImagingDocCsv() {
    if (!displayImagingDoc) return;
    const headers = [
      "chartName",
      "pageName",
      "memberName",
      "memberID",
      "confidence",
      "memberDob",
      "handwrittenOrPrinted",
      "handwrittenOrPrintedConfidence",
      "documentType",
      "isReadable",
      "handwrittenAreaPct",
      "orientationAngle",
      "tiltAngle",
      "mirrored",
      "pageQualityTag",
      "pageQualityConfidence",
      "blankOrJunk",
      "isDuplicate",
      "pageType",
      "pageTypeConfidence",
      "isCodeable",
      "currentSequence",
      "actualSequence",
      "encounterType",
      "dosFrom",
      "dosTo",
      "dosConfidence",
      "member_verification_status",
      "memberMatch",
      "memberOtherNames",
    ];
    const esc = (v: unknown) => {
      const s = v === null || v === undefined ? "" : String(v);
      if (/[",\n\r]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
      return s;
    };
    const status =
      displayImagingDoc.verifications?.[0]?.finalStatus ??
      displayImagingDoc.verification?.finalStatus ??
      "";
    const rows = fillDocDosForDownload(displayImagingDoc.pages).map((p) => {
      const member = memberForDownload(p, displayImagingDoc.manifest);
      return [
        folderName,
        p.fileName,
        member.name,
        p.memberId,
        p.memberConfidence,
        member.dob,
        p.handwrittenOrPrinted,
        p.handwrittenOrPrintedConfidence ?? "",
        p.documentType ?? "",
        /\bblank\b/i.test(String(p.blankOrJunk ?? "")) ? "Not Applicable" : yesNo(p.isReadable ?? p.isVisible) ?? "",
        p.handwrittenAreaPct ?? "",
        p.orientationAngle,
        p.tiltAngle,
        p.mirrored,
        p.pageQualityTag ?? "",
        p.pageQualityConfidence,
        p.blankOrJunk ?? "NA",
        p.isDuplicate == null
          ? "NA"
          : formatDuplicateDownload(p.isDuplicate, p.pageTypeConfidence, p.duplicateOf, p.isPartialDuplicate, p.isDuplicateContent),
        p.pageType ?? "Not Available",
        p.pageTypeConfidence,
        p.isCodeable ?? "",
        p.currentSequence ?? p.pageNumber,
        p.actualSequence ?? "",
        p.encounterType ?? "",
        p.docDosFrom ?? p.dosFrom,
        p.docDosTo ?? p.dosTo,
        p.dosConfidence ?? "",
        status,
        member.match,
        member.others,
      ]
        .map(esc)
        .join(",");
    });
    downloadTextFile(
      `${folderName}_imaging.csv`,
      [headers.join(","), ...rows].join("\n"),
      "text/csv;charset=utf-8",
    );
  }

  function zoomBy(delta: number) {
    setZoom((z) => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Math.round((z + delta) * 100) / 100)));
  }

  // 2026-12-15 (user): keys -- Left / Right the previous / next page (Shift+Right the next chart); in full screen
  // + / - zoom and 0 back to 100%; R / ] rotate right, Shift+R / [ left. Never while typing in a box or with a prompt open.
  const keysRef = useRef<(event: KeyboardEvent) => void>(() => undefined);
  keysRef.current = (event: KeyboardEvent) => {
    if (pendingLeave || event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target as HTMLElement | null;
    if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      if (event.key === "ArrowRight" && event.shiftKey) {
        if (findNextChart && onOpenNext && nextChart) saveThenLeave(() => onOpenNext(nextChart.id));
        return;
      }
      goToPage((i) => (event.key === "ArrowLeft" ? Math.max(0, i - 1) : Math.min(pageCount - 1, i + 1)));
      return;
    }
    if (event.key === "+" || event.key === "=") {
      event.preventDefault();
      zoomBy(ZOOM_STEP);
    } else if (event.key === "-" || event.key === "_") {
      event.preventDefault();
      zoomBy(-ZOOM_STEP);
    } else if (event.key === "0") {
      event.preventDefault();
      resetZoom();
    } else if (event.key === "r" || event.key === "R" || event.key === "[" || event.key === "]") {
      // 2026-12-20 (user: "some shortcut key for rotate as well"): R / ] turn right, Shift+R / [ turn left (view only).
      event.preventDefault();
      const by = event.key === "R" || event.key === "[" ? -90 : 90;
      setViewRotation((r) => (r + by + 360) % 360);
    }
  };
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => keysRef.current(event);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function keepSavedGroundTruth(pageNumber: number, fileName: string, groundTruth: PageGroundTruth) {
    setImagingDoc((doc) => {
      if (!doc) return doc;
      return {
        ...doc,
        pages: doc.pages.map((row) =>
          row.pageNumber === pageNumber && row.fileName === fileName
            ? { ...row, groundTruth }
            : row,
        ),
      };
    });
  }

  function toggleFullscreen() {
    setFullView(!isFullscreen);
  }

  function takeScreenshot() {
    const canvas = captureVisiblePage(pageStageRef.current, pageImageRef.current);
    if (!canvas) {
      setShotError("The page image is not loaded yet.");
      window.setTimeout(() => setShotError(null), 3000);
      return;
    }
    setShotError(null);
    setShot({
      canvas,
      preview: canvas.toDataURL("image/jpeg", 0.7),
      info: {
        chartName: folderName,
        pageNumber: pageIndex + 1,
        pageCount,
        fileName: page?.filename,
        takenAt: new Date(),
      },
    });
  }

  async function saveScreenshot(comment: string) {
    if (!shot) return;
    await downloadCanvas(composeShot(shot.canvas, shot.info, comment), shotFileName(shot.info), pageStageRef.current);
    setShot(null);
  }

  // A screenshot belongs to its page and to Full View.
  useEffect(() => {
    setShot(null);
  }, [pageIndex, folderId, isFullscreen]);

  function exitFullscreen() {
    if (isFullscreen) setFullView(false);
  }

  usePageViewerHotkeys({
    enabled: pageCount > 0,
    pageCount,
    setPageIndex: goToPage,
    zoomBy,
    setZoom,
    zoomStep: ZOOM_STEP,
    isFullscreen,
    onExitFullscreen: exitFullscreen,
  });

  // In fullscreen it sits on the page stage: a press on it must not start a pan.
  const leaveModal = pendingLeave ? (
        <div className="modal-backdrop" role="presentation" onPointerDown={(e) => e.stopPropagation()}>
          <div
            className="modal-card"
            role="dialog"
            aria-modal="true"
            aria-labelledby="gt-leave-title"
          >
            <h2 id="gt-leave-title" className="gt-leave-title">Unsaved ground truth</h2>
            <p className="gt-leave-copy">
              These changes have not been saved.
            </p>
            <div className="gt-leave-actions">
              <button type="button" className="gt-leave-btn primary" disabled={leaveBusy} onClick={() => void acceptLeave()}>
                Save
              </button>
              <button type="button" className="gt-leave-btn" disabled={leaveBusy} onClick={discardLeave}>
                Discard
              </button>
              <button type="button" className="gt-leave-btn" disabled={leaveBusy} onClick={() => setPendingLeave(null)}>
                Cancel
              </button>
            </div>
          </div>
        </div>
      ) : null;

  return (
    <ChartReviewContext.Provider value={chartReview}>
    <SetChartReviewContext.Provider value={setChartReview}>
    <div className="workspace">
      {showBootOverlay ? (
        <div className="chart-boot-overlay" role="status" aria-live="polite" aria-busy="true">
          <div className="chart-boot-card">
            <span className="imaging-loading-spinner chart-boot-spinner" aria-hidden="true" />
            <p className="chart-boot-title">Loading results…</p>
            <p className="chart-boot-sub">{folder?.name ?? folderId}</p>
          </div>
        </div>
      ) : null}
      {canDecide || deciding || decideError ? (
        <div className="decide-bar" role="group" aria-label="Accept or reject the record">
          {decideError ? <span className="decide-bar-error" role="alert">{decideError}</span> : null}
          <button
            type="button"
            className="decide-btn decide-accept"
            disabled={!canDecide || deciding !== null}
            title="Save the edits, accept the record and mark it Review Completed (Alt+A)"
            onClick={() => decide("accept")}
          >
            {deciding === "accept" ? "Accepting…" : "Accept"} <kbd>Alt+A</kbd>
          </button>
          <button
            type="button"
            className="decide-btn decide-reject"
            disabled={!canDecide || deciding !== null}
            title="Save the edits, reject the record and mark it Review Completed (Alt+R)"
            onClick={() => decide("reject")}
          >
            {deciding === "reject" ? "Rejecting…" : "Reject"} <kbd>Alt+R</kbd>
          </button>
        </div>
      ) : null}
      <div className="workspace-header">
        <div className="workspace-header-start">
          <button type="button" className="back-btn" onClick={() => saveThenLeave(onBack)}>
            <ArrowLeft size={15} aria-hidden="true" />
            Back
          </button>
          {findNextChart && onOpenNext ? (
            <button
              type="button"
              className="back-btn"
              disabled={!nextChart}
              title={
                nextChart === undefined
                  ? "Finding the next chart…"
                  : nextChart
                    ? `Next chart: ${nextChart.name}`
                    : "This is the last chart in the list"
              }
              onClick={() => {
                if (nextChart) saveThenLeave(() => onOpenNext(nextChart.id));
              }}
            >
              Next
              <ArrowRight size={15} aria-hidden="true" />
            </button>
          ) : null}
          <div className="workspace-title">
            <h1>{folder?.name ?? folderId}</h1>
            <p>
              {loadingFolder
                ? "Loading…"
                : `${pageCount} page${pageCount === 1 ? "" : "s"} · OCR ${folder?.ocr_processed ?? 0} · Imaging ${folder?.imaging_processed ?? 0}`}
            </p>
          </div>
        </div>

        {/* 2026-11-19 (user): a Details button like OCR / Imaging, opening the chart card. */}
        <ChartDetails doc={imagingDoc} folder={folder} />
        <div className="mode-icon-group" role="group" aria-label="Output mode">
          <button
            type="button"
            className={`mode-icon-btn${outputMode === "ocr" ? " active" : ""}`}
            onClick={() => changeMode("ocr")}
            title="OCR"
            aria-label="OCR output"
            aria-pressed={outputMode === "ocr"}
          >
            <FileText size={18} aria-hidden="true" />
            <span>OCR</span>
          </button>
          <button
            type="button"
            className={`mode-icon-btn${outputMode === "imaging" ? " active" : ""}`}
            onClick={() => changeMode("imaging")}
            title="Imaging"
            aria-label="Imaging output"
            aria-pressed={outputMode === "imaging"}
          >
            <ScanSearch size={18} aria-hidden="true" />
            <span>Imaging</span>
          </button>
        </div>
      </div>

      {error && <div className="error-banner">{error}</div>}

      {!error && (
        <div className={`review-split${outputExpanded ? " output-expanded" : ""}`}>
          {!outputExpanded && (
          <section className="pane" aria-label="Page viewer">
            {imagesFailed ? (
              <div className="image-retry-bar" role="status">
                <span>
                  Page images could not be loaded
                  {imageFailReason ? `: ${imageFailReason}` : ""}. The other details are shown without them.
                </span>
                <button type="button" onClick={retryImages} disabled={retryingImages}>
                  {retryingImages ? "Retrying…" : "Retry images"}
                </button>
              </div>
            ) : null}
            <div className="pane-header">
              <h2>
                Page{page ? ` · ${page.filename}` : ""}
                {/* 2026-12-19 (user: "For Spanish show a small S on the page"): page_list.language. */}
                {imagingPage?.language?.toLowerCase() === "spanish" ? (
                  <span className="chart-lang-badge" title="Spanish page (page_list.language)" aria-label="Spanish page">S</span>
                ) : null}
              </h2>
              <div className="page-toolbar">
                <div className="zoom-controls" role="group" aria-label="Zoom">
                  <button
                    type="button"
                    onClick={() => zoomBy(-ZOOM_STEP)}
                    disabled={zoom <= ZOOM_MIN}
                    aria-label="Zoom out"
                    title="Zoom out"
                  >
                    <ZoomOut size={15} />
                  </button>
                  <button
                    type="button"
                    className="zoom-reset"
                    onClick={resetZoom}
                    title="Reset zoom"
                  >
                    {Math.round(zoom * 100)}%
                  </button>
                  <button
                    type="button"
                    onClick={() => zoomBy(ZOOM_STEP)}
                    disabled={zoom >= ZOOM_MAX}
                    aria-label="Zoom in"
                    title="Zoom in"
                  >
                    <ZoomIn size={15} />
                  </button>
                </div>
                <button
                  type="button"
                  className="fullscreen-btn"
                  onClick={() => void toggleFullscreen()}
                  aria-label={isFullscreen ? "Exit fullscreen" : "Fullscreen"}
                  title={isFullscreen ? "Exit fullscreen" : "Fullscreen"}
                >
                  {isFullscreen ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
                </button>
                <div className="pager-nav">
                  <button
                    type="button"
                    disabled={pageIndex <= 0}
                    onClick={() => goToPage((i) => Math.max(0, i - 1))}
                    aria-label="Previous page"
                  >
                    <ChevronLeft size={16} />
                  </button>
                  <PageJump
                    pageIndex={pageIndex}
                    pageCount={pageCount}
                    onJump={(idx) => goToPage(idx)}
                  />
                  <button
                    type="button"
                    disabled={pageCount === 0}
                    title={pageIndex >= pageCount - 1 ? "Save (last page)" : undefined}
                    onClick={() => goToPage((i) => Math.min(pageCount - 1, i + 1))}
                    aria-label="Next page"
                  >
                    <ChevronRight size={16} />
                  </button>
                </div>
                <div className="viewer-menu" ref={viewMenuRef}>
                  <button
                    type="button"
                    className={`fullscreen-btn${viewMenuOpen ? " active" : ""}`}
                    aria-label="Page view options"
                    aria-expanded={viewMenuOpen}
                    aria-haspopup="menu"
                    onClick={() => setViewMenuOpen((open) => !open)}
                  >
                    <Menu size={15} />
                  </button>
                  {viewMenuOpen ? (
                    <div className="viewer-menu-panel" role="menu">
                      {/* 2026-11-30 (user): in this order. */}
                      <label>
                        <input
                          type="checkbox"
                          checked={showCorrected}
                          onChange={() => setShowCorrected((on) => !on)}
                        />
                        Show Corrected Orientation
                      </label>
                      {showCorrected ? (
                        <div className="viewer-menu-key" aria-label="Corrected page marks">
                          <span><i className="key-swatch key-orient" /> Orientation corrected</span>
                          <span><i className="key-swatch key-tilt" /> Tilt corrected</span>
                        </div>
                      ) : null}
                      <label>
                        <input
                          type="checkbox"
                          checked={highlightBlankJunk}
                          onChange={() => setHighlightBlankJunk((on) => !on)}
                        />
                        Highlight Blank/Junk
                      </label>
                      {highlightBlankJunk ? (
                        <div className="viewer-menu-key" aria-label="Blank/Junk highlight colours">
                          <span><i className="key-swatch key-bj-both" /> Pipeline + ground truth</span>
                          <span><i className="key-swatch key-bj-ours" /> Pipeline only</span>
                          <span><i className="key-swatch key-bj-truth" /> Ground truth only</span>
                          <span><i className="key-swatch key-duplicate" /> Duplicate</span>
                        </div>
                      ) : null}
                      <label>
                        <input
                          type="checkbox"
                          checked={highlightDuplicate}
                          onChange={() => setHighlightDuplicate((on) => !on)}
                        />
                        Highlight Duplicate
                      </label>
                      {highlightDuplicate ? (
                        <div className="viewer-menu-key" aria-label="Duplicate highlight colour">
                          <span><i className="key-swatch key-duplicate" /> Duplicate</span>
                        </div>
                      ) : null}
                      <label>
                        <input
                          type="checkbox"
                          checked={highlightNonReadable}
                          onChange={() => setHighlightNonReadable((on) => !on)}
                        />
                        Highlight Non-Readable
                      </label>
                      <label title="A divider in the thumbnails where each encounter starts">
                        <input
                          type="checkbox"
                          checked={showEncounters}
                          disabled={!imagingDoc}
                          onChange={() => setShowEncounters((on) => !on)}
                        />
                        Show Encounters
                      </label>
                      {highlightNonReadable ? (
                        <div className="viewer-menu-key" aria-label="Non-readable highlight colour">
                          <span><i className="key-swatch key-non-readable" /> Is Readable? = No</span>
                        </div>
                      ) : null}
                      <label>
                        <input
                          type="checkbox"
                          checked={colorByConfidence}
                          onChange={() => {
                            setColorByConfidence((on) => !on);
                            setColorByAccuracy(false);
                          }}
                        />
                        Color by Confidence
                      </label>
                      {colorByConfidence ? (
                        <div className="viewer-menu-key" aria-label="Confidence colours">
                          <select
                            className="viewer-menu-select"
                            aria-label="Confidence to colour by"
                            value={confidenceBasis}
                            onChange={(event) => setConfidenceBasis(event.target.value)}
                          >
                            <option value="page">Page Confidence</option>
                            {CONFIDENCE_FIELDS.map(([key, label]) => (
                              <option key={key} value={key}>{label}</option>
                            ))}
                          </select>
                          <span><i className="key-swatch key-conf-high" /> High</span>
                          <span><i className="key-swatch key-conf-medium" /> Medium</span>
                          <span><i className="key-swatch key-conf-low" /> Low</span>
                        </div>
                      ) : null}
                      {isScoringAdmin() ? (
                        <label className={accuracyAvailable ? undefined : "is-disabled"}
                          title={accuracyAvailable ? undefined : "No page of this chart has ground truth"}>
                          <input
                            type="checkbox"
                            checked={colorByAccuracy && accuracyAvailable}
                            disabled={!accuracyAvailable}
                            onChange={() => {
                              setColorByAccuracy((on) => !on);
                              setColorByConfidence(false);
                            }}
                          />
                          Color by Accuracy
                        </label>
                      ) : null}
                      {colorByAccuracy && accuracyAvailable ? (
                        <div className="viewer-menu-key" aria-label="Accuracy colours">
                          <select
                            className="viewer-menu-select"
                            aria-label="Accuracy to colour by"
                            value={accuracyBasis}
                            onChange={(event) => setAccuracyBasis(event.target.value)}
                          >
                            <option value="overall">Overall</option>
                            {LIVE_METRICS.map((metric) => (
                              <option key={metric.id} value={metric.id}>{metric.label}</option>
                            ))}
                          </select>
                          {accuracyBasis === "overall" ? (
                            <>
                              <span><i className="key-swatch key-conf-high" /> Good (5-7 match)</span>
                              <span><i className="key-swatch key-conf-medium" /> Fair (3-4)</span>
                              <span><i className="key-swatch key-conf-low" /> Bad (0-2)</span>
                            </>
                          ) : (
                            <>
                              <span><i className="key-swatch key-conf-high" /> Match</span>
                              <span><i className="key-swatch key-conf-medium" /> Partial</span>
                              <span><i className="key-swatch key-conf-low" /> No Match</span>
                            </>
                          )}
                          <span>No ground truth: no colour</span>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              </div>
            </div>
            <div
              className={`page-stage${isFullscreen ? " is-fullscreen" : ""}${isFullscreen && fsResultsOpen ? " has-fs-results" : ""}${stageClassName ? ` ${stageClassName}` : ""}`}
              ref={pageStageRef}
              {...stageProps}
            >
              {page ? (
                <>
                  {pageImageLoading && !fittedImageSize ? (
                    <div className="ocr-loading page-image-loading" aria-live="polite">
                      Loading page…
                    </div>
                  ) : null}
                  <div
                    className="page-image-wrap"
                    style={{
                      ...(fittedImageSize
                        ? { width: fittedImageSize.w, height: fittedImageSize.h }
                        : { visibility: "hidden", width: 1, height: 1 }),
                      ...imageStyle,
                      ...(viewRotation ? { transform: `${imageStyle.transform} rotate(${viewRotation}deg)` } : {}),
                    }}
                    onPointerDown={stageProps.onPointerDown}
                  >
                    <img
                      ref={pageImageRef}
                      className="page-image"
                      src={pageImageUrl(folderId, page.page_number, { corrected: useCorrected })}
                      alt={page.filename}
                      draggable={false}
                      onLoad={(e) => {
                        const img = e.currentTarget;
                        setPageImageLoading(false);
                        setImageNaturalSize({
                          w: img.naturalWidth,
                          h: img.naturalHeight,
                        });
                      }}
                      onError={(e) => {
                        setPageImageLoading(false);
                        imageFailed(e.currentTarget.src);
                      }}
                    />
                    {overlayBoxes.length > 0 && fittedImageSize ? (
                      <div className="page-header-overlay" aria-hidden="true">
                        {overlayBoxes.map((box, i) => (
                          <div
                            key={`${box.text}-${i}`}
                            className={`page-header-box${headerTier(box)}`}
                            title={box.text}
                            style={{
                              left: `${box.left * 100}%`,
                              top: `${box.top * 100}%`,
                              width: `${box.width * 100}%`,
                              height: `${Math.max(box.height * 100, 0.35)}%`,
                            }}
                          />
                        ))}
                      </div>
                    ) : null}
                  </div>
                </>
              ) : (
                <div className="ocr-empty">
                  {loadingFolder ? "Loading pages…" : "No pages in this chart"}
                </div>
              )}
              {/* Inside the fullscreen element, or the prompt would not show. */}
              {isFullscreen ? leaveModal : null}
              {isFullscreen && shot ? (
                <FullscreenShotPanel
                  preview={shot.preview}
                  title={`Chart ${shot.info.chartName} · Page ${shot.info.pageNumber} / ${shot.info.pageCount}`}
                  onSave={saveScreenshot}
                  onCancel={() => setShot(null)}
                />
              ) : null}
              {isFullscreen && shotError ? <div className="fs-shot-toast">{shotError}</div> : null}
              {isFullscreen && !shot ? (
                <FullscreenPageChrome
                  pageIndex={pageIndex}
                  pageCount={pageCount}
                  zoom={zoom}
                  zoomMin={ZOOM_MIN}
                  zoomMax={ZOOM_MAX}
                  label={page?.filename}
                  onZoomOut={() => zoomBy(-ZOOM_STEP)}
                  onZoomIn={() => zoomBy(ZOOM_STEP)}
                  onZoomReset={resetZoom}
                  onPrev={() => goToPage((i) => Math.max(0, i - 1))}
                  onNext={() => goToPage((i) => Math.min(pageCount - 1, i + 1))}
                  onJump={(idx) => goToPage(idx)}
                  onExitFullscreen={exitFullscreen}
                  chartName={folderName}
                  onScreenshot={takeScreenshot}
                  rotation={viewRotation}
                  onRotate={(by) => setViewRotation((r) => (r + by + 360) % 360)}
                />
              ) : null}
              {isFullscreen ? (
                // Inside the fullscreen element, or it would not show. Pointer and
                // wheel stop here so scrolling or clicking the table never pans the page.
                <aside
                  className={`fullscreen-results${fsResultsOpen ? " is-open" : ""}`}
                  aria-label="Page results"
                  title=""
                  onPointerDown={(e) => e.stopPropagation()}
                  onWheel={(e) => e.stopPropagation()}
                >
                  <button
                    type="button"
                    className="fullscreen-results-toggle"
                    onClick={() => setFsResultsOpen((v) => !v)}
                    aria-expanded={fsResultsOpen}
                    title={fsResultsOpen ? "Hide page results" : "Show page results"}
                  >
                    {fsResultsOpen ? (
                      <PanelRightClose size={15} aria-hidden="true" />
                    ) : (
                      <PanelRightOpen size={15} aria-hidden="true" />
                    )}
                    <span>Results</span>
                  </button>
                  {fsResultsOpen ? (
                    <div className="fullscreen-results-body">
                      {/* 2026-12-16 (user: "the same old view just expanded"): the side panel as it is -- Last Updated,
                          manifest strip, every column -- with the page on the left. */}
                      <ImagingPanel
                        tab="page"
                        fullView
                        shellManifest={folder?.manifest ?? null}
                        loading={loadingFolder || loadingImaging || (!imagingDoc && !imagingError)}
                        error={imagingError}
                        document={displayImagingDoc}
                        currentPage={imagingPage}
                        currentFileName={page?.filename ?? null}
                        extraction={extraction}
                        extractedPages={extractedPages}
                        groundTruthLeave={fsGroundTruthLeave}
                        onGroundTruthSaved={keepSavedGroundTruth}
                      />
                    </div>
                  ) : null}
                </aside>
              ) : null}
            </div>
            {bootDone && folder && folder.pages.length > 0 && (
              <div className="filmstrip" role="listbox" aria-label="Page thumbnails">
                {folder.pages.map((p, idx) => {
                  const level = pageLevels[idx];
                  const encounter = showEncounters ? encounterStarts.get(idx) : undefined;
                  const accLevel = colorByAccuracy && accuracyAvailable
                    ? accuracyColour(findImagingPage(displayImagingDoc, p)?.fileName ?? p.filename) : null;
                  const marks = [
                    pageMarkClass(findImagingPage(displayImagingDoc, p)),
                    colorByConfidence && level ? `mark-conf mark-conf-${level}` : "",
                    accLevel ? `mark-conf mark-conf-${accLevel}` : "",
                  ].filter(Boolean).join(" ");
                  return (
                  <Fragment key={p.filename}>
                  {encounter ? (
                    <div className="filmstrip-encounter" title={encounter.title} aria-label={encounter.title}>
                      <span>{encounter.label}</span>
                    </div>
                  ) : null}
                  <button
                    type="button"
                    className={`filmstrip-thumb${idx === pageIndex ? " active" : ""}${marks ? ` ${marks}` : ""}`}
                    onClick={() => goToPage(idx)}
                    aria-label={`Go to ${p.filename}`}
                    aria-selected={idx === pageIndex}
                    title={colorByConfidence && level ? `${p.filename} · ${levelLabel(level)} ${
                      confidenceBasis === "page" ? "" : `${CONFIDENCE_FIELDS.find(([key]) => key === confidenceBasis)?.[1] ?? ""} `
                    }confidence` : p.filename}
                  >
                    <img
                      src={pageImageUrl(folderId, p.page_number, {
                        thumb: true,
                        corrected:
                          useCorrected &&
                          pageNeedsCorrection(findImagingPage(imagingDoc, p)),
                      })}
                      alt=""
                      loading="lazy"
                      decoding="async"
                      onError={(e) => imageFailed(e.currentTarget.src)}
                    />
                    {(() => {
                      // 2026-12-06 (Overview step 11): a Progress Note page's tag, with Show Encounters.
                      const pnPage = showEncounters ? findImagingPage(displayImagingDoc, p) : null;
                      const tag = pnPage ? noteSectionLabel(pnPage) : "Not Applicable";
                      if (tag === "Not Applicable" || !pnPage) return null;
                      // 2026-12-11 (user): Main Section / Sign Page / Additional, with the page's place
                      // in its encounter (an Additional page has none).
                      const section = encounterSection(pnPage, displayImagingDoc?.pages ?? []) ?? tag;
                      const role = encounterRole(pnPage, displayImagingDoc?.pages ?? []);
                      const title = role
                        ? `Encounter #${pnPage.documentSeq} – ${role} · ${section}`
                        : `Encounter #${pnPage.documentSeq} · ${section}`;
                      return (
                        <span className={`thumb-pn-tag thumb-pn-${section === "Sign Page" ? "signature" : section === "Additional" ? "additional" : "note"}`} title={title}>
                          {section === "Sign Page" ? "Sign" : section === "Additional" ? "Add" : "Main"}
                        </span>
                      );
                    })()}
                  </button>
                  </Fragment>
                  );
                })}
              </div>
            )}
          </section>
          )}

          <section className="pane" aria-label="Output panel">
            <div className="pane-header pane-header-wrap">
              <div className="pane-header-main">
                <button
                  type="button"
                  className="pane-expand-btn"
                  onClick={() => setOutputExpanded((v) => !v)}
                  title={
                    outputExpanded
                      ? "Show page viewer"
                      : "Expand output to full width"
                  }
                  aria-label={
                    outputExpanded
                      ? "Show page viewer"
                      : "Expand output to full width"
                  }
                  aria-pressed={outputExpanded}
                >
                  {outputExpanded ? (
                    <PanelLeftOpen size={16} aria-hidden="true" />
                  ) : (
                    <PanelLeftClose size={16} aria-hidden="true" />
                  )}
                </button>
                <h2>
                  {outputMode === "ocr" ? "OCR Output" : "Imaging Output"}
                  {page && outputMode === "ocr" ? (
                    <span className="ocr-page-label"> · {page.filename}</span>
                  ) : null}
                </h2>
                {/* 2026-11-29 (user): the page viewer is hidden while the output is expanded, so
                    the pager comes here -- go to a page by number, or previous / next. */}
                {outputExpanded && pageCount > 0 ? (
                  <div className="pager-nav output-expanded-pager" role="group" aria-label="Pages">
                    <button
                      type="button"
                      disabled={pageIndex <= 0}
                      onClick={() => goToPage((i) => Math.max(0, i - 1))}
                      aria-label="Previous page"
                    >
                      <ChevronLeft size={16} />
                    </button>
                    <PageJump pageIndex={pageIndex} pageCount={pageCount} onJump={(idx) => goToPage(idx)} />
                    <button
                      type="button"
                      disabled={pageCount === 0}
                    title={pageIndex >= pageCount - 1 ? "Save (last page)" : undefined}
                      onClick={() => goToPage((i) => Math.min(pageCount - 1, i + 1))}
                      aria-label="Next page"
                    >
                      <ChevronRight size={16} />
                    </button>
                  </div>
                ) : null}
              </div>
              {outputMode === "ocr" && (
                <div className="ocr-toolbar-row">
                  <div className="output-tabs" role="tablist" aria-label="OCR views">
                    {OCR_TABS.map((kind) => (
                      <button
                        key={kind}
                        type="button"
                        role="tab"
                        aria-selected={ocrTab === kind}
                        className={ocrTab === kind ? "active" : ""}
                        onClick={() => setOcrTab(kind)}
                        // Tabs load on click, so an unfetched kind (undefined)
                        // must stay clickable; grey out only a fetched-empty one.
                        disabled={loadingOcr ? false : ocrByKind[kind] === ""}
                        title={
                          ocrByKind[kind] === ""
                            ? `${OCR_TAB_LABELS[kind]} unavailable`
                            : OCR_TAB_LABELS[kind]
                        }
                      >
                        {OCR_TAB_LABELS[kind]}
                      </button>
                    ))}
                  </div>
                  <div
                    className={`ocr-match-rate ${
                      loadingOcr ? "is-na" : matchRateToneClass(ocrMatch.rate)
                    }`}
                    title={matchRateTitle(ocrMatch)}
                    aria-label={`OCR match rate ${formatMatchRatePercent(ocrMatch.rate)}`}
                  >
                    <span className="ocr-match-label">Text Match Rate (across OCR)</span>
                    <span className="ocr-match-value">
                      {loadingOcr ? "…" : formatMatchRatePercent(ocrMatch.rate)}
                    </span>
                    {!loadingOcr && ocrMatch.count > 0 ? (
                      <span className="ocr-match-engines">
                        ({ocrMatch.count}{" "}
                        {ocrMatch.count === 1 ? "Method" : "Methods"})
                      </span>
                    ) : null}
                  </div>
                  <div
                    className={`ocr-quality-badge ${
                      pageQualityLabel
                        ? `is-${pageQualityLabel.toLowerCase()}`
                        : "is-na"
                    }`}
                    title={
                      pageQualityLabel
                        ? `Page quality from imaging analysis: ${pageQualityLabel}`
                        : "Page quality not available"
                    }
                    aria-label={`Quality ${pageQualityLabel ?? "NA"}`}
                  >
                    <span className="ocr-quality-label">Quality</span>
                    <span className="ocr-quality-value">
                      {loadingImaging && !pageQualityLabel
                        ? "…"
                        : pageQualityLabel ?? "NA"}
                    </span>
                  </div>
                  {showHeaderToggle ? (
                    <label className="ocr-section-headers-toggle">
                      <input
                        type="checkbox"
                        checked={showSectionHeaders}
                        onChange={(e) => setShowSectionHeaders(e.target.checked)}
                      />
                      Show Headers
                    </label>
                  ) : null}
                </div>
              )}
              {outputMode === "imaging" && (
                <div className="output-tabs" role="tablist" aria-label="Imaging views">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={imagingTab === "page"}
                    className={imagingTab === "page" ? "active" : ""}
                    onClick={() => openImagingTab("page")}
                  >
                    Page Details
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={imagingTab === "encounter"}
                    className={imagingTab === "encounter" ? "active" : ""}
                    onClick={() => openImagingTab("encounter")}
                  >
                    Encounter
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={imagingTab === "sequencing"}
                    className={imagingTab === "sequencing" ? "active" : ""}
                    onClick={() => openImagingTab("sequencing")}
                  >
                    Sequencing
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={imagingTab === "doc"}
                    className={imagingTab === "doc" ? "active" : ""}
                    onClick={() => openImagingTab("doc")}
                  >
                    Doc Summary
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={imagingTab === "member"}
                    className={imagingTab === "member" ? "active" : ""}
                    onClick={() => openImagingTab("member")}
                  >
                    Rejection Rules
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={imagingTab === "additional"}
                    className={imagingTab === "additional" ? "active" : ""}
                    onClick={() => openImagingTab("additional")}
                  >
                    Additional
                  </button>
                  {isScoringAdmin() ? (
                    <button
                      type="button"
                      role="tab"
                      aria-selected={imagingTab === "debug"}
                      className={imagingTab === "debug" ? "active" : ""}
                      onClick={() => openImagingTab("debug")}
                    >
                      Debug
                    </button>
                  ) : null}
                </div>
              )}
            </div>
            <div className="ocr-panel" role="tabpanel">
              {outputMode === "imaging" ? (
                <ImagingPanel
                  tab={imagingTab}
                  loading={
                    loadingFolder ||
                    loadingImaging ||
                    (!imagingDoc && !imagingError)
                  }
                  error={imagingError}
                  document={displayImagingDoc}
                  shellManifest={folder?.manifest ?? null}
                  currentPage={imagingPage}
                  currentFileName={page?.filename ?? null}
                  sectionHeaders={imagingSectionInfo.headers}
                  sectionHeadersSource={imagingSectionInfo.source}
                  sectionHeadersSkipped={imagingSectionInfo.skipped}
                  sectionHeadersLoading={loadingOcr}
                  imageNaturalSize={imageNaturalSize}
                  extraction={extraction}
                  extractedPages={extractedPages}
                  headerHighlight={headerHighlight}
                  onHeaderHighlight={setHeaderHighlight}
                  groundTruthLeave={groundTruthLeave}
                  onGroundTruthSaved={keepSavedGroundTruth}
                />
              ) : loadingOcr ? (
                <div className="ocr-loading">Loading OCR output…</div>
              ) : pageOcrLines ? (
                <div className="ocr-formatted" aria-label="OCR text">
                  {pageOcrLines.map((line, i) => {
                    if (line.kind === "heading") {
                      return (
                        <div
                          key={i}
                          className={`ocr-line ocr-heading ocr-heading-h${Math.min(line.level, 3)}`}
                        >
                          {line.text}
                        </div>
                      );
                    }
                    return (
                      <div key={i} className="ocr-line ocr-text">
                        {line.text || "\u00a0"}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <pre>{pageOcrText || "No OCR text for this page."}</pre>
              )}
            </div>
            {outputMode === "ocr" && (
              <div className="ocr-panel-footer">
                <button
                  type="button"
                  className="ocr-footer-btn"
                  disabled={loadingOcr || !canUseFull}
                  onClick={() => void copyFullOcr()}
                  title={`Copy full ${OCR_TAB_LABELS[ocrTab]} text`}
                >
                  <Copy size={14} aria-hidden="true" />
                  {copied ? "Copied" : "Copy"}
                </button>
                <button
                  type="button"
                  className="ocr-footer-btn primary"
                  disabled={loadingOcr || !canUseFull}
                  onClick={downloadFullOcr}
                  title={`Download full ${OCR_TAB_LABELS[ocrTab]} file`}
                >
                  <Download size={14} aria-hidden="true" />
                  Download
                </button>
              </div>
            )}
            {outputMode === "imaging" && (
              <div className="ocr-panel-footer">
                <button
                  type="button"
                  className="ocr-footer-btn"
                  disabled={loadingImaging || !imagingDoc}
                  onClick={downloadImagingDocCsv}
                  title="Download document imaging as CSV"
                >
                  <Download size={14} aria-hidden="true" />
                  Document CSV
                </button>
                <button
                  type="button"
                  className="ocr-footer-btn primary"
                  disabled={loadingImaging || !imagingDoc}
                  onClick={downloadImagingDocJson}
                  title="Download document imaging as JSON"
                >
                  <Download size={14} aria-hidden="true" />
                  Document JSON
                </button>
              </div>
            )}
          </section>
        </div>
      )}
      {isFullscreen ? null : leaveModal}
    </div>
    </SetChartReviewContext.Provider>
    </ChartReviewContext.Provider>
  );
}

/** true / false -> "Yes" / "No"; null stays null. */
function yesNo(value: boolean | null | undefined): string | null {
  return value === true ? "Yes" : value === false ? "No" : null;
}
