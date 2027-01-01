import { memberForDownload } from "./accuracy";
import { useEffect, useMemo, useRef, useState } from "react";
import { useScrollRestore } from "./viewState";
import { formatIst, formatIstPlain } from "./istTime";
import {
  CalendarClock,
  ChevronLeft,
  ChevronRight,
  Download,
  FileText,
  Filter,
  FileSpreadsheet,
  Gauge,
  Inbox,
  RefreshCw,
  RotateCcw,
  ScanSearch,
  Search,
  Trash2,
  CheckCircle2,
  BadgeCheck,
  Play,
  Users,
  X,
} from "lucide-react";
import { readSession } from "./session";
import PageMessage from "./PageMessage";
import { levelLabel } from "./confidenceLevel";
import { isQaUser } from "./qaColumn";
import {
  deleteFolder,
  errorDetail,
  nextAllocatedRecord,
  getAppConfig,
  getFoldersConfidence,
  rerunCharts,
  type FolderConfidence,
  getGroundTruthUpdates,
  setChartReview,
  formatBatchLabel,
  formatRunLabel,
  getFolderImaging,
  listFolders,
  OCR_STATUS_LABELS,
  type FolderListParams,
  type FolderSummary,
  type ImagingDocumentResponse,
  type ImagingPageResult,
  type OcrRunStatus,
  type PageGroundTruth,
} from "./api";
import { formatDuplicateDownload } from "./duplicateLabel";
import { RunAfterForm } from "./runAfter";
import {
  CheckListFilter,
  ClearAllFilters,
  ColumnFilterButton,
  CHART_META_FILTERS,
  META_FILTERS,
  MetaFilterBar,
  metaFilterCount,
  ConfidenceFilterForm,
  NumberRangeForm,
  confidenceFilterOn,
  rangeOn,
  type ConfidenceFilter,
  type MetaFilters,
  type NumberRange,
} from "./columnFilter";
import { fillDocDosForDownload } from "./ImagingPanel";

const PAGE_SIZE = 15;
const filterIcon = <Filter size={11} aria-hidden="true" />;
const LANDING_FILTERS_KEY = "advantmed_imaging_landing_filters";

type SortKey = "filename" | "pages" | "updated";
type SortDir = "asc" | "desc";

type LandingFilters = {
  query: string;
  statusFilter: OcrRunStatus[];
  runFilter: string[];
  batchFilter: string[];
  /** Source / Measure / Retrieval. */
  metaFilter: MetaFilters;
  /** ISO date-time (India time) the chart must have last run at or after; null = any time. */
  runAfter: string | null;
  /** Pages and Confidence column filters (2026-11-25, user). */
  pagesRange: NumberRange | null;
  confidenceFilter: ConfidenceFilter | null;
  /** QA Ground Truth Yes / No (2026-11-25, user): the testing user's column only. */
  qaFilter: string[];
  /** 2026-12-21 (user: "same as that of Accuracy View"): the Chart column's Language filter; [] = every language. */
  languageFilter: string[];
  sortKey: SortKey;
  sortDir: SortDir;
  page: number;
};

/** The list API's Pages / Confidence parameters from the two column filters. */
function columnParams(
  pagesRange: NumberRange | null,
  confidenceFilter: ConfidenceFilter | null,
  qaFilter: string[] = [],
  languageFilter: string[] = [],
): FolderListParams {
  return {
    language: languageFilter,
    // Only the testing user sees (and so can set) the QA column's filter.
    qa: isQaUser() ? qaFilter : [],
    pages_min: pagesRange?.min ?? null,
    pages_max: pagesRange?.max ?? null,
    confidence: confidenceFilter?.levels ?? [],
    confidence_min: confidenceFilter?.range?.min ?? null,
    confidence_max: confidenceFilter?.range?.max ?? null,
  };
}

function readRange(raw: unknown): NumberRange | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const n = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const range = { min: n(r.min), max: n(r.max) };
  return rangeOn(range) ? range : null;
}

function readConfidenceFilter(raw: unknown): ConfidenceFilter | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const filter = { levels: normalizeIdList(r.levels), range: readRange(r.range) };
  return confidenceFilterOn(filter) ? filter : null;
}

// 2026-12-16 (user): the review statuses are Status options too (a finished chart shows its review).
const STATUS_OPTIONS = [
  "IN_PROGRESS",
  "COMPLETED",
  "IMAGING_IN_PROGRESS",
  "IMAGING_COMPLETED",
  "REVIEW_IN_PROGRESS",
  "REVIEW_COMPLETED",
  "FAILED",
] as OcrRunStatus[];
const REVIEW_STATUS_LABELS: Record<string, string> = {
  REVIEW_IN_PROGRESS: "Review In Progress",
  REVIEW_COMPLETED: "Review Completed",
};

const STATUS_VALUES = new Set<string>(STATUS_OPTIONS);

function normalizeIdList(raw: unknown): string[] {
  if (Array.isArray(raw)) {
    return raw
      .filter((v): v is string => typeof v === "string")
      .map((v) => v.trim())
      .filter((v) => v && v !== "ALL");
  }
  if (typeof raw === "string") {
    const s = raw.trim();
    if (!s || s === "ALL") return [];
    return [s];
  }
  return [];
}

function normalizeStatusList(raw: unknown): OcrRunStatus[] {
  return normalizeIdList(raw).filter((v): v is OcrRunStatus => STATUS_VALUES.has(v));
}

/** The History list's saved search, filters and sort, unpaged: the order the
 * chart view's Next button walks. */
export function savedHistoryListParams(): FolderListParams {
  const saved = readLandingFilters();
  return {
    q: saved.query,
    status: saved.statusFilter,
    run: saved.runFilter,
    batch: saved.batchFilter,
    ...saved.metaFilter,
    run_after: saved.runAfter,
    ...columnParams(saved.pagesRange, saved.confidenceFilter, saved.qaFilter, saved.languageFilter),
    sort: saved.sortKey,
    sort_dir: saved.sortDir,
  };
}

/** History starts unfiltered (search and filters cleared, sort kept): arriving from
 * Accuracy View must not look as if its filters came along. */
export function clearLandingFilters(): void {
  try {
    const saved = readLandingFilters();
    const cleared: LandingFilters = {
      ...saved,
      query: "",
      statusFilter: [],
      runFilter: [],
      batchFilter: [],
      metaFilter: {},
      runAfter: null,
      pagesRange: null,
      confidenceFilter: null,
      qaFilter: [],
      languageFilter: [],
      page: 1,
    };
    sessionStorage.setItem(LANDING_FILTERS_KEY, JSON.stringify(cleared));
  } catch {
    // Blocked storage: nothing saved, so History starts unfiltered anyway.
  }
}

function readLandingFilters(): LandingFilters {
  const defaults: LandingFilters = {
    query: "",
    statusFilter: [],
    runFilter: [],
    batchFilter: [],
    metaFilter: {},
    runAfter: null,
    pagesRange: null,
    confidenceFilter: null,
    qaFilter: [],
    languageFilter: [],
    // Newest run first.
    sortKey: "updated",
    sortDir: "desc",
    page: 1,
  };
  try {
    const raw = sessionStorage.getItem(LANDING_FILTERS_KEY);
    if (!raw) return defaults;
    const parsed = JSON.parse(raw) as Partial<LandingFilters>;
    const sortKey =
      parsed.sortKey === "filename" || parsed.sortKey === "pages" || parsed.sortKey === "updated"
        ? parsed.sortKey
        : defaults.sortKey;
    const sortDir = parsed.sortDir === "desc" ? "desc" : "asc";
    const page =
      typeof parsed.page === "number" && parsed.page >= 1
        ? Math.floor(parsed.page)
        : 1;
    return {
      query: typeof parsed.query === "string" ? parsed.query : "",
      statusFilter: normalizeStatusList(parsed.statusFilter),
      runFilter: normalizeIdList(parsed.runFilter),
      batchFilter: normalizeIdList(parsed.batchFilter),
      metaFilter: Object.fromEntries(
        META_FILTERS.map(({ key }) => [key, normalizeIdList(parsed.metaFilter?.[key])]),
      ),
      runAfter: typeof parsed.runAfter === "string" && parsed.runAfter ? parsed.runAfter : null,
      pagesRange: readRange(parsed.pagesRange),
      confidenceFilter: readConfidenceFilter(parsed.confidenceFilter),
      qaFilter: normalizeIdList(parsed.qaFilter).filter((v) => v === "Yes" || v === "No"),
      languageFilter: normalizeIdList(parsed.languageFilter),
      sortKey,
      sortDir,
      page,
    };
  } catch {
    return defaults;
  }
}

type Props = {
  onView: (folderId: string, mode?: "ocr" | "imaging") => void;
  onOpenAccuracy?: () => void;
  onOpenManualReview?: () => void;
  /** 2027-01-01 (user): Admins and Leads -- assign records from one .xlsx. */
  onOpenAllocation?: () => void;
  /** 2027-01-01 (user): Start -- open the user's next allocated record in this tab. */
  onStart?: (folderId: string) => void;
};

function fmtUpdated(iso: string | null): string {
  return formatIstPlain(iso);
}

function statusClass(status: OcrRunStatus): string {
  switch (status) {
    case "COMPLETED":
    case "IMAGING_COMPLETED":
      return "status-pill status-completed";
    case "IMAGING_IN_PROGRESS":
      return "status-pill status-imaging";
    case "IN_PROGRESS":
      return "status-pill status-progress";
    case "FAILED":
      return "status-pill status-failed";
    default:
      return "status-pill status-queued";
  }
}

/** One column of the results CSV: its value, and where the page has one, the
 * ground-truth label written in a gt_<header> column right after it. */
type ResultsColumn = {
  header: string;
  value: (page: ImagingPageResult, status: string) => unknown;
  truth?: (gt: PageGroundTruth) => string | null | undefined;
};

const RESULTS_COLUMNS: ResultsColumn[] = [
  { header: "chartName", value: () => "" },
  { header: "pageName", value: (p) => p.fileName },
  // Member name / DOB / ID ground truth is Yes or No: whether it is on the page.
  { header: "memberName", value: (p) => p.memberName, truth: (gt) => gt.memberName },
  { header: "memberID", value: (p) => p.memberId, truth: (gt) => gt.memberId },
  { header: "confidence", value: (p) => p.memberConfidence },
  { header: "memberDob", value: (p) => p.memberDob, truth: (gt) => gt.memberDob },
  { header: "handwrittenOrPrinted", value: (p) => p.handwrittenOrPrinted },
  { header: "handwrittenOrPrintedConfidence", value: (p) => p.handwrittenOrPrintedConfidence ?? "" },
  { header: "documentType", value: (p) => p.documentType ?? "" },
  // 2026-11-29 (user): readability as Yes / No (an older run: its visibility).
  { header: "isReadable", value: (p) => (/\bblank\b/i.test(String(p.blankOrJunk ?? "")) ? "Not Applicable" : yesNo(p.isReadable ?? p.isVisible) ?? ""), truth: (gt) => gt.isVisible },
  { header: "handwrittenAreaPct", value: (p) => p.handwrittenAreaPct ?? "" },
  { header: "orientationAngle", value: (p) => p.orientationAngle, truth: (gt) => gt.rotation },
  { header: "tiltAngle", value: (p) => p.tiltAngle },
  { header: "mirrored", value: (p) => p.mirrored },
  { header: "pageQualityTag", value: (p) => p.pageQualityTag ?? "" },
  { header: "pageQualityConfidence", value: (p) => p.pageQualityConfidence },
  {
    header: "blankOrJunk",
    value: (p) => p.blankOrJunk ?? "NA",
    truth: (gt) => gtBlankOrJunk(gt),
  },
  {
    header: "isDuplicate",
    value: (p) =>
      p.isDuplicate == null
        ? "NA"
        : formatDuplicateDownload(p.isDuplicate, p.pageTypeConfidence, p.duplicateOf, p.isPartialDuplicate, p.isDuplicateContent),
  },
  {
    header: "pageType",
    value: (p) => p.pageType ?? "Not Available",
    // The accuracy report's rule: the Encounter Type label, else Page Type.
    truth: (gt) => gt.encounterType || gt.pageType,
  },
  { header: "pageTypeConfidence", value: (p) => p.pageTypeConfidence },
  { header: "dosFrom", value: (p) => p.docDosFrom ?? p.dosFrom, truth: (gt) => gt.dosFrom },
  { header: "dosTo", value: (p) => p.docDosTo ?? p.dosTo, truth: (gt) => gt.dosTo },
  { header: "dosConfidence", value: (p) => p.dosConfidence ?? "" },
  { header: "member_verification_status", value: (_p, status) => status },
  // 2026-12-14 (user): whether the name is the member's ("No (Multiple Patients)" with a second patient) and
  // the page's other patients; memberName / memberDob above are Final (LLM)'s (imagingDocToCsvRows).
  { header: "memberMatch", value: (p) => (p as DownloadPage).downloadMemberMatch ?? "" },
  { header: "memberOtherNames", value: (p) => (p as DownloadPage).downloadMemberOthers ?? "" },
];

type DownloadPage = ImagingPageResult & { downloadMemberMatch?: string; downloadMemberOthers?: string };

/** Ground-truth labels with no matching result column: last, with ground truth only. */
const GROUND_TRUTH_ONLY_COLUMNS: { header: string; truth: (gt: PageGroundTruth) => string | null | undefined }[] = [
  { header: "gt_codable", truth: (gt) => gt.codeable },
  { header: "gt_providerSignature", truth: (gt) => gt.providerSignature },
];

/** "Blank" / "Junk" / "No" from the separate Blank Page and Junk Page labels;
 * empty when neither is labelled. */
function gtBlankOrJunk(gt: PageGroundTruth): string {
  const yes = (v: string | null | undefined) => (v ?? "").trim().toLowerCase().startsWith("y");
  if (yes(gt.blankPage)) return "Blank";
  if (yes(gt.junkPage)) return "Junk";
  return (gt.blankPage ?? "").trim() || (gt.junkPage ?? "").trim() ? "No" : "";
}

function resultsHeaders(withTruth: boolean): string[] {
  const headers = RESULTS_COLUMNS.flatMap((column) =>
    withTruth && column.truth ? [column.header, `gt_${column.header}`] : [column.header],
  );
  return withTruth ? [...headers, ...GROUND_TRUTH_ONLY_COLUMNS.map((column) => column.header)] : headers;
}

function csvEscape(value: unknown): string {
  const s = value === null || value === undefined ? "" : String(value);
  if (/[",\n\r]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
  return s;
}

function verificationStatus(doc: ImagingDocumentResponse): string {
  return (
    doc.verifications?.[0]?.finalStatus ??
    doc.verification?.finalStatus ??
    ""
  );
}

function imagingDocToCsvRows(
  chartName: string,
  doc: ImagingDocumentResponse,
  withTruth: boolean,
): string[] {
  const status = verificationStatus(doc);
  // Blank where the page has no ground truth, or no label for the column.
  const truthOf = (page: ImagingPageResult, read: (gt: PageGroundTruth) => string | null | undefined) =>
    page.groundTruth ? (read(page.groundTruth) ?? "") : "";
  return fillDocDosForDownload(doc.pages).map((raw) => {
    const member = memberForDownload(raw, doc.manifest);
    const page: DownloadPage = { ...raw, memberName: member.name, memberDob: member.dob,
      downloadMemberMatch: member.match, downloadMemberOthers: member.others };
    return [
      ...RESULTS_COLUMNS.flatMap((column) => {
        const value = column.header === "chartName" ? chartName : column.value(page, status);
        return withTruth && column.truth ? [value, truthOf(page, column.truth)] : [value];
      }),
      ...(withTruth ? GROUND_TRUTH_ONLY_COLUMNS.map((column) => truthOf(page, column.truth)) : []),
    ]
      .map(csvEscape)
      .join(",");
  });
}

function downloadTextFile(filename: string, text: string, mime: string) {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export default function LandingPage({ onView, onOpenAccuracy, onOpenManualReview, onOpenAllocation, onStart }: Props) {
  const [starting, setStarting] = useState(false);
  const [startMessage, setStartMessage] = useState<string | null>(null);
  async function start() {
    if (!onStart) return;
    setStarting(true);
    setStartMessage(null);
    try {
      const next = await nextAllocatedRecord();
      if (next.chart) onStart(next.chart);
      else setStartMessage("No record allocated to you is waiting for review.");
    } catch (err) {
      setStartMessage(errorDetail(err, "Could not find your next record"));
    } finally {
      setStarting(false);
    }
  }
  const saved = useMemo(() => readLandingFilters(), []);
  const [folders, setFolders] = useState<FolderSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [summary, setSummary] = useState({ charts: 0, pages: 0, truth: 0 });
  const [runOptions, setRunOptions] = useState<string[]>([]);
  const [batchOptions, setBatchOptions] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(saved.page);
  const [query, setQuery] = useState(saved.query);
  const [sortKey, setSortKey] = useState<SortKey>(saved.sortKey);
  const [sortDir, setSortDir] = useState<SortDir>(saved.sortDir);
  const [statusFilter, setStatusFilter] = useState<OcrRunStatus[]>(
    saved.statusFilter,
  );
  const [runFilter, setRunFilter] = useState<string[]>(saved.runFilter);
  const [batchFilter, setBatchFilter] = useState<string[]>(
    saved.runFilter.length > 0 ? saved.batchFilter : [],
  );
  const [runAfter, setRunAfter] = useState<string | null>(saved.runAfter);
  const [pagesRange, setPagesRange] = useState<NumberRange | null>(saved.pagesRange);
  const [confidenceFilter, setConfidenceFilter] = useState<ConfidenceFilter | null>(saved.confidenceFilter);
  const [qaFilter, setQaFilter] = useState<string[]>(saved.qaFilter);
  const [languageFilter, setLanguageFilter] = useState<string[]>(saved.languageFilter);
  const [languageOptions, setLanguageOptions] = useState<string[]>([]);
  const [metaFilter, setMetaFilter] = useState<MetaFilters>(saved.metaFilter);
  const [metaOptions, setMetaOptions] = useState<Record<string, string[]>>({});
  const isAdmin = readSession()?.user.role === "admin";
  // 2026-11-25 (user): the testing user also sees which charts have QA ground truth.
  const showQa = isQaUser();
  const canMarkReviewed = readSession()?.user.role !== "viewer";
  const myId = readSession()?.user.id ?? null;
  // Admins, or the user who marked it, may clear a chart's Reviewed mark.
  const canClearReview = (folder: FolderSummary) =>
    isAdmin || (myId != null && folder.reviewed_by_id === myId);
  // Mark Reviewed (freezes the chart's ground truth) / clear it, after a confirm.
  const [reviewTarget, setReviewTarget] = useState<FolderSummary | null>(null);
  const [reviewBusy, setReviewBusy] = useState(false);
  // Marking: what the chart's review still lacks (null while it loads), warned about
  // before the mark is saved (2026-10-29, user).
  const [reviewMissing, setReviewMissing] = useState<string[] | null>(null);
  useEffect(() => {
    setReviewMissing(null);
    if (!reviewTarget || reviewTarget.reviewed) return;
    let live = true;
    getGroundTruthUpdates(reviewTarget.id)
      .then((updates) => live && setReviewMissing(updates.missing ?? []))
      .catch(() => live && setReviewMissing([]));
    return () => {
      live = false;
    };
  }, [reviewTarget]);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  // The in-app "are you sure" for an admin's Delete, and the note after it.
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; name: string; pages: number } | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  // Chart confidence per row (2026-11-19, user), loaded for the rows on screen.
  const [confidence, setConfidence] = useState<Record<string, FolderConfidence>>({});
  // Admin Rerun (2026-11-19, user): the chart, the pipeline to run on, reuse OCR.
  const [rerunTarget, setRerunTarget] = useState<{ id: string; name: string } | null>(null);
  const [rerunPipelines, setRerunPipelines] = useState<{ label: string; url: string }[]>([]);
  const [rerunPipeline, setRerunPipeline] = useState("");
  const [rerunSkipOcr, setRerunSkipOcr] = useState(true);
  const [rerunBusy, setRerunBusy] = useState(false);
  const [rerunError, setRerunError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  useEffect(() => {
    if (!notice) return;
    const t = window.setTimeout(() => setNotice(null), 6000);
    return () => window.clearTimeout(t);
  }, [notice]);
  const [downloadOpen, setDownloadOpen] = useState(false);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [downloadWithTruth, setDownloadWithTruth] = useState(false);
  const [downloadDone, setDownloadDone] = useState(0);
  const [downloadTotal, setDownloadTotal] = useState(0);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const downloadCancelRef = useRef(false);
  const loadSeq = useRef(0);

  async function load() {
    const seq = ++loadSeq.current;
    setLoading(true);
    setError(null);
    try {
      const data = await listFolders({
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
        q: query,
        status: statusFilter,
        run: runFilter,
        batch: batchFilter,
        ...metaFilter,
        run_after: runAfter,
        ...columnParams(pagesRange, confidenceFilter, qaFilter, languageFilter),
        sort: sortKey,
        sort_dir: sortDir,
      });
      if (seq !== loadSeq.current) return;
      setFolders(data.items);
      setTotal(data.total);
      setSummary({
        charts: data.imaging_completed_charts ?? 0,
        pages: data.imaging_completed_pages ?? 0,
        truth: data.ground_truth_charts ?? 0,
      });
      setRunOptions(data.run_options);
      setLanguageOptions(data.language_options ?? []);
      setBatchOptions(data.batch_options);
      setMetaOptions({
        scope: data.scope_options ?? [],
        source: data.source_options ?? [],
        measure: data.measure_options ?? [],
        retrieval: data.retrieval_options ?? [],
        tag: data.tag_options ?? [],
        cluster: data.cluster_options ?? [],
        reviewed: data.reviewed_options ?? [],
        truth: data.truth_options ?? [],
      });
      // Drop batch picks that are no longer valid for the selected run(s).
      setBatchFilter((prev) => {
        if (runFilter.length === 0) return prev.length === 0 ? prev : [];
        const allowed = new Set(data.batch_options);
        const next = prev.filter((b) => allowed.has(b));
        return next.length === prev.length ? prev : next;
      });
    } catch (err) {
      if (seq !== loadSeq.current) return;
      setError(err instanceof Error ? err.message : "Failed to load history");
    } finally {
      if (seq === loadSeq.current) setLoading(false);
    }
  }

  useEffect(() => {
    const t = window.setTimeout(() => {
      void load();
    }, query.trim() ? 200 : 0);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentional: reload on list controls
  }, [page, query, statusFilter, runFilter, batchFilter, metaFilter, runAfter, pagesRange, confidenceFilter, qaFilter, languageFilter, sortKey, sortDir]);

  useEffect(() => {
    try {
      const payload: LandingFilters = {
        query,
        statusFilter,
        runFilter,
        batchFilter,
        metaFilter,
        runAfter,
        pagesRange,
        confidenceFilter,
        qaFilter,
        languageFilter,
        sortKey,
        sortDir,
        page,
      };
      sessionStorage.setItem(LANDING_FILTERS_KEY, JSON.stringify(payload));
    } catch {
      /* ignore */
    }
  }, [query, statusFilter, runFilter, batchFilter, metaFilter, runAfter, pagesRange, confidenceFilter, qaFilter, languageFilter, sortKey, sortDir, page]);


  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  // Back to page 1 when a filter, the search or the sort really changes -- not on the first
  // render (the saved page stands, 2026-11-16, user), and not when React runs effects twice.
  const filterKey = JSON.stringify([query, sortKey, sortDir, statusFilter, runFilter, batchFilter, metaFilter, runAfter, pagesRange, confidenceFilter, qaFilter, languageFilter]);
  const lastFilterKey = useRef(filterKey);
  useEffect(() => {
    if (lastFilterKey.current === filterKey) return;
    lastFilterKey.current = filterKey;
    setPage(1);
  }, [filterKey]);

  // Only once the list has loaded: while it loads ``total`` is 0, and clamping then sent Back
  // from a chart to page 1 instead of the page the reader left (2026-11-16, user).
  useEffect(() => {
    if (!loading && page > totalPages) setPage(totalPages);
  }, [loading, page, totalPages]);

  const pageFolders = folders;
  const confidenceKey = folders.map((f) => f.id).join("|");
  useEffect(() => {
    if (!confidenceKey || !isAdmin) return undefined;
    let cancelled = false;
    getFoldersConfidence(confidenceKey.split("|"))
      .then((found) => {
        if (!cancelled) setConfidence((prev) => ({ ...prev, ...found }));
      })
      .catch(() => undefined); // the column stays empty
    return () => {
      cancelled = true;
    };
  }, [confidenceKey, isAdmin]);
  // Back from a chart: the scroll position too, once the rows are back (2026-11-16, user).
  const scrollRef = useScrollRestore("landing", !loading && folders.length > 0);

  const rangeStart = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const rangeEnd = Math.min(page * PAGE_SIZE, total);

  const pageNumbers = useMemo(() => {
    const maxButtons = 7;
    if (totalPages <= maxButtons) {
      return Array.from({ length: totalPages }, (_, i) => i + 1);
    }
    const pages = new Set<number>([1, totalPages, page]);
    for (let d = 1; pages.size < maxButtons - 1; d++) {
      if (page - d >= 1) pages.add(page - d);
      if (page + d <= totalPages) pages.add(page + d);
    }
    return [...pages].sort((a, b) => a - b);
  }, [page, totalPages]);

  const filterCount =
    (statusFilter.length ? 1 : 0) + (runFilter.length ? 1 : 0) + (batchFilter.length ? 1 : 0) + (runAfter ? 1 : 0) +
    (rangeOn(pagesRange) ? 1 : 0) + (confidenceFilterOn(confidenceFilter) ? 1 : 0) +
    (showQa && qaFilter.length ? 1 : 0) + (languageFilter.length ? 1 : 0) +
    metaFilterCount(metaFilter);

  function clearFilters() {
    setStatusFilter([]);
    setRunFilter([]);
    setBatchFilter([]);
    setMetaFilter({});
    setRunAfter(null);
    setPagesRange(null);
    setConfidenceFilter(null);
    setQaFilter([]);
    setLanguageFilter([]);
  }

  /** Admin: delete the chart's pipeline results after a confirmation naming it. */
  function askDelete(id: string, name: string, pages: number) {
    setDeleteError(null);
    setDeleteTarget({ id, name, pages });
  }

  /** Admin: run the chart again from its recorded blob source. */
  function askRerun(id: string, name: string) {
    setRerunError(null);
    setRerunTarget({ id, name });
    if (!rerunPipelines.length) {
      getAppConfig()
        .then((config) => {
          const targets = config.playground_targets ?? [];
          setRerunPipelines(targets);
          setRerunPipeline((current) => current || targets[0]?.url || "");
          if (!targets.length) setRerunError("Rerun is off: set CORE_PIPELINE_URLS in review-ui/.env");
        })
        .catch((err) => setRerunError(errorDetail(err, "Could not read the pipelines")));
    }
  }

  async function confirmRerun() {
    if (!rerunTarget || !rerunPipeline) return;
    setRerunBusy(true);
    setRerunError(null);
    try {
      const answer = await rerunCharts({ target: rerunPipeline, charts: [rerunTarget.id], skip_ocr: rerunSkipOcr });
      setNotice(`Chart ${rerunTarget.name} queued to run again on ${answer.target_label}${rerunSkipOcr ? " (OCR reused)" : ""}.`);
      setRerunTarget(null);
    } catch (err) {
      setRerunError(errorDetail(err, "Could not start the rerun"));
    } finally {
      setRerunBusy(false);
    }
  }

  async function confirmReview() {
    if (!reviewTarget) return;
    const marking = !reviewTarget.reviewed;
    setReviewBusy(true);
    setReviewError(null);
    try {
      const saved = await setChartReview(reviewTarget.id, marking);
      setFolders((rows) =>
        rows.map((row) =>
          row.id === reviewTarget.id
            ? {
                ...row,
                reviewed: saved.reviewed,
                reviewed_by: saved.reviewedBy ?? null,
                reviewed_by_id: saved.reviewedById ?? null,
                reviewed_at: saved.reviewedAt ?? null,
              }
            : row,
        ),
      );
      setNotice(
        marking
          ? `Chart ${reviewTarget.name} marked Reviewed. Its ground truth is frozen.`
          : `Chart ${reviewTarget.name}: Reviewed mark cleared. Its ground truth can be edited again.`,
      );
      setReviewTarget(null);
    } catch (err) {
      setReviewError(errorDetail(err, "Could not save the review mark"));
    } finally {
      setReviewBusy(false);
    }
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    const { id, name } = deleteTarget;
    setDeleting(id);
    setDeleteError(null);
    try {
      await deleteFolder(id);
      setDeleteTarget(null);
      setNotice(`Chart ${name} deleted. Its ground truth, manifest and files on disk are kept.`);
      await load();
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : "Could not delete the chart");
    } finally {
      setDeleting(null);
    }
  }

  function toggleSort(key: SortKey) {
    if (sortKey === key) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir(key === "filename" ? "asc" : "desc");
    }
  }

  function sortIndicator(key: SortKey): string {
    if (sortKey !== key) return "";
    return sortDir === "asc" ? " ↑" : " ↓";
  }

  function openDownloadDialog() {
    setDownloadError(null);
    setDownloadDone(0);
    setDownloadTotal(total);
    setDownloadBusy(false);
    setDownloadOpen(true);
  }

  function closeDownloadDialog() {
    // While charts are being fetched, Cancel stops after the current chart and
    // downloads the charts already finished (startDownloadResults closes the dialog).
    if (downloadBusy) {
      downloadCancelRef.current = true;
      return;
    }
    setDownloadOpen(false);
    setDownloadError(null);
  }

  async function startDownloadResults() {
    if (total === 0 || downloadBusy) return;
    downloadCancelRef.current = false;
    setDownloadBusy(true);
    setDownloadError(null);
    setDownloadDone(0);

    const withTruth = downloadWithTruth;
    const lines: string[] = [resultsHeaders(withTruth).join(",")];
    let processed = 0;
    try {
      const all = await listFolders({
        q: query,
        status: statusFilter,
        run: runFilter,
        batch: batchFilter,
        ...metaFilter,
        run_after: runAfter,
        ...columnParams(pagesRange, confidenceFilter, qaFilter, languageFilter),
        sort: sortKey,
        sort_dir: sortDir,
      });
      setDownloadTotal(all.items.length);
      for (const folder of all.items) {
        if (downloadCancelRef.current) break;
        try {
          const doc = await getFolderImaging(folder.id);
          lines.push(...imagingDocToCsvRows(folder.name, doc, withTruth));
        } catch {
          /* skip charts that fail to load; continue the pack */
        }
        processed += 1;
        setDownloadDone(processed);
      }
      const cancelled = downloadCancelRef.current;
      // Cancelled: the charts finished so far, if any.
      if (!cancelled || processed > 0) {
        const name = withTruth ? "imaging_export_with_ground_truth" : "imaging_export";
        downloadTextFile(
          cancelled ? `${name}_partial_${processed}_of_${all.items.length}.csv` : `${name}.csv`,
          `${lines.join("\n")}\n`,
          "text/csv;charset=utf-8",
        );
      }
      setDownloadOpen(false);
    } catch (err) {
      setDownloadError(err instanceof Error ? err.message : "Download failed");
    } finally {
      setDownloadBusy(false);
      downloadCancelRef.current = false;
    }
  }

  return (
    <div className="landing" ref={scrollRef}>
      <div className="landing-home">
        <div className="landing-intro">
          <div>
            <h1>History</h1>
            <p>Browse processed charts, and view OCR and Imaging Pipeline Results.</p>
          </div>
          <div className="landing-intro-actions">
            <button
              type="button"
              className="landing-file-viewer-btn"
              onClick={openDownloadDialog}
              disabled={total === 0 || loading}
              title={
                statusFilter.length > 0 ||
                query.trim() ||
                runFilter.length > 0 ||
                batchFilter.length > 0 ||
                metaFilterCount(metaFilter) > 0 ||
                runAfter
                  ? "Download results for charts matching current filters"
                  : "Download all imaging pipeline outputs as CSV"
              }
            >
              <Download size={15} aria-hidden="true" />
              Download Results
            </button>
            {onOpenAccuracy ? (
              <button
                type="button"
                className="landing-file-viewer-btn"
                onClick={onOpenAccuracy}
              >
                <Gauge size={15} aria-hidden="true" />
                Accuracy View
              </button>
            ) : null}
            {onOpenManualReview ? (
              <button
                type="button"
                className="landing-file-viewer-btn"
                onClick={onOpenManualReview}
              >
                <FileSpreadsheet size={15} aria-hidden="true" />
                Manual Review
              </button>
            ) : null}
            {onOpenAllocation ? (
              <button type="button" className="landing-file-viewer-btn" onClick={onOpenAllocation}>
                <Users size={15} aria-hidden="true" />
                Allocation
              </button>
            ) : null}
            {onStart ? (
              <button
                type="button"
                className="landing-file-viewer-btn primary"
                disabled={starting}
                title="Open your next allocated record: ones you started first, then the longest allocated"
                onClick={() => void start()}
              >
                <Play size={15} aria-hidden="true" />
                {starting ? "Starting…" : "Start"}
              </button>
            ) : null}
          </div>
        </div>
        {startMessage ? (
          <PageMessage kind="error" onClose={() => setStartMessage(null)}>
            {startMessage}
          </PageMessage>
        ) : null}

        {!loading && total === 0 && filterCount > 0 ? (
          // A filter that leaves nothing says so at the top, not only in the empty table.
          <div className="filter-empty-banner" role="status">
            No chart matches the filters.
            <ClearAllFilters count={filterCount} onClear={clearFilters} />
          </div>
        ) : null}

        {total > 0 && (
          <div
            className="landing-stats"
            aria-label="Summary"
            title="Imaging Completed charts among those listed (every stage finished)"
          >
            <div className="landing-stat">
              <span className="landing-stat-value">{summary.charts}</span>
              <span className="landing-stat-label">charts</span>
            </div>
            <div className="landing-stat-divider" />
            <div className="landing-stat">
              <span className="landing-stat-value">{summary.pages}</span>
              <span className="landing-stat-label">pages</span>
            </div>
            <div className="landing-stat-divider" />
            <div className="landing-stat">
              <span className="landing-stat-value">{summary.truth}</span>
              <span className="landing-stat-label">with ground truth available</span>
            </div>
            <span className="landing-stat-note">Imaging Completed only</span>
          </div>
        )}

        {error && <div className="error-banner">{error}</div>}
        {notice ? (
          <div className="success-banner" role="status">
            <CheckCircle2 size={15} aria-hidden="true" />
            <span>{notice}</span>
            <button type="button" className="success-banner-close" onClick={() => setNotice(null)} aria-label="Dismiss">
              <X size={14} />
            </button>
          </div>
        ) : null}

        <section className="landing-history" aria-label="History">
          <div className="landing-history-header">
            <div className="landing-history-title">
              <h2>History</h2>
              <span className="landing-history-count">{total}</span>
            </div>

            <div className="landing-toolbar">
              <label className="landing-search">
                <Search size={14} aria-hidden="true" />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search file / chart…"
                  aria-label="Search charts"
                />
              </label>

              <MetaFilterBar only={CHART_META_FILTERS} options={metaOptions} filters={metaFilter} onChange={setMetaFilter} />

              <ClearAllFilters count={filterCount} onClear={clearFilters} />

              <button
                type="button"
                className="landing-icon-btn"
                onClick={() => void load()}
                title="Refresh"
                aria-label="Refresh history"
                disabled={loading}
              >
                <RefreshCw size={15} />
              </button>
            </div>
          </div>

          <div className="landing-history-scroll">
            <table className="landing-history-table">
              <thead>
                <tr>
                  <th className={languageFilter.length ? "is-filtered" : undefined}>
                    <span className="column-th">
                      <button
                        type="button"
                        className={`th-sort${sortKey === "filename" ? " active" : ""}`}
                        onClick={() => toggleSort("filename")}
                      >
                        Chart{sortIndicator("filename")}
                      </button>
                      {/* 2026-12-21 (user: "same as that of Accuracy View"): the Language list (chart_list.language). */}
                      <ColumnFilterButton label="Language" active={languageFilter.length > 0} icon={filterIcon}>
                        {() => (
                          <CheckListFilter
                            options={languageOptions}
                            selected={languageFilter}
                            formatOption={(v) => v}
                            onChange={setLanguageFilter}
                          />
                        )}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  <th className={runFilter.length ? "is-filtered" : undefined}>
                    <span className="column-th">
                      <span className="column-th-label">Run</span>
                      <ColumnFilterButton label="Run" active={runFilter.length > 0} icon={filterIcon}>
                        {() => (
                          <CheckListFilter
                            options={runOptions}
                            selected={runFilter}
                            onChange={(next) => {
                              setRunFilter(next);
                              if (next.length === 0) setBatchFilter([]);
                            }}
                            formatOption={formatRunLabel}
                          />
                        )}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  <th className={batchFilter.length ? "is-filtered" : undefined}>
                    <span className="column-th">
                      <span className="column-th-label">Batch</span>
                      <ColumnFilterButton label="Batch" active={batchFilter.length > 0} icon={filterIcon}>
                        {() => (
                          <CheckListFilter
                            options={batchOptions}
                            selected={batchFilter}
                            onChange={setBatchFilter}
                            formatOption={formatBatchLabel}
                            lockedHint={runFilter.length === 0 ? "Select a run first (Run column)." : undefined}
                          />
                        )}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  <th className={rangeOn(pagesRange) ? "is-filtered" : undefined}>
                    <span className="column-th">
                      <button
                        type="button"
                        className={`th-sort${sortKey === "pages" ? " active" : ""}`}
                        onClick={() => toggleSort("pages")}
                      >
                        Pages{sortIndicator("pages")}
                      </button>
                      <ColumnFilterButton label="Pages" active={rangeOn(pagesRange)} icon={filterIcon}>
                        {(close) => (
                          <NumberRangeForm
                            value={pagesRange}
                            onApply={(next) => {
                              setPagesRange(next);
                              close();
                            }}
                          />
                        )}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  <th className={statusFilter.length ? "is-filtered" : undefined}>
                    <span className="column-th">
                      <span className="column-th-label">Status</span>
                      <ColumnFilterButton label="Status" active={statusFilter.length > 0} icon={filterIcon}>
                        {() => (
                          <CheckListFilter
                            options={STATUS_OPTIONS}
                            selected={statusFilter}
                            onChange={(next) => setStatusFilter(next as OcrRunStatus[])}
                            formatOption={(v) => OCR_STATUS_LABELS[v as OcrRunStatus] ?? REVIEW_STATUS_LABELS[v] ?? v}
                          />
                        )}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  {/* 2026-11-05 (user): Yes / No filters on these two columns. */}
                  <th className={metaFilter.truth?.length ? "is-filtered" : undefined} title="Client page labels loaded for this chart">
                    <span className="column-th">
                      <span className="column-th-label">Ground Truth</span>
                      <ColumnFilterButton label="Ground Truth" active={Boolean(metaFilter.truth?.length)} icon={filterIcon}>
                        {() => (
                          <CheckListFilter
                            options={metaOptions.truth ?? ["Yes", "No"]}
                            selected={metaFilter.truth ?? []}
                            onChange={(next) => setMetaFilter({ ...metaFilter, truth: next })}
                            formatOption={(v) => v}
                          />
                        )}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  {showQa ? (
                    <th
                      className={qaFilter.length ? "is-filtered" : undefined}
                      title="A QA Ground Truth file loaded in Manual Review covers this chart"
                    >
                      <span className="column-th">
                        <span className="column-th-label">QA Ground Truth</span>
                        <ColumnFilterButton label="QA Ground Truth" active={qaFilter.length > 0} icon={filterIcon}>
                          {() => (
                            <CheckListFilter
                              options={["Yes", "No"]}
                              selected={qaFilter}
                              onChange={setQaFilter}
                              formatOption={(v) => v}
                            />
                          )}
                        </ColumnFilterButton>
                      </span>
                    </th>
                  ) : null}
                  <th
                    className={`landing-col-reviewed${metaFilter.reviewed?.length ? " is-filtered" : ""}`}
                    title="Marked Reviewed: the chart's ground truth is frozen"
                  >
                    <span className="column-th">
                      <span className="column-th-label">Reviewed</span>
                      <ColumnFilterButton label="Reviewed" active={Boolean(metaFilter.reviewed?.length)} icon={filterIcon}>
                        {() => (
                          <CheckListFilter
                            options={metaOptions.reviewed ?? ["Yes", "No"]}
                            selected={metaFilter.reviewed ?? []}
                            onChange={(next) => setMetaFilter({ ...metaFilter, reviewed: next })}
                            formatOption={(v) => v}
                          />
                        )}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  {/* 2027-01-01 (user: Allocation): who the record is allocated to. */}
                  <th title="The reviewer this record is allocated to (Allocation)">Assigned To</th>
                  {/* 2026-11-29 (user): the Confidence column is for admins only. */}
                  {isAdmin ? (
                  <th
                    className={confidenceFilterOn(confidenceFilter) ? "is-filtered" : undefined}
                    title="Chart confidence: High = 80%+ of pages High; Low = 20%+ of pages Low; else Medium"
                  >
                    <span className="column-th">
                      <span className="column-th-label">Confidence</span>
                      <ColumnFilterButton label="Confidence" active={confidenceFilterOn(confidenceFilter)} icon={filterIcon}>
                        {() => <ConfidenceFilterForm value={confidenceFilter} onChange={setConfidenceFilter} />}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  ) : null}
                  <th className={runAfter ? "is-filtered" : undefined}>
                    <span className="column-th">
                      <button
                        type="button"
                        className={`th-sort${sortKey === "updated" ? " active" : ""}`}
                        onClick={() => toggleSort("updated")}
                      >
                        Last Run At{sortIndicator("updated")}
                      </button>
                      <ColumnFilterButton
                        label="Last Run At"
                        active={Boolean(runAfter)}
                        icon={<CalendarClock size={11} aria-hidden="true" />}
                        width={288}
                        popoverClassName="run-after-popover"
                      >
                        {(close) => (
                          <RunAfterForm
                            value={runAfter}
                            onApply={(next) => {
                              setRunAfter(next);
                              close();
                            }}
                          />
                        )}
                      </ColumnFilterButton>
                    </span>
                  </th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {loading && folders.length === 0 ? (
                  <tr>
                    <td colSpan={(showQa ? 12 : 11) - (isAdmin ? 0 : 1)} className="landing-history-empty">
                      <div className="landing-empty-state">
                        <div className="landing-empty-icon">
                          <RefreshCw size={18} />
                        </div>
                        <h3>Loading history…</h3>
                      </div>
                    </td>
                  </tr>
                ) : total === 0 ? (
                  <tr>
                    <td colSpan={(showQa ? 12 : 11) - (isAdmin ? 0 : 1)} className="landing-history-empty">
                      <div className="landing-empty-state">
                        <div className="landing-empty-icon">
                          <Inbox size={18} />
                        </div>
                        <h3>
                          {!query.trim() &&
                          statusFilter.length === 0 &&
                          runFilter.length === 0 &&
                          batchFilter.length === 0 &&
                          !runAfter &&
                          filterCount === 0
                            ? "No history found"
                            : "No matching charts"}
                        </h3>
                        <p>
                          {!query.trim() &&
                          statusFilter.length === 0 &&
                          runFilter.length === 0 &&
                          batchFilter.length === 0 &&
                          !runAfter &&
                          filterCount === 0
                            ? "Add charts under DATA_ROOT with pages/ and ocr/ outputs."
                            : "Try a different search, status, run, batch, or run-after filter."}
                        </p>
                      </div>
                    </td>
                  </tr>
                ) : (
                  pageFolders.map((folder) => (
                    <tr key={folder.id}>
                      <td className="landing-col-name" title={folder.name}>
                        {folder.name}
                        {/* 2026-12-20 (user: "history mode also add spanish"): the S badge Accuracy View shows. */}
                        {(folder.language ?? "").toLowerCase() === "spanish" ? (
                          <span className="chart-lang-badge" title="Spanish chart (chart_list.language)" aria-label="Spanish">S</span>
                        ) : null}
                      </td>
                      <td className="landing-col-num">{formatRunLabel(folder.run_id)}</td>
                      <td className="landing-col-num">{formatBatchLabel(folder.batch_id)}</td>
                      <td className="landing-col-num">{folder.page_count}</td>
                      <td>
                        {/* 2026-12-16 (user): a finished chart's Status is its review -- REVIEW COMPLETED (marked Reviewed),
                            REVIEW IN PROGRESS (some pages with ground truth). */}
                        {(() => {
                          const done = folder.ground_truth_pages ?? 0;
                          // Validation Added and Started are one: Review In Progress (2026-12-16, user).
                          const validation = folder.reviewed
                            ? "Review Completed"
                            : done > 0
                              ? "Review In Progress"
                              : null;
                          return validation && folder.ocr_status === "IMAGING_COMPLETED" ? (
                            <span
                              className={`status-pill ${folder.reviewed ? "chart-status-completed" : "chart-status-started"}`}
                              title={`${done} of ${folder.page_count} pages validated`}
                            >
                              {validation}
                            </span>
                          ) : (
                            <span className={statusClass(folder.ocr_status)}
                              title={folder.run_phase ? OCR_STATUS_LABELS[folder.ocr_status] : undefined}>
                              {folder.run_phase || OCR_STATUS_LABELS[folder.ocr_status]}
                            </span>
                          );
                        })()}
                      </td>
                      <td className="landing-col-num">
                        {folder.ground_truth_available ? "Yes" : "No"}
                      </td>
                      {showQa ? (
                        <td className="landing-col-num">{folder.qa_ground_truth_available ? "Yes" : "No"}</td>
                      ) : null}
                      <td className="landing-col-reviewed">
                        <button
                          type="button"
                          className={`reviewed-btn${folder.reviewed ? " is-reviewed" : ""}`}
                          disabled={folder.reviewed ? !canClearReview(folder) : !canMarkReviewed}
                          onClick={() => {
                            setReviewError(null);
                            setReviewTarget(folder);
                          }}
                          title={
                            folder.reviewed
                              ? `Reviewed by ${folder.reviewed_by || "a reviewer"} on ${formatIst(folder.reviewed_at)}` +
                                (canClearReview(folder) ? ". Click to clear the mark." : ". Reach out to an Admin to enable review.")
                              : canMarkReviewed
                                ? "Mark Reviewed: freezes this chart's ground truth"
                                : "Not reviewed"
                          }
                          aria-label={folder.reviewed ? `${folder.name}: reviewed` : `Mark ${folder.name} Reviewed`}
                          aria-pressed={Boolean(folder.reviewed)}
                        >
                          <BadgeCheck size={15} aria-hidden="true" />
                        </button>
                      </td>
                      <td className="landing-col-assigned">{folder.assigned_to || "-"}</td>
                      {isAdmin ? (
                      <td className="accuracy-col-confidence">
                        {confidence[folder.id]?.level ? (
                          <span
                            className={`history-conf level-text-${confidence[folder.id].level}`}
                            title={`${levelLabel(confidence[folder.id].level)} confidence · pages High ${confidence[folder.id].counts.high} · Medium ${confidence[folder.id].counts.medium} · Low ${confidence[folder.id].counts.low}`}
                          >
                            {Math.round((confidence[folder.id].value ?? 0) * 100)}%
                          </span>
                        ) : (
                          <span className="accuracy-conf-counts">-</span>
                        )}
                      </td>
                      ) : null}
                      <td className="landing-col-updated">
                        {fmtUpdated(folder.last_updated_at)}
                      </td>
                      <td>
                        <div className="landing-row-actions">
                          <button
                            type="button"
                            className="action-icon-btn"
                            onClick={() => onView(folder.id, "ocr")}
                            title="View OCR"
                            aria-label={`View OCR for ${folder.name}`}
                          >
                            <FileText size={16} aria-hidden="true" />
                            OCR
                          </button>
                          <button
                            type="button"
                            className="action-icon-btn"
                            onClick={() => onView(folder.id, "imaging")}
                            title="View Imaging"
                            aria-label={`View Imaging for ${folder.name}`}
                          >
                            <ScanSearch size={16} aria-hidden="true" />
                            Imaging
                          </button>
                          {isAdmin ? (
                            <button
                              type="button"
                              className="action-icon-btn action-icon-only"
                              onClick={() => askRerun(folder.id, folder.name)}
                              title="Run this chart again (admin)"
                              aria-label={`Rerun ${folder.name}`}
                            >
                              <RotateCcw size={16} aria-hidden="true" />
                            </button>
                          ) : null}
                          {isAdmin ? (
                            <button
                              type="button"
                              className="action-icon-btn action-icon-only action-delete-btn"
                              disabled={deleting === folder.id}
                              onClick={() => askDelete(folder.id, folder.name, folder.page_count)}
                              title="Delete this chart's pipeline results (admin)"
                              aria-label={`Delete ${folder.name}`}
                            >
                              <Trash2 size={16} aria-hidden="true" />
                            </button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>

          {total > 0 && (
            <div className="landing-pagination" aria-label="History pagination">
              <span className="landing-pagination-meta">
                {rangeStart}–{rangeEnd} of {total}
              </span>
              <div className="landing-pagination-controls">
                <button
                  type="button"
                  className="landing-page-btn"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  aria-label="Previous page"
                >
                  <ChevronLeft size={14} />
                </button>
                {pageNumbers.map((n, idx) => {
                  const prev = pageNumbers[idx - 1];
                  const showEllipsis = prev != null && n - prev > 1;
                  return (
                    <span key={n} className="landing-page-num-wrap">
                      {showEllipsis && <span className="landing-page-ellipsis">…</span>}
                      <button
                        type="button"
                        className={`landing-page-num${n === page ? " active" : ""}`}
                        onClick={() => setPage(n)}
                        aria-label={`Page ${n}`}
                        aria-current={n === page ? "page" : undefined}
                      >
                        {n}
                      </button>
                    </span>
                  );
                })}
                <button
                  type="button"
                  className="landing-page-btn"
                  disabled={page >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  aria-label="Next page"
                >
                  <ChevronRight size={14} />
                </button>
              </div>
            </div>
          )}
        </section>
      </div>

      {reviewTarget ? (
        <div
          className="modal-backdrop"
          role="presentation"
          onClick={() => {
            if (!reviewBusy) setReviewTarget(null);
          }}
        >
          <div
            className="modal-card"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="review-chart-title"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-card-header">
              <div className="blob-auth-title-row">
                <BadgeCheck size={18} aria-hidden="true" />
                <h2 id="review-chart-title">
                  {reviewTarget.reviewed ? "Clear the Reviewed mark?" : "Mark chart Reviewed?"}
                </h2>
              </div>
              <button
                type="button"
                className="modal-close"
                onClick={() => setReviewTarget(null)}
                disabled={reviewBusy}
                aria-label="Close"
              >
                <X size={16} />
              </button>
            </div>
            <p className="blob-auth-copy">
              {reviewTarget.reviewed ? (
                <>
                  <strong>{reviewTarget.name}</strong> was marked Reviewed by{" "}
                  {reviewTarget.reviewed_by || "a reviewer"} on {formatIst(reviewTarget.reviewed_at)}. Clearing
                  the mark lets its ground truth be edited again.
                </>
              ) : (
                <>
                  <strong>{reviewTarget.name}</strong>: its ground truth (page labels, page sequence,
                  encounters and the member decision) is frozen. To edit it again, you or an Admin can clear the mark.
                </>
              )}
            </p>
            {!reviewTarget.reviewed && reviewMissing === null ? (
              <p className="blob-auth-copy">Checking the review…</p>
            ) : null}
            {!reviewTarget.reviewed && reviewMissing && reviewMissing.length > 0 ? (
              <div className="review-incomplete" role="alert">
                <strong>You have incomplete reviews.</strong>
                <ul>
                  {reviewMissing.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
                <span>Mark Reviewed anyway?</span>
              </div>
            ) : null}
            {reviewError ? (
              <div className="error-banner" style={{ marginTop: "0.75rem" }}>
                {reviewError}
              </div>
            ) : null}
            <div className="download-results-actions">
              <button
                type="button"
                className="landing-file-viewer-btn"
                onClick={() => setReviewTarget(null)}
                disabled={reviewBusy}
              >
                Cancel
              </button>
              <button
                type="button"
                className="landing-file-viewer-btn landing-file-viewer-btn-primary"
                onClick={() => void confirmReview()}
                disabled={reviewBusy || (!reviewTarget.reviewed && reviewMissing === null)}
                autoFocus
              >
                <BadgeCheck size={15} aria-hidden="true" />
                {reviewBusy
                  ? "Saving…"
                  : reviewTarget.reviewed
                    ? "Clear mark"
                    : reviewMissing && reviewMissing.length > 0
                      ? "Mark Reviewed anyway"
                      : "Mark Reviewed"}
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {rerunTarget ? (
        <div className="modal-backdrop" role="presentation" onClick={() => { if (!rerunBusy) setRerunTarget(null); }}>
          <div className="modal-card" role="dialog" aria-modal="true" aria-labelledby="rerun-chart-title"
               onClick={(e) => e.stopPropagation()}>
            <div className="modal-card-header">
              <div className="blob-auth-title-row">
                <RotateCcw size={18} aria-hidden="true" />
                <h2 id="rerun-chart-title">Rerun chart?</h2>
              </div>
              <button type="button" className="modal-close" onClick={() => setRerunTarget(null)}
                      disabled={rerunBusy} aria-label="Close">
                <X size={16} />
              </button>
            </div>
            <p className="blob-auth-copy">
              <strong>{rerunTarget.name}</strong> runs again from the blob folder it was read from, into its
              own output folder. Its results are replaced when the run finishes.
            </p>
            <label className="rerun-field">
              Pipeline{" "}
              <select value={rerunPipeline} onChange={(e) => setRerunPipeline(e.target.value)} disabled={rerunBusy}>
                {rerunPipelines.map((t) => (
                  <option key={t.url} value={t.url}>{t.label} ({t.url})</option>
                ))}
              </select>
            </label>
            <label className="rerun-field">
              <input type="checkbox" checked={rerunSkipOcr} onChange={(e) => setRerunSkipOcr(e.target.checked)}
                     disabled={rerunBusy} />{" "}
              Reuse OCR (no new Azure Document Intelligence charge)
            </label>
            {rerunError ? <div className="error-banner" style={{ marginTop: "0.75rem" }}>{rerunError}</div> : null}
            <div className="download-results-actions">
              <button type="button" className="landing-file-viewer-btn" onClick={() => setRerunTarget(null)}
                      disabled={rerunBusy}>
                Cancel
              </button>
              <button type="button" className="landing-file-viewer-btn landing-file-viewer-btn-primary"
                      onClick={() => void confirmRerun()} disabled={rerunBusy || !rerunPipeline} autoFocus>
                <RotateCcw size={15} aria-hidden="true" />
                {rerunBusy ? "Starting…" : "Rerun"}
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {deleteTarget ? (
        <div
          className="modal-backdrop"
          role="presentation"
          onClick={() => {
            if (!deleting) setDeleteTarget(null);
          }}
        >
          <div
            className="modal-card"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="delete-chart-title"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-card-header">
              <div className="blob-auth-title-row">
                <Trash2 size={18} aria-hidden="true" />
                <h2 id="delete-chart-title">Delete chart?</h2>
              </div>
              <button
                type="button"
                className="modal-close"
                onClick={() => setDeleteTarget(null)}
                disabled={Boolean(deleting)}
                aria-label="Close"
              >
                <X size={16} />
              </button>
            </div>
            <p className="blob-auth-copy">
              <strong>{deleteTarget.name}</strong> ({deleteTarget.pages} page{deleteTarget.pages === 1 ? "" : "s"}):
              every pipeline result for it is removed from the database. Its ground truth, manifest
              row and files on disk are kept, so a re-run rebuilds it. This cannot be undone here.
            </p>
            {deleteError ? (
              <div className="error-banner" style={{ marginTop: "0.75rem" }}>
                Could not delete: {deleteError}
              </div>
            ) : null}
            <div className="download-results-actions">
              <button
                type="button"
                className="landing-file-viewer-btn"
                onClick={() => setDeleteTarget(null)}
                disabled={Boolean(deleting)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="landing-file-viewer-btn landing-file-viewer-btn-primary"
                onClick={() => void confirmDelete()}
                disabled={Boolean(deleting)}
                autoFocus
              >
                <Trash2 size={15} aria-hidden="true" />
                {deleting ? "Deleting…" : "Delete"}
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {downloadOpen ? (
        <div
          className="modal-backdrop"
          role="presentation"
          onClick={() => {
            if (!downloadBusy) closeDownloadDialog();
          }}
        >
          <div
            className="modal-card"
            role="dialog"
            aria-modal="true"
            aria-labelledby="download-results-title"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-card-header">
              <div className="blob-auth-title-row">
                <Download size={18} aria-hidden="true" />
                <h2 id="download-results-title">Download Results</h2>
              </div>
              <button
                type="button"
                className="modal-close"
                onClick={closeDownloadDialog}
                aria-label="Close"
              >
                <X size={16} />
              </button>
            </div>
            <p className="blob-auth-copy">
              This will take a few minutes. Results are built chart by chart for
              the {total} chart{total === 1 ? "" : "s"} in
              the current filter. Cancel while it runs to download the charts
              finished so far.
            </p>
            <div className="download-results-choice" role="radiogroup" aria-label="What to download">
              {(
                [
                  [false, "Results only", "The pipeline output, one row per page."],
                  [
                    true,
                    "Results with ground truth",
                    "Adds a gt_ column after each result that has a ground-truth label (member, visibility, orientation, blank / junk, page type, DOS), then gt_codable and gt_providerSignature at the end. Blank where a page has no label.",
                  ],
                ] as const
              ).map(([value, title, detail]) => (
                <label key={title} className={downloadWithTruth === value ? "active" : undefined}>
                  <input
                    type="radio"
                    name="download-results-choice"
                    checked={downloadWithTruth === value}
                    disabled={downloadBusy}
                    onChange={() => setDownloadWithTruth(value)}
                  />
                  <span>
                    <strong>{title}</strong>
                    <span>{detail}</span>
                  </span>
                </label>
              ))}
            </div>
            {downloadBusy || downloadDone > 0 ? (
              <div className="download-results-progress" aria-live="polite">
                <div className="download-results-progress-meta">
                  <span>
                    Charts processed: {downloadDone} / {downloadTotal}
                  </span>
                  <span>
                    {downloadTotal === 0
                      ? "0%"
                      : `${Math.round((downloadDone / downloadTotal) * 100)}%`}
                  </span>
                </div>
                <div
                  className="download-results-progress-track"
                  role="progressbar"
                  aria-valuemin={0}
                  aria-valuemax={downloadTotal}
                  aria-valuenow={downloadDone}
                >
                  <div
                    className="download-results-progress-fill"
                    style={{
                      width:
                        downloadTotal === 0
                          ? "0%"
                          : `${(downloadDone / downloadTotal) * 100}%`,
                    }}
                  />
                </div>
              </div>
            ) : null}
            {downloadError ? (
              <div className="error-banner" style={{ marginTop: "0.75rem" }}>
                {downloadError}
              </div>
            ) : null}
            <div className="download-results-actions">
              <button
                type="button"
                className="landing-file-viewer-btn"
                onClick={closeDownloadDialog}
                title={
                  downloadBusy
                    ? "Stop and download the charts finished so far"
                    : undefined
                }
              >
                {downloadBusy
                  ? `Cancel (download ${downloadDone} finished)`
                  : "Cancel"}
              </button>
              <button
                type="button"
                className="landing-file-viewer-btn landing-file-viewer-btn-primary"
                onClick={() => void startDownloadResults()}
                disabled={downloadBusy || total === 0}
              >
                {downloadBusy ? "Preparing…" : "Start download"}
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** true / false -> "Yes" / "No"; null stays null. */
function yesNo(value: boolean | null | undefined): string | null {
  return value === true ? "Yes" : value === false ? "No" : null;
}
