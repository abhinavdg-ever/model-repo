import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { addSequencing, emptySequencing } from "./sequencing";
import { formatIstPlain } from "./istTime";
import { createPortal } from "react-dom";
import {
  ArrowLeft,
  CalendarClock,
  ChevronLeft,
  Check,
  ChevronRight,
  ChevronDown,
  Copy,
  Download,
  ExternalLink,
  FileSpreadsheet,
  Filter,
  Info,
  Loader2,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { CONFIDENCE_FIELDS, HIGH_AT, LOW_BELOW, STRICT_FEATURES, bandFor, chartScore, levelLabel, metricScore, scoreLevel, type Level } from "./confidenceLevel";
import { downloadXlsx, formatBatchLabel, formatRunLabel, getAccuracyReport, getAllQaGroundTruth, type ImagingDocumentResponse } from "./api";
import { accuracyTruth, isQaUser, setAccuracyTruth, type AccuracyTruth } from "./qaColumn";
import { qaGroundTruth } from "./ImagingPanel";
import { saveAccuracyOrder } from "./chartSequence";
import { useScrollRestore, useViewState } from "./viewState";
import {
  CheckListFilter,
  ClearAllFilters,
  ColumnFilterButton,
  BLANK_META,
  passesIncludeExclude,
  CHART_META_FILTERS,
  MetaFilterBar,
  TopCheckFilter,
  tagLabel,
  metaFilterCount,
  ConfidenceFilterForm,
  NumberRangeForm,
  confidenceFilterOn,
  inNumberRange,
  passesConfidence,
  rangeOn,
  type ConfidenceFilter,
  type NumberRange,
  type MetaFilterKey,
  type MetaFilters,
} from "./columnFilter";
import { formatRunAfter as fmtRunAfter, ranAfter, RunAfterForm } from "./runAfter";
import { readGroundTruthSource } from "./groundTruthSource";
import { currentAccuracyBasis, isClientCopy, scoringMode, setAccuracyBasis, setFinalOverride, type AccuracyBasis } from "./clientView";
import {
  LIVE_METRICS,
  METRICS,
  MIN_LAST_RUN,
  MIN_LAST_RUN_LABEL,
  accuracyPercent,
  credMatchPercent,
  f1Percent,
  emptyRates,
  addRates,
  precisionPercent,
  recallPercent,
  formatCredMatch,
  formatDistribution,
  formatF1,
  formatPrecision,
  formatRecall,
  bandCounts,
  MATCH_BANDS,
  matchBand,
  matchCounts,
  OVERALL_STREAMS,
  pageAccuracyTableInBatches,
  tableCsv,
  type Table,
  chartAccuracyTable,
  scoreChart,
  sumMemberMatrix,
  sumRates,
  type MemberMatrix,
  sumTallies,
  type ChartAccuracy,
  type ClassRates,
  type MetricId,
  type PageAccuracy,
  type PageCall,
  type Tally,
  type Verdict,
  PARTIAL_WEIGHT,
  type ServiceCall,
  SERVICE_FAMILIES,
  isoDate,
} from "./accuracy";

type Props = {
  onBack: () => void;
  onOpenChart: (folderId: string) => void;
  /** The chart's URL, so it can open in a new tab. */
  chartHref: (folderId: string) => string;
};

function percentLabel(tally: Tally): string {
  const pct = accuracyPercent(tally);
  return pct == null ? "—" : `${pct}%`;
}

function fmtUpdated(iso: string | null | undefined): string {
  return formatIstPlain(iso);
}

/** Date on one line, time under it, so the column stays narrow. */
export function DateLines({ iso }: { iso: string | null | undefined }) {
  const text = fmtUpdated(iso);
  const cut = text.lastIndexOf(", ");
  if (cut < 0) return <>{text}</>;
  return (
    <>
      <span>{text.slice(0, cut)}</span>
      <span>{text.slice(cut + 2)}</span>
    </>
  );
}

/** An ⓘ that shows what a number means: on hover, and on click / tap. */
/** One titled block of an info popover; each line is drawn on its own. */
/** ``match``: the [row, column] cells that are matches, when they are not the diagonal. */
type InfoTable = { caption: string; head: string[]; rows: (string | number)[][]; match?: [number, number][] };

type InfoSection = {
  title?: string;
  lines: string[];
  /** A raw-count table (the Stats cross matrix): a caption, column heads, rows. */
  tables?: InfoTable[];
};

/** "A. B. C." -> ["A.", "B.", "C."]: one sentence per line. */
function sentences(text: string): string[] {
  return text
    .split(/(?<=\.)\s+(?=[A-Z("'])/)
    .map((line) => line.trim())
    .filter(Boolean);
}

/** Split on "; " outside brackets: "A (x; y); B" -> ["A (x; y)", "B"]. */
function measures(text: string): string[] {
  const out: string[] = [];
  let depth = 0;
  let start = 0;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === "(") depth += 1;
    else if (ch === ")") depth = Math.max(0, depth - 1);
    else if (ch === ";" && depth === 0) {
      out.push(text.slice(start, i));
      start = i + 1;
    }
  }
  out.push(text.slice(start));
  return out.map((line) => line.trim().replace(/\.$/, "")).filter(Boolean);
}

/** A metric's rule as sections: how it is scored, then its "Under X = Yes (…): A; B; C"
 * block with one measure per line. */
function ruleSections(title: string, rule: string): InfoSection[] {
  const at = rule.search(/\bUnder [^:]+:/);
  const head = at >= 0 ? rule.slice(0, at) : rule;
  const out: InfoSection[] = [{ title, lines: sentences(head) }];
  if (at >= 0) {
    const under = rule.slice(at);
    const colon = under.indexOf(":");
    out.push({
      title: under.slice(0, colon).trim(),
      lines: measures(under.slice(colon + 1)),
    });
  }
  return out;
}

// One width for every info box (2026-11-14, user): the Member stats tables fit without overflow.
const POP_WIDTH = 440;
const POP_MARGIN = 8;

/** ⓘ with a popover kept inside the window: fixed-position from the button, clamped
 * left and right, opening upwards when there is more room above, scrolling when long.
 * Rendered into document.body: .workspace's backdrop-filter would otherwise make
 * "fixed" relative to it, not to the window. */
/** A table as tab-separated text (caption, head, rows): pastes into Excel cells. */
function tableTsv(table: InfoTable): string {
  const cell = (value: string | number) => String(value).replace(/[\t\n\r]+/g, " ");
  const lines = [table.caption];
  if (table.head.length) lines.push(table.head.map(cell).join("\t"));
  for (const row of table.rows) lines.push(row.map(cell).join("\t"));
  return lines.join("\n");
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    // Older browsers / insecure origins: a hidden textarea and execCommand.
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  }
}

/** Copy a table (or all of them) for Excel (2026-11-14, user): just an icon, top right of
 * the table; a tick once copied. */
function CopyButton({ label, text }: { label: string; text: () => string }) {
  const [state, setState] = useState<"idle" | "done" | "failed">("idle");
  return (
    <button
      type="button"
      className="accuracy-info-copy"
      onMouseDown={(event) => event.preventDefault()}
      onClick={async () => {
        setState((await copyText(text())) ? "done" : "failed");
        window.setTimeout(() => setState("idle"), 1500);
      }}
      title={state === "done" ? "Copied" : state === "failed" ? "Copy failed" : `${label}: paste into Excel`}
      aria-label={label}
    >
      {state === "done" ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
    </button>
  );
}

/** A rendered table as tab-separated text for Excel: the heading, then every row's cells. */
function domTableTsv(table: HTMLTableElement | null | undefined, heading: string): string {
  if (!table) return "";
  const cell = (el: Element) => (el as HTMLElement).innerText.replace(/[\t\n\r]+/g, " ").trim();
  const lines = heading ? [heading] : [];
  for (const row of Array.from(table.rows)) lines.push(Array.from(row.cells).map(cell).join("\t"));
  return lines.join("\n");
}

/** 2026-11-25 (user): copy the table of the section it sits in (Confidence Analysis). */
function CopySectionTable({ label = "Copy table" }: { label?: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  return (
    <span ref={ref} className="confidence-copy">
      <CopyButton
        label={label}
        text={() => {
          const section = ref.current?.closest("section");
          const heading = (section?.querySelector("h3, h4") as HTMLElement | null)?.innerText.trim() ?? "";
          const group = (section?.closest(".confidence-group")?.querySelector(".confidence-group-title") as HTMLElement | null)
            ?.innerText.trim();
          return domTableTsv(section?.querySelector("table"), group ? `${group} · ${heading}` : heading);
        }}
      />
    </span>
  );
}

function InfoTip({ text, className }: { text: string | InfoSection[]; className?: string }) {
  const [place, setPlace] = useState<{ top?: number; bottom?: number; left: number; width: number; maxHeight: number } | null>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const blocks: InfoSection[] = typeof text === "string" ? [{ lines: sentences(text) }] : text;

  useEffect(() => {
    if (!place) return;
    const inside = (target: EventTarget | null) =>
      target instanceof Node && (popRef.current?.contains(target) || buttonRef.current?.contains(target));
    const close = (event: Event) => {
      if (!inside(event.target)) setPlace(null);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPlace(null);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", close);
    // Scrolling the page leaves the popover behind its button; scrolling inside it does not.
    window.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
    };
  }, [place]);

  function toggle() {
    if (place) {
      setPlace(null);
      return;
    }
    const rect = buttonRef.current?.getBoundingClientRect();
    if (!rect) return;
    const width = Math.min(POP_WIDTH, window.innerWidth - 2 * POP_MARGIN);
    const centre = rect.left + rect.width / 2;
    const left = Math.max(POP_MARGIN, Math.min(centre - width / 2, window.innerWidth - width - POP_MARGIN));
    const below = window.innerHeight - rect.bottom - POP_MARGIN - 6;
    const above = rect.top - POP_MARGIN - 6;
    setPlace(
      below >= 240 || below >= above
        ? { top: rect.bottom + 6, left, width, maxHeight: below }
        : { bottom: window.innerHeight - rect.top + 6, left, width, maxHeight: above },
    );
  }

  return (
    <span className={className ? `accuracy-info ${className}` : "accuracy-info"}>
      <button
        ref={buttonRef}
        type="button"
        className="accuracy-info-btn"
        aria-label="How this is calculated"
        aria-expanded={place !== null}
        onClick={toggle}
      >
        <Info size={13} aria-hidden="true" />
      </button>
      {place ? createPortal(
        <div
          ref={popRef}
          className="accuracy-info-pop"
          role="tooltip"
          style={{
            top: place.top,
            bottom: place.bottom,
            left: place.left,
            width: place.width,
            maxHeight: place.maxHeight,
          }}
        >
          {blocks.some((block) => block.tables?.length) ? (
            <div className="accuracy-info-copyall">
              <CopyButton
                label="Copy all tables"
                text={() => blocks.flatMap((block) => block.tables ?? []).map(tableTsv).join("\n\n")}
              />
            </div>
          ) : null}
          {blocks.map((block, index) => (
            <section key={index} className="accuracy-info-section">
              {block.title ? <h4>{block.title}</h4> : null}
              {block.lines.length > 1 ? (
                <ul>
                  {block.lines.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
              ) : block.lines.length === 1 ? (
                <p>{block.lines[0]}</p>
              ) : null}
              {(block.tables ?? []).map((table) => (
                <div key={table.caption} className="accuracy-info-table">
                <CopyButton label="Copy table" text={() => tableTsv(table)} />
                <table
                  key={table.caption}
                  className={`accuracy-info-matrix${table.match ? " has-match" : table.head[0].startsWith("GT") ? " is-cross" : ""}`}
                >
                  <caption>{table.caption}</caption>
                  <thead>
                    <tr>
                      {table.head.map((cell, i) => (
                        <th key={i} scope="col">{cell}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {table.rows.map((row, r) => (
                      <tr key={r}>
                        {row.map((cell, c) =>
                          c === 0 ? (
                            <th key={c} scope="row">{cell}</th>
                          ) : (
                            <td key={c} className={table.match?.some(([mr, mc]) => mr === r && mc === c) ? "is-match" : undefined}>
                              {cell}
                            </td>
                          ),
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
                </div>
              ))}
            </section>
          ))}
        </div>,
        document.body,
      ) : null}
    </span>
  );
}

/** "Match n · Partial n · No Match n", wrapping only between the parts. */
function Distribution({ tally, binary = false }: { tally: Tally; binary?: boolean }) {
  return (
    <>
      {formatDistribution(tally, binary)
        .split(" · ")
        .map((part, index) => (
          <Fragment key={part}>
            {index > 0 ? " · " : null}
            <span>{part}</span>
          </Fragment>
        ))}
    </>
  );
}

/** Class 1 pages in the ground truth: each is a TP or an FN (a rotated page
 * found at the wrong angle is an FN too). */
function classCases(rates: ClassRates): number {
  // Provider Signature: every page either side calls signed.
  if (hasCredMatch(rates)) return rates.tp + rates.fp + rates.fn;
  return rates.tp + rates.fn;
}

/** Provider Signature carries credMatch: its third figure is Cred. Match, not F1. */
function hasCredMatch(rates: ClassRates): boolean {
  return rates.credMatch != null;
}

/** Precision / Recall / F1 (Cred. Match for Provider Signature) for Class 1, label above value. */
function RatesGrid({ rates, compact = false }: { rates: ClassRates; compact?: boolean }) {
  return (
    <dl className="accuracy-class-grid">
      {[
        ["Precision", formatPrecision(rates)],
        ["Recall", formatRecall(rates)],
        // The table's narrow cells say "Cred M%"; the donut card spells it out.
        hasCredMatch(rates) ? [compact ? "Cred M%" : "Cred. M", formatCredMatch(rates)] : ["F1", formatF1(rates)],
      ].map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Table columns drawn narrower / wider than the rest (styles.css .accuracy-cell-narrow /
 * -wide / -member). */
const NARROW_METRICS = new Set(["pageType", "codeable"]);
const WIDE_METRICS = new Set(["signature"]);
const MEMBER_METRICS = new Set(["member"]);

/** One table cell: the donut card's numbers, compact. */
function CompactScore({
  tally,
  binary = false,
  rates,
  narrow = false,
  wide = false,
  member = false,
}: {
  tally: Tally;
  binary?: boolean;
  rates?: ClassRates;
  narrow?: boolean;
  wide?: boolean;
  /** Member Verification: the widest column. */
  member?: boolean;
}) {
  if (tally.scored === 0) return <>—</>;
  const size = narrow ? " accuracy-cell-narrow" : wide ? " accuracy-cell-wide" : member ? " accuracy-cell-member" : "";
  return (
    <div className={`accuracy-cell${size}`}>
      <strong>{percentLabel(tally)}</strong>
      <p className="accuracy-distribution">
        <Distribution tally={tally} binary={binary} />
      </p>
      {rates ? <RatesGrid rates={rates} compact /> : null}
    </div>
  );
}

const SCORE_INFO = "Accuracy = (Match + Partial) / scored pages: a Partial counts as a full match for now. Only Page Type has a Partial.";
const OVERALL_SCORE_INFO = "Accuracy = pages with all 7 matching / scored pages (a Page Type Partial counts as a match).";
const RATES_INFO =
  "On the Yes pages only. Precision = of the pipeline's Yes, the share right. " +
  "Recall = of the real Yes pages, the share found. F1 = their balance.";

function Donut({
  label,
  detail,
  tally,
  rates,
  ratesLabel,
  binary = false,
  info,
}: {
  label: string;
  detail: string;
  /** Replaces the default info sections (Member, 2026-11-14). */
  info?: InfoSection[];
  tally: Tally;
  /** Match or No Match only. */
  binary?: boolean;
  /** Class 1 counts: Precision, Recall and F1 are shown for them. */
  rates?: ClassRates;
  /** What Class 1 is ("Blank / Junk = Yes"). */
  ratesLabel?: string;
}) {
  const radius = 36;
  const cases = rates ? classCases(rates) : 0;
  const circumference = 2 * Math.PI * radius;
  const segments = [
    { key: "yes", count: tally.yes, tone: "accuracy-donut-yes", opacity: 1 },
    { key: "maybe", count: tally.maybe, tone: "accuracy-donut-maybe", opacity: 1 },
    { key: "no", count: tally.no, tone: "accuracy-donut-no", opacity: 1 },
  ];
  let offset = 0;
  const arcs = segments.flatMap((segment) => {
    if (tally.scored === 0 || segment.count === 0) return [];
    const length = (segment.count / tally.scored) * circumference;
    const arc = (
      <circle
        key={segment.key}
        className={`accuracy-donut-seg ${segment.tone}`}
        cx="50"
        cy="50"
        r={radius}
        strokeOpacity={segment.opacity < 1 ? segment.opacity : undefined}
        strokeDasharray={length >= circumference - 0.01 ? undefined : `${length} ${circumference - length}`}
        strokeDashoffset={-offset}
      />
    );
    offset += length;
    return [arc];
  });
  return (
    <figure className="accuracy-donut-card">
      <svg className="accuracy-donut" viewBox="0 0 100 100" role="img" aria-label={rates ? `${label} ${percentLabel(tally)}. ${formatDistribution(tally, binary)}. Precision ${formatPrecision(rates)}. Recall ${formatRecall(rates)}. ${hasCredMatch(rates) ? `Cred. M ${formatCredMatch(rates)}` : `F1 ${formatF1(rates)}`}` : `${label} ${percentLabel(tally)}. ${formatDistribution(tally, binary)}`}>
        <circle className="accuracy-donut-track" cx="50" cy="50" r={radius} />
        {arcs}
        <text className="accuracy-donut-pct" x="50" y={tally.scored > 0 ? 51 : 54}>
          {percentLabel(tally)}
        </text>
        {tally.scored > 0 ? (
          <text className="accuracy-donut-caption" x="50" y="64">
            Accuracy
          </text>
        ) : null}
      </svg>
      <InfoTip
        className="accuracy-info-corner"
        text={info ?? [
          ...ruleSections(label, detail),
          { title: "Accuracy score", lines: sentences(tally.fullOnly ? OVERALL_SCORE_INFO : SCORE_INFO) },
          ...(rates ? [{ title: "Precision, Recall, F1", lines: sentences(RATES_INFO) }] : []),
        ]}
      />
      <figcaption>{label}</figcaption>
      <p className="accuracy-distribution">
        <Distribution tally={tally} binary={binary} />
      </p>
      {rates ? (
        <div className="accuracy-class">
          {ratesLabel ? (
            <div className="accuracy-class-head">
              {ratesLabel} ({cases.toLocaleString()} {cases === 1 ? "case" : "cases"})
            </div>
          ) : null}
          <RatesGrid rates={rates} />
        </div>
      ) : null}
    </figure>
  );
}

const EXTRA_POP_WIDTH = 460;


/** Precision · Recall · F1 · Accuracy, then the 2 x 2 counts. */
/** Invoice / Duplicate (2026-11-14, user): only the pages either side calls Yes, so only
 * Precision and Recall (no Accuracy: the pages both call No are left out). */
function PrecisionRecallTable({ tp, fp, fn }: { tp: number; fp: number; fn: number }) {
  const ratio = (num: number, den: number) => (den > 0 ? `${Math.round((100 * num) / den)}%` : "—");
  const rows: [string, string | number][] = [
    ["Pages (Yes on either side)", tp + fp + fn],
    ["Both Yes", tp],
    ["Ground truth only", fn],
    ["Pipeline only", fp],
    [`Precision = Both / pipeline Yes (${tp} / ${tp + fp})`, ratio(tp, tp + fp)],
    [`Recall = Both / ground truth Yes (${tp} / ${tp + fn})`, ratio(tp, tp + fn)],
  ];
  return (
    <table className="accuracy-extra-matrix accuracy-extra-pr">
      <tbody>
        {rows.map(([label, value]) => (
          <tr key={label}>
            <th scope="row">{label}</th>
            <td>{typeof value === "number" ? value.toLocaleString() : value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** "Additional Metrics": a link at the top right of By metric (above Orientation) opening Readability
 * (2026-11-30, user) for the charts shown. Not part of the seven streams. Invoice and Duplicate moved to the
 * Confidence Analysis, by confidence (2026-12-19, user: "I dont need it in the other button"). */
function AdditionalMetrics({ readability }: { readability: ClassRates }) {
  const [place, setPlace] = useState<{ top: number; right: number } | null>(null);
  const linkRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!place) return;
    const close = (event: Event) => {
      const target = event.target;
      if (target instanceof Node && (popRef.current?.contains(target) || linkRef.current?.contains(target))) return;
      setPlace(null);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPlace(null);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
    };
  }, [place]);

  function toggle() {
    if (place) {
      setPlace(null);
      return;
    }
    const rect = linkRef.current?.getBoundingClientRect();
    if (!rect) return;
    setPlace({ top: rect.bottom + 6, right: Math.max(POP_MARGIN, window.innerWidth - rect.right) });
  }

  return (
    <>
      <button
        ref={linkRef}
        type="button"
        className="accuracy-extra-link"
        aria-expanded={place !== null}
        onClick={toggle}
      >
        Additional Metrics
      </button>
      {place
        ? createPortal(
            <div
              ref={popRef}
              className="accuracy-info-pop accuracy-extra-pop"
              role="dialog"
              aria-label="Additional Metrics"
              style={{ top: place.top, right: place.right, width: Math.min(EXTRA_POP_WIDTH, window.innerWidth - 2 * POP_MARGIN) }}
            >
              <section className="accuracy-info-section">
                <h4>Readability</h4>
                <PrecisionRecallTable tp={readability.tp} fn={readability.fn} fp={readability.fp} />
                <p className="accuracy-extra-rule">
                  Not readable = Yes: pages where the ground truth or the pipeline says Is Readable? = No.
                  Match on every scored page: {readability.tp + readability.tn} of {readability.tp + readability.tn + readability.fp + readability.fn}
                  {readability.tp + readability.tn + readability.fp + readability.fn
                    ? ` (${Math.round((100 * (readability.tp + readability.tn)) / (readability.tp + readability.tn + readability.fp + readability.fn))}%)`
                    : ""}. A blank page, Not Applicable or an unlabelled page is not scored.
                </p>
              </section>
            </div>,
            document.body,
          )
        : null}
    </>
  );
}

const OVERALL_RULE =
  "Per page: how many of the 7 streams match (Member, DOS, Page Type, Signature, Codability, Blank / Junk, Orientation). " +
  "Accuracy = pages with 7 of 7. Good = 5 to 7, Fair = 3 to 4, Bad = 0 to 2.";

const MEMBER_SIDES = [["yes", "Yes"], ["no", "No"], ["not_found", "Not Found"]] as const;

function share(num: number, den: number): string {
  return den > 0 ? `${num} / ${den} = ${Math.round((100 * num) / den)}%` : `${num} / 0 = —`;
}

/** Member's info (2026-11-14, user): Match rules, Page matches, Accuracy & precision
 * calculation with the real numbers, and Stats as ground truth x pipeline counts. */
/** The Yes universe (2026-11-14, user): the cases either side calls Yes, as a 2 x 2 cross tab
 * without the No / No cell; its accuracy, precision and recall on that denominator. */
function yesSection(classLabel: string, rates: ClassRates): InfoSection {
  const { tp, fp, fn } = rates;
  const universe = tp + fp + fn;
  return {
    title: `Yes cases only (${classLabel}; denominator = Yes on either side, ${universe})`,
    lines: [
      `Yes accuracy = Both Yes / Yes on either side = ${share(tp, universe)}`,
      `Yes precision = Both Yes / pipeline Yes = ${share(tp, tp + fp)}`,
      `Yes recall = Both Yes / ground truth Yes = ${share(tp, tp + fn)}`,
    ],
    tables: [{
      caption: "GT x Pipeline, Yes on either side (No / No left out)",
      head: ["GT \\ Pipeline", "Yes", "No", "Total"],
      rows: [
        ["Yes", tp, fn, tp + fn],
        ["No", fp, "—", fp],
        ["Total", tp + fp, fn, universe],
      ],
      match: [[0, 1]],
    }],
  };
}

/** A 2 x 2 cross tab from Class 1 counts: ground truth Yes / No down, pipeline Yes / No across. */
function classTable(caption: string, rates: ClassRates) {
  const { tp, fp, fn, tn } = rates;
  return {
    caption,
    head: ["GT \\ Pipeline", "Yes", "No", "Total"],
    rows: withTotals([
      ["Yes", tp, fn],
      ["No", fp, tn],
    ]),
  };
}

/** Each row's total on the right, and a Total row under it: the pipeline's column totals
 * (2026-11-14, user). */
function withTotals(rows: (string | number)[][]): (string | number)[][] {
  const sum = (cells: (string | number)[]) => cells.reduce<number>((a, b) => a + (typeof b === "number" ? b : 0), 0);
  const body = rows.map((row) => [...row, sum(row.slice(1))]);
  const width = body[0]?.length ?? 0;
  const totals: (string | number)[] = ["Total"];
  for (let c = 1; c < width; c += 1) totals.push(body.reduce((a, row) => a + Number(row[c] ?? 0), 0));
  return [...body, totals];
}

function pageMatchLines(tally: Tally, binary: boolean): string[] {
  const parts = [`Match ${tally.yes}`, ...(binary ? [] : [`Partial ${tally.maybe}`]), `No Match ${tally.no}`, `Scored ${tally.scored}`];
  return [parts.join(" · "), ...(tally.na ? [`Not available (no label): ${tally.na}`] : [])];
}

function rateLines(rates: ClassRates, classLabel: string): string[] {
  const { tp, fp, fn, tn } = rates;
  const precision = tp + fp ? tp / (tp + fp) : null;
  const recall = tp + fn ? tp / (tp + fn) : null;
  const f1 = precision != null && recall != null && precision + recall > 0
    ? `${Math.round((200 * precision * recall) / (precision + recall))}%` : "—";
  const lines = [
    `Yes accuracy = TP / (TP + FP + FN), only the cases either side calls Yes = ${share(tp, tp + fp + fn)}`,
    `Precision = TP / (TP + FP) = ${share(tp, tp + fp)}`,
    `Recall = TP / (TP + FN) = ${share(tp, tp + fn)}`,
    `F1 = ${f1} (${classLabel}: TP ${tp} · FP ${fp} · FN ${fn} · TN ${tn})`,
  ];
  if (rates.credCases != null) {
    lines.push(`Cred. M = matching credentials / pages signed in both (ground truth and pipeline) with ground-truth credentials = ${share(rates.credMatch ?? 0, rates.credCases)}`);
  }
  return lines;
}

/** Every other metric's info (2026-11-14, user): the same four sections as Member. */
function metricInfo(rule: string, tally: Tally, binary: boolean, rates?: ClassRates, classLabel = "",
                    extraTables: InfoTable[] = []): InfoSection[] {
  const accuracy = binary
    ? `Accuracy = Match / Scored = ${share(tally.yes, tally.scored)}`
    : `Accuracy = (Match + Partial) / Scored = (${tally.yes} + ${tally.maybe}) / ${tally.scored}` +
      (tally.scored ? ` = ${accuracyPercent(tally)}%` : "");
  return [
    { title: "Match rules", lines: sentences(rule) },
    { title: "Page matches", lines: pageMatchLines(tally, binary) },
    { title: "Accuracy & precision calculation", lines: [accuracy, ...(rates ? rateLines(rates, classLabel) : [])] },
    ...(rates || extraTables.length
      ? [{
          title: "Stats (raw counts; the diagonal matches)",
          lines: [],
          tables: [...extraTables, ...(rates ? [classTable(classLabel, rates)] : [])],
        }]
      : []),
    ...(rates ? [yesSection(classLabel, rates)] : []),
  ];
}

/** Provider Signature (2026-11-14, user): Credentials match on the pages whose ground truth has
 * credentials (any one shared is a match), the last section, one row. Since 2026-12-10 (user) only
 * pages both the ground truth and the pipeline call signed. */
function credentialSection(rates: ClassRates): InfoSection {
  const cases = rates.credCases ?? 0;
  const match = rates.credMatch ?? 0;
  return {
    title: "Credentials match (pages signed in both the ground truth and the pipeline, ground truth with credentials)",
    lines: [],
    tables: [{
      caption: "Any one credential shared is a Match",
      head: ["", "Match", "No Match", "Total"],
      rows: [["Pages", match, cases - match, cases]],
      match: [[0, 1]],
    }],
  };
}

/** Codability Stats (2026-11-14, user): ground truth Codable / Non-Codable x pipeline. */
function codableTables(matrix: MemberMatrix) {
  const at = (gt: string, pipe: string) => matrix.cells[`cod|${gt}|${pipe}`] ?? 0;
  const sides = [["codable", "Codable"], ["non_codable", "Non-Codable"], ["discharge", "Discharge"]] as const;
  return [{
    caption: "Codability (Blank / Junk = Non-Codable; Discharge shown, not scored)",
    head: ["GT \\ Pipeline", "Codable", "Non-Codable", "Discharge", "Total"],
    rows: withTotals(sides.map(([gt, label]) => [
      label, at(gt, "codable"), at(gt, "non_codable"), at(gt, "discharge"),
    ])),
  }];
}

/** DOS Yes (2026-11-14, user): Yes = a date on at least one side (both Not Found left out),
 * counted once per page. */
function dosYesSection(matrix: MemberMatrix): InfoSection {
  const n = (k: string) => matrix.cells[`page|${k}`] ?? 0;
  const match = n("match"), wrong = n("wrong"), gtOnly = n("gt_only"), pipeOnly = n("pipe_only");
  const universe = match + wrong + gtOnly + pipeOnly;
  return {
    title: `Yes cases only (a date on either side; denominator ${universe} pages)`,
    lines: [
      `Yes accuracy = right date / dated on either side = ${share(match, universe)}`,
      `Yes precision = right date / pipeline dated = ${share(match, match + wrong + pipeOnly)}`,
      `Yes recall = right date / ground truth dated = ${share(match, match + wrong + gtOnly)}`,
    ],
    tables: [{
      caption: "GT x Pipeline, a date on either side (both Not Found left out)",
      head: ["GT \\ Pipeline", "Same date", "Other date", "Not Found", "Total"],
      rows: [
        ["Date", match, wrong, gtOnly, match + wrong + gtOnly],
        ["Not Found", "—", pipeOnly, "—", pipeOnly],
        ["Total", match, wrong + pipeOnly, gtOnly, universe],
      ],
      match: [[0, 1]],
    }],
  };
}

/** DOS Stats (2026-11-14, user): From / To as Match, No Match, Not Found; then Both. */
function dosTables(matrix: MemberMatrix): InfoTable[] {
  const at = (key: string) => matrix.cells[key] ?? 0;
  const both = at("both|2");
  const notBoth = at("both|1") + at("both|0");
  // 2026-11-14 (user): From Match, To Match and Both Match in one table; Not Found = Not Found
  // counts as a Match.
  return [{
    caption: "DOS (Not Found = Not Found is a Match)",
    head: ["", "Match", "No Match", "Total"],
    rows: [
      ["From", at("from|match"), at("from|no_match"), at("from|match") + at("from|no_match")],
      ["To", at("to|match"), at("to|no_match"), at("to|match") + at("to|no_match")],
      ["Both (page)", both, notBoth, both + notBoth],
    ],
    match: [[0, 1], [1, 1], [2, 1]],
  }];
}

/** Both (2026-11-14, user): one row -- pages where both fields match, one does, neither. */
function bothTable(matrix: MemberMatrix, caption = "Both (Name & DOB, pages with both labelled)") {
  const n = (k: number) => matrix.cells[`both|${k}`] ?? 0;
  return {
    caption,
    head: ["", "Both Match", "One Match", "No Match", "Total"],
    rows: [["Pages", n(2), n(1), n(0), n(2) + n(1) + n(0)]] as (string | number)[][],
  };
}

function memberInfo(rule: string, tally: Tally, rates: ClassRates, matrix: MemberMatrix): InfoSection[] {
  const { tp, fp, fn, tn } = rates;
  const precision = tp + fp ? tp / (tp + fp) : null;
  const recall = tp + fn ? tp / (tp + fn) : null;
  const f1 = precision != null && recall != null && precision + recall > 0
    ? `${Math.round((200 * precision * recall) / (precision + recall))}%` : "—";
  const table = (field: "name" | "dob", caption: string) => {
    const at = (gt: string, pipe: string) => matrix.cells[`${field}|${gt}|${pipe}`] ?? 0;
    return {
      caption,
      head: ["GT \\ Pipeline", ...MEMBER_SIDES.map(([, l]) => l), "Total"],
      rows: withTotals(MEMBER_SIDES.map(([gt, l]) => [l, ...MEMBER_SIDES.map(([pipe]) => at(gt, pipe))])),
    };
  };
  return [
    { title: "Match rules", lines: sentences(rule) },
    {
      title: "Page matches",
      lines: [
        `Match ${tally.yes} · No Match ${tally.no} · Scored ${tally.scored}`,
        `Not scored: ${matrix.excluded} page${matrix.excluded === 1 ? "" : "s"} both call Blank / Junk, or a duplicate`,
      ],
    },
    {
      title: "Accuracy & precision calculation",
      lines: [
        `Accuracy = Match / Scored = ${share(tally.yes, tally.scored)}`,
        `Yes accuracy = TP / (TP + FP + FN), only the cases either side calls Yes = ${share(tp, tp + fp + fn)}`,
        `Precision = TP / (TP + FP) = ${share(tp, tp + fp)}`,
        `Recall = TP / (TP + FN) = ${share(tp, tp + fn)}`,
        `F1 = ${f1} (Yes = both Name and DOB found; TP ${tp} · FP ${fp} · FN ${fn} · TN ${tn})`,
      ],
    },
    {
      title: "Stats (raw counts; the diagonal matches)",
      lines: [],
      tables: [
        table("name", "Member Name"),
        table("dob", "Member DOB"),
        bothTable(matrix),
      ],
    },
    yesSection("Name & DOB = Yes", rates),
  ];
}

function pct(count: number, total: number): string {
  return total > 0 ? `${Math.round((100 * count) / total)}%` : "—";
}

/** Overall: one ring split by how many of the seven streams match (7 .. 0), each
 * slice labelled with its k, its pages and share on hover, and a 0..7 table beside it
 * (the chip colours are Good / Fair / Bad). */
function OverallDonut({ tally }: { tally: Tally }) {
  const radius = 36;
  const circumference = 2 * Math.PI * radius;
  const counts = matchCounts(tally);
  const total = tally.scored;
  const bands = bandCounts(tally);
  let offset = 0;
  const slices = counts.flatMap(([k, pages]) => {
    if (total === 0 || pages === 0) return [];
    const length = (pages / total) * circumference;
    const middle = ((offset + length / 2) / circumference) * 2 * Math.PI - Math.PI / 2;
    const slice = { k, pages, length, start: offset, x: 50 + radius * Math.cos(middle), y: 50 + radius * Math.sin(middle) };
    offset += length;
    return [slice];
  });
  return (
    <figure className="accuracy-donut-card accuracy-overall-card">
      <InfoTip
        className="accuracy-info-corner"
        text={[...ruleSections("Overall", OVERALL_RULE), { title: "Accuracy score", lines: sentences(OVERALL_SCORE_INFO) }]}
      />
      <div className="accuracy-overall-body">
        <div className="accuracy-overall-ring">
        <svg
          className="accuracy-donut accuracy-overall-donut"
          viewBox="0 0 100 100"
          role="img"
          aria-label={`Overall ${percentLabel(tally)}: ${counts.map(([k, pages]) => `${k} of ${OVERALL_STREAMS} matching ${pages}`).join(", ")}`}
        >
          <circle className="accuracy-donut-track" cx="50" cy="50" r={radius} />
          {slices.map((slice) => (
            <circle
              key={slice.k}
              className={`accuracy-donut-seg accuracy-match-${matchBand(slice.k)} accuracy-match-k${slice.k}`}
              cx="50"
              cy="50"
              r={radius}
              strokeDasharray={slice.length >= circumference - 0.01 ? undefined : `${slice.length} ${circumference - slice.length}`}
              strokeDashoffset={-slice.start}
            >
              <title>{`${slice.k}/${OVERALL_STREAMS} matching: ${slice.pages.toLocaleString()} ${slice.pages === 1 ? "page" : "pages"} (${pct(slice.pages, total)})`}</title>
            </circle>
          ))}
          {slices
            .filter((slice) => slice.length / circumference >= 0.05)
            .map((slice) => (
              <text key={`l${slice.k}`} className="accuracy-overall-callout" x={slice.x} y={slice.y + 1.6}>
                {slice.k}
              </text>
            ))}
          <text className="accuracy-donut-pct" x="50" y={total > 0 ? 51 : 54}>
            {percentLabel(tally)}
          </text>
          {total > 0 ? (
            <text className="accuracy-donut-caption" x="50" y="64">
              {OVERALL_STREAMS}/{OVERALL_STREAMS}
            </text>
          ) : null}
        </svg>
          <figcaption>Overall</figcaption>
        </div>
        <table className="accuracy-overall-legend">
          <thead>
            <tr>
              <th scope="col">Matching</th>
              <th scope="col">Pages</th>
              <th scope="col">%</th>
            </tr>
          </thead>
          <tbody>
            {counts.map(([k, pages]) => (
              <tr key={k} title={`${k}/${OVERALL_STREAMS} matching: ${pages.toLocaleString()} pages (${pct(pages, total)})`}>
                <td>
                  <span className={`accuracy-overall-chip accuracy-match-${matchBand(k)} accuracy-match-k${k}`} aria-hidden="true" />
                  {k}/{OVERALL_STREAMS}
                </td>
                <td>{pages.toLocaleString()}</td>
                <td>{pct(pages, total)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="accuracy-overall-bands">
        {MATCH_BANDS.map((item) => (
          <div key={item.id} className={`accuracy-overall-band accuracy-band-${item.id}`} title={`${item.label}: ${item.min}–${item.max} of ${OVERALL_STREAMS} matching`}>
            <span>
              {item.label} ({item.min}–{item.max})
            </span>
            <strong>{pct(bands[item.id], total)}</strong>
            <small>{bands[item.id].toLocaleString()} pages</small>
          </div>
        ))}
      </div>
    </figure>
  );
}

const CONF_LEVELS: Level[] = ["high", "medium", "low"];
/** Each accuracy metric's confidence feature (confidenceLevel.ts CONFIDENCE_FIELDS). */
const METRIC_FEATURE: Record<MetricId, string> = {
  member: "member", dos: "dos", blankJunk: "blank_junk", pageType: "page_type",
  codeable: "codability", signature: "provider", orientation: "orientation",
};

type LevelScore = { pages: number; yes: number; maybe: number; no: number };
const emptyScore = (): LevelScore => ({ pages: 0, yes: 0, maybe: 0, no: 0 });
function addVerdict(score: LevelScore, verdict: string | null | undefined): void {
  if (verdict !== "yes" && verdict !== "maybe" && verdict !== "no") return;
  score.pages += 1;
  score[verdict] += 1;
}
/** A page's overall as a match only when all seven streams match (a Page Type Partial already counts as a
 * match there); "maybe" (some streams miss) is a No Match -- never weighted like a metric's Partial. */
function fullOverall(verdict: Verdict | null | undefined): Verdict | null {
  return verdict === "yes" ? "yes" : verdict ? "no" : null;
}

function scorePct(score: LevelScore): string {
  // 2026-12-14 (user): a Partial counts as a full match for now (PARTIAL_WEIGHT).
  return score.pages ? `${Math.round((100 * (score.yes + PARTIAL_WEIGHT * score.maybe)) / score.pages)}%` : "—";
}

/** Confidence (2026-11-19, user), beside Additional Metrics: over the filtered charts' scored
 * pages, how confidence is spread (overall and per metric), the cross tab of page confidence
 * against the page's overall match, and each metric's accuracy at each of its confidence levels
 * -- High should be the most accurate. */
/** The Codability tab's i (2026-11-25, user; was the Agreement tab): Page Type and Codability
 * accuracy per model / keyword agreement tier. */
function agreementInfo(agreement: Map<string, { pageType: LevelScore; codable: LevelScore; conf: number; confN: number }>): InfoSection[] {
  return [{
    title: "Accuracy by model and keyword agreement",
    lines: [
      "A: the model's and the keywords' first choice are both the page type.",
      "B: model first, keywords 2nd-3rd. C: model first only.",
      "D: model 2nd-3rd, or same family. E: they disagree on the family.",
      "Accuracy should fall from A to E.",
    ],
    tables: [{
      caption: "Agreement",
      head: ["Tier", "Pages", "Page Type Accuracy", "Codability Accuracy", "Avg Page Type Confidence"],
      rows: AGREEMENT_TIERS.map((t) => {
        const e = agreement.get(t)!;
        return [t, e.pageType.pages.toLocaleString(), scorePct(e.pageType), scorePct(e.codable),
                e.confN ? `${Math.round((100 * e.conf) / e.confN)}%` : "—"];
      }),
    }],
  }];
}

/** The page classifier's model / keyword agreement tiers, best first (2026-11-24). */
const AGREEMENT_TIERS = ["A", "B", "C", "D", "E"] as const;

/** Confidence bands, top first: [label, lowest value] (2026-11-22, user): steps of 5 above 70%,
 * of 10 from 30% to 70%, one band under 30%. */
const BANDS: [string, number][] = [
  ...[95, 90, 85, 80, 75, 70].map((lo) => [`${lo}-${lo + 5}%`, lo / 100] as [string, number]),
  ...[60, 50, 40, 30].map((lo) => [`${lo}-${lo + 10}%`, lo / 100] as [string, number]),
  ["<30%", 0],
];

/** The % bands as table rows, coloured by the level each band falls in. */
const BAND_ROWS: [string, string][] = BANDS.map(([label, lo]) => [label, lo >= HIGH_AT ? "high" : lo >= LOW_BELOW ? "medium" : "low"]);
/** 2026-12-13 (user: "for page confidence view - below 50% group into single"): the Page Confidence
 * view's bands, everything under 50% one row. */
const PAGE_BANDS: [string, number][] = [...BANDS.filter(([, lo]) => lo >= 0.5), ["<50%", 0]];
const PAGE_BAND_ROWS: [string, string][] = PAGE_BANDS.map(([label, lo]) => [label, lo >= HIGH_AT ? "high" : lo >= LOW_BELOW ? "medium" : "low"]);
/** 2026-12-04 (user): the page buckets, Very High (every field at its own minimum) apart from High. */
const BUCKET_ROWS: [string, string][] = [["Very High", "high"], ["High", "high"], ["Medium", "medium"], ["Low", "low"]];
const bucketIndex = (pc: { level: Level | null; veryHigh?: boolean }) =>
  pc.veryHigh ? 0 : pc.level === "high" ? 1 : pc.level === "medium" ? 2 : 3;

/** 2026-11-23 (user): Orientation -- 1-point bands from 95. */
const STRICT_BANDS: [string, number][] = [
  ...[99, 98, 97, 96, 95].map((lo) => [`${lo}-${lo + 1}%`, lo / 100] as [string, number]),
  ...BANDS.slice(1),
];

/** 2026-11-24 (user): Blank / Junk and Provider Signature -- 99-100% (High), 95-99% as one band. */
const TOP_BANDS: [string, number][] = [["99-100%", 0.99], ["95-99%", 0.95], ...BANDS.slice(1)];
const TOP_FEATURES = new Set(["blank_junk", "provider"]);

/** The band a confidence falls in (index into ``bands``, BANDS by default). */
function bandIndex(value: number, bands: [string, number][] = BANDS): number {
  const i = bands.findIndex(([, lo]) => value >= lo);
  return i < 0 ? bands.length - 1 : i;
}

/** A metric's bands and the level of a band's lower edge (its row colour). */
/** 2026-12-21 (user: "I want like 10 bands only for each.. basis the distribution. min 6 - max 10"; "these should
 * be in 1s or in 5s"): 10 bands, top first. Half the pages or more at 95%+: 1% bands 99-100 .. 95-96, then 5% bands;
 * else 5% bands from 95-100. The last band is everything below. Empty bands at the bottom are merged into it (6 kept).
 * No values: BANDS. */
function distributionBands(values: number[], max = 10, min = 6, floor?: number): [string, number][] {
  const v = values.filter((x) => Number.isFinite(x));
  if (!v.length) return BANDS;
  const top = v.filter((x) => x >= 0.95).length * 2 >= v.length;
  const lows: number[] = top ? [99, 98, 97, 96, 95] : [95];
  // floor (2026-12-21, user): 5% bands down to it, then "<floor" -- however many bands that makes.
  while (floor != null ? lows[lows.length - 1] > floor : lows.length < max - 1) lows.push(lows[lows.length - 1] - 5);
  // An empty bottom band ("<X") goes: the band above becomes the bottom one ("<Y"), 6 bands kept.
  while (lows.length + 1 > min && !v.some((x) => x * 100 < lows[lows.length - 1] - 1e-9)) lows.pop();
  return bandsFrom(lows);
}

/** Bands from their lower edges in % (top first), the last band everything below. */
function bandsFrom(lows: number[]): [string, number][] {
  const out: [string, number][] = lows.map((lo, i) => [`${lo}-${i === 0 ? 100 : lows[i - 1]}%`, lo / 100]);
  out.push([`<${lows[lows.length - 1]}%`, 0]);
  return out;
}

/** Page Type, Codability, Provider Signature and Invoice (2026-12-21, user: "Invoice follow same as the page classification"). */
const PAGE_TYPE_BANDS = bandsFrom([95, 90, 85, 80, 70, 60, 50, 40]);

/** 2026-12-21 (user: "for member <50% combined; for DOS 60-80% combined; 40-60% combine, <40%; for blank junk <50%"). */
function metricBandSet(id: MetricId, values: number[]): [string, number][] {
  if (!values.length) return BANDS;
  if (id === "dos") return bandsFrom([95, 90, 85, 80, 60, 40]);
  // 2026-12-21 (user: "Oritentaion 80-90 combine; 70-80, 50-70; <50%").
  if (id === "orientation") return bandsFrom([99, 98, 97, 96, 95, 90, 80, 70, 50]);
  // 2026-12-21 (user: "page type - 70-80 combine; <30% not needed"; "same for codabiity"; "providersignature also same").
  if (id === "pageType" || id === "codeable" || id === "signature") return PAGE_TYPE_BANDS;
  if (id === "member" || id === "blankJunk") return distributionBands(values, 10, 6, 50);
  return distributionBands(values);
}

function metricBands(id: MetricId): [string, number][] {
  const feature = METRIC_FEATURE[id];
  return TOP_FEATURES.has(feature) ? TOP_BANDS : STRICT_FEATURES.has(feature) ? STRICT_BANDS : BANDS;
}


/** The scores, top first, for the accuracy-by-score tables. */
const SCORES = [5, 4, 3, 2, 1] as const;

type ConfidenceTab = "overview" | "invoice" | "duplicate" | "sequencing" | "report" | "serviceYear" | MetricId;

/** 2026-12-19 (user: "Can the Invoice and Duplicate by confidence be part of the confidence analysis?"): one
 * yes / no call by the pipeline's confidence band (a page with none is in the lowest band). Yes accuracy = both Yes /
 * Yes on either side (as the Accuracy view's Invoice / Duplicate Match); accuracy = every page. */
/** 2026-12-21 (user: "have another view on Precision, recall, fscore - not broken by confidence at the top. For
 * Blank/Junk also"): one row over every scored page. */
function YesNoSummary({ rows, title, pick }: {
  rows: ChartAccuracy[]; title: string;
  pick: (page: PageAccuracy) => { expected: boolean; predicted: boolean } | null | undefined;
}) {
  const c = { tp: 0, fp: 0, fn: 0, tn: 0 };
  for (const chart of rows) {
    for (const page of chart.pages) {
      const call = pick(page);
      if (!call) continue;
      c[call.expected ? (call.predicted ? "tp" : "fn") : call.predicted ? "fp" : "tn"] += 1;
    }
  }
  const pct = (n: number, d: number) => (d ? `${Math.round((100 * n) / d)}%` : "—");
  const all = c.tp + c.fp + c.fn + c.tn;
  return (
    <section>
      <h3>{title}: precision, recall, F-score<CopySectionTable /></h3>
      <table className="chart-details-table">
        <thead>
          <tr>
            <th className="num">Pages</th><th className="num">Both Yes</th><th className="num">Pipeline only</th>
            <th className="num">GT only</th><th className="num">Both No</th><th className="num">Accuracy</th>
            <th className="num">Precision</th><th className="num">Recall</th><th className="num">F-score (Yes Accuracy)</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td className="num">{all.toLocaleString()}</td><td className="num">{c.tp.toLocaleString()}</td>
            <td className="num">{c.fp.toLocaleString()}</td><td className="num">{c.fn.toLocaleString()}</td>
            <td className="num">{c.tn.toLocaleString()}</td><td className="num">{pct(c.tp + c.tn, all)}</td>
            <td className="num">{pct(c.tp, c.tp + c.fp)}</td><td className="num">{pct(c.tp, c.tp + c.fn)}</td>
            <td className="num">{pct(2 * c.tp, 2 * c.tp + c.fp + c.fn)}</td>
          </tr>
        </tbody>
      </table>
    </section>
  );
}

function CallsByConfidence({ rows, title, pick, rule, fixedBands }: {
  rows: ChartAccuracy[]; title: string; rule: string; pick: (page: PageAccuracy) => PageCall | null | undefined;
  fixedBands?: [string, number][];
}) {
  type Cell = { tp: number; fp: number; fn: number; tn: number };
  const empty = (): Cell => ({ tp: 0, fp: 0, fn: 0, tn: 0 });
  const BANDS = fixedBands ?? distributionBands(rows.flatMap((c) => c.pages.map((p) => pick(p)?.confidence)).filter((x): x is number => x != null));
  const bands = BANDS.map(empty);
  const total = empty();
  for (const chart of rows) {
    for (const page of chart.pages) {
      const call = pick(page);
      if (!call) continue;
      const key = call.expected ? (call.predicted ? "tp" : "fn") : call.predicted ? "fp" : "tn";
      bands[call.confidence == null ? BANDS.length - 1 : bandIndex(call.confidence, BANDS)][key] += 1;
      total[key] += 1;
    }
  }
  const pct = (n: number, d: number) => (d ? `${Math.round((100 * n) / d)}%` : "—");
  // 2026-12-21 (user: "For Invoice Pages and duplicate Both Yes, Pipeline Only, GT only, Both No, Precision, Recall,
  // F-score (Yes Accuracy)").
  const line = (label: string, c: Cell, className?: string) => (
    <tr key={label} className={className}>
      <td>{label}</td>
      <td className="num">{c.tp.toLocaleString()}</td><td className="num">{c.fp.toLocaleString()}</td>
      <td className="num">{c.fn.toLocaleString()}</td><td className="num">{c.tn.toLocaleString()}</td>
      <td className="num">{pct(c.tp, c.tp + c.fp)}</td><td className="num">{pct(c.tp, c.tp + c.fn)}</td>
      <td className="num">{pct(2 * c.tp, 2 * c.tp + c.fp + c.fn)}</td>
    </tr>
  );
  // 2026-12-21 (user: "Show like of the pages marked as invoice - how many were match or no match like blank junk"):
  // the pages the pipeline called Yes, by that call's confidence; Match = the ground truth says Yes too.
  const called = (c: Cell) => ({ pages: c.tp + c.fp, match: c.tp, no: c.fp });
  const calledLine = (label: string, c: Cell, className?: string) => {
    const k = called(c);
    return (
      <tr key={label} className={className}>
        <td>{label}</td><td className="num">{k.pages.toLocaleString()}</td><td className="num">{k.match.toLocaleString()}</td>
        <td className="num">{k.no.toLocaleString()}</td><td className="num">{pct(k.match, k.pages)}</td>
      </tr>
    );
  };
  return (
    <>
    <YesNoSummary rows={rows} title={title} pick={pick} />
    <section>
      <h3>{title}: pages called {title}, accuracy by confidence<CopySectionTable /></h3>
      <p className="chart-details-note">
        Only the pages the pipeline called {title}, by that call's confidence. Match: the ground truth agrees.
      </p>
      <table className="chart-details-table">
        <thead>
          <tr>
            <th>Confidence</th><th className="num">Pages</th><th className="num">Match</th>
            <th className="num">No Match</th><th className="num">Accuracy</th>
          </tr>
        </thead>
        <tbody>
          {BANDS.map(([label], i) => (bands[i].tp + bands[i].fp ? calledLine(label, bands[i]) : null))}
          {calledLine("Total", total, "chart-details-total")}
        </tbody>
      </table>
    </section>
    <section>
      <h3>
        {title}: accuracy by confidence band
        <CopySectionTable />
      </h3>
      <p className="chart-details-note">{rule}</p>
      <table className="chart-details-table">
        <thead>
          <tr>
            <th>Confidence</th><th className="num">Both Yes</th><th className="num">Pipeline only</th>
            <th className="num">GT only</th><th className="num">Both No</th><th className="num">Precision</th>
            <th className="num">Recall</th><th className="num">F-score (Yes Accuracy)</th>
          </tr>
        </thead>
        <tbody>
          {BANDS.map(([label], i) => (bands[i].tp + bands[i].fp + bands[i].fn + bands[i].tn ? line(label, bands[i]) : null))}
          {line("Total", total, "chart-details-total")}
        </tbody>
      </table>
    </section>
    </>
  );
}

/** 2026-12-19 (user: "sequencing accuracy by confidence too"): pages with a ground-truth sequence, the Algo.'s Main
 * pages by v9's page confidence (none: the lowest band), then its B/J pages (no confidence). Match = the same number,
 * J for J. A Main page with no Algo. number is left out. */
function SequencingByConfidence({ rows }: { rows: ChartAccuracy[] }) {
  const BANDS = distributionBands(rows.flatMap((c) => c.pages.map((p) => (p.sequenceCall && !p.sequenceCall.algoJunk
    && p.sequenceCall.match != null ? p.sequenceCall.confidence : null))).filter((x): x is number => x != null));
  const bands = BANDS.map(emptyScore);
  const junk = emptyScore();
  const total = emptyScore();
  for (const chart of rows) {
    for (const page of chart.pages) {
      const call = page.sequenceCall;
      if (!call || call.match == null) continue;
      const verdict = call.match ? "yes" : "no";
      addVerdict(call.algoJunk ? junk : bands[call.confidence == null ? BANDS.length - 1 : bandIndex(call.confidence, BANDS)], verdict);
      addVerdict(total, verdict);
    }
  }
  const line = (label: string, c: LevelScore, className?: string) => (
    <tr key={label} className={className}>
      <td>{label}</td><td className="num">{c.pages.toLocaleString()}</td><td className="num">{c.yes.toLocaleString()}</td>
      <td className="num">{c.no.toLocaleString()}</td>
      <td className="num">{c.pages ? `${Math.round((100 * c.yes) / c.pages)}%` : "—"}</td>
    </tr>
  );
  return (
    <section>
      <h3>
        Page Sequencing: accuracy by confidence band
        <CopySectionTable />
      </h3>
      <p className="chart-details-note">
        Pages with a ground-truth sequence. Main pages by the sequencing model's page confidence (a ranking, not
        calibrated; scan order has none); Blank / Junk / Duplicate pages (J) have none. Match = the same sequence.
      </p>
      <table className="chart-details-table">
        <thead>
          <tr><th>Confidence</th><th className="num">Pages</th><th className="num">Match</th><th className="num">No Match</th><th className="num">Accuracy</th></tr>
        </thead>
        <tbody>
          {BANDS.map(([label], i) => (bands[i].pages ? line(`Main ${label}`, bands[i]) : null))}
          {junk.pages ? line("B/J (J series)", junk) : null}
          {line("Total", total, "chart-details-total")}
        </tbody>
      </table>
    </section>
  );
}

function ConfidenceMetrics({ rows: allRows }: { rows: ChartAccuracy[] }) {
  const [open, setOpen] = useState(false);
  // 2026-12-14 (user: "Overall Confidence analysis give filter by Tag and Cluster or both"): every tab reads the
  // charts of the chosen tag and / or cluster.
  // The report's own tick-list filters ("Tag: All"), none ticked = all.
  const [tagPicks, setTagPicks] = useState<string[]>([]);
  const [clusterPicks, setClusterPicks] = useState<string[]>([]);
  const tagOptions = useMemo(() => tagChoices(allRows).filter((t) => t !== ALL_TAGS), [allRows]);
  const clusterOptions = useMemo(() => {
    const named = [...new Set(allRows.map((r) => r.chartCluster ?? "").filter(Boolean))].sort((a, b) => a.localeCompare(b));
    return [...named, ...(allRows.some((r) => !r.chartCluster) ? [NO_CLUSTER] : [])];
  }, [allRows]);
  const clusterRows = useMemo(() => !clusterPicks.length ? allRows
    : allRows.filter((r) => clusterPicks.includes(r.chartCluster || NO_CLUSTER)), [allRows, clusterPicks]);
  const rows = useMemo(() => !tagPicks.length ? clusterRows
    : clusterRows.filter((r) => tagPicks.some((t) => reportTagOf([r], t).length)), [clusterRows, tagPicks]);
  // 2026-11-19 (user): Overview, then one tab per metric with its accuracy by confidence decile.
  const [tab, setTab] = useState<ConfidenceTab>("overview");
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const data = useMemo(() => {
    if (!open) return null;
    const pageLevels: Record<Level, number> = { high: 0, medium: 0, low: 0 };
    const scored: { level: Level; value: number; critical: boolean; junk?: boolean }[] = [];
    // 2026-11-23 (user): pages by their own confidence band, against Match = every metric matching.
    const pageBands: LevelScore[] = Array.from({ length: PAGE_BANDS.length }, emptyScore);
    // 2026-11-23 (user): per metric, its accuracy on the pages of each PAGE confidence band.
    const pageMetricBands = new Map<MetricId, LevelScore[]>();
    for (const metric of LIVE_METRICS) pageMetricBands.set(metric.id, Array.from({ length: PAGE_BANDS.length }, emptyScore));
    // 2026-11-25 (user): per band, pages by how many streams match (0/7 .. 7/7).
    const streamRow = () => new Array<number>(OVERALL_STREAMS + 1).fill(0);
    const pageStreams = Array.from({ length: PAGE_BANDS.length }, streamRow);
    // 2026-12-04 (user): the same, by page bucket (Very High / High / Medium / Low).
    const bucketBands: LevelScore[] = Array.from({ length: BUCKET_ROWS.length }, emptyScore);
    const bucketMetricBands = new Map<MetricId, LevelScore[]>();
    for (const metric of LIVE_METRICS) bucketMetricBands.set(metric.id, Array.from({ length: BUCKET_ROWS.length }, emptyScore));
    const bucketStreams = Array.from({ length: BUCKET_ROWS.length }, streamRow);
    const perFeature = new Map<string, Record<Level, number>>();
    const cross: Record<Level, LevelScore> = { high: emptyScore(), medium: emptyScore(), low: emptyScore() };
    const byMetric = new Map<MetricId, Record<Level, LevelScore>>();
    for (const metric of LIVE_METRICS) byMetric.set(metric.id, { high: emptyScore(), medium: emptyScore(), low: emptyScore() });
    // 2026-12-13 (user): per metric, its pages by their score 5..1.
    const scoreBuckets = new Map<MetricId, LevelScore[]>();
    for (const metric of LIVE_METRICS) scoreBuckets.set(metric.id, SCORES.map(emptyScore));
    // Per metric, its pages by their own confidence band (BANDS, top first).
    const bandSets = new Map<MetricId, [string, number][]>();
    for (const metric of LIVE_METRICS) {
      const values: number[] = [];
      for (const row of rows) {
        for (const page of row.pages) {
          const value = page.features?.[METRIC_FEATURE[metric.id]];
          if (page.scores[metric.id] != null && value != null) values.push(value);
        }
      }
      bandSets.set(metric.id, metricBandSet(metric.id, values));
    }
    const metricBands = (id: MetricId) => bandSets.get(id)!;
    const deciles = new Map<MetricId, LevelScore[]>();
    for (const metric of LIVE_METRICS) deciles.set(metric.id, Array.from({ length: metricBands(metric.id).length }, emptyScore));
    // 2026-12-15 (user): Blank / Junk's F1 (Yes = blank or junk) in each of its confidence bands.
    const bjRates: ClassRates[] = Array.from({ length: metricBands("blankJunk").length }, emptyRates);
    // 2026-12-17 (user): the pages the algorithm called Blank / Junk, by that call's confidence.
    const bjCalled: LevelScore[] = Array.from({ length: metricBands("blankJunk").length }, emptyScore);
    // 2026-11-23 (user): charts by their own confidence band; Match = a page with every metric matching.
    const chartBands = Array.from({ length: BANDS.length }, () => ({ charts: 0, pages: 0, yes: 0, streams: new Array<number>(OVERALL_STREAMS + 1).fill(0) }));
    // 2026-11-25 (user): per metric, its accuracy on the pages of each CHART confidence band.
    const chartMetricBands = new Map<MetricId, LevelScore[]>();
    for (const metric of LIVE_METRICS) chartMetricBands.set(metric.id, Array.from({ length: BANDS.length }, emptyScore));
    const chartValues: number[] = [];
    for (const row of rows) {
      const cv = row.confidence?.value;
      if (cv != null) {
        chartValues.push(cv);
        const cb = chartBands[bandIndex(cv)];
        cb.charts += 1;
        for (const page of row.pages) {
          for (const metric of LIVE_METRICS) {
            const verdict = page.scores[metric.id];
            if (verdict != null) addVerdict(chartMetricBands.get(metric.id)![bandIndex(cv)], verdict);
          }
          if (!page.overall) continue;
          cb.pages += 1;
          if (page.overall === "yes") cb.yes += 1;
          if (page.matches != null) cb.streams[page.matches] += 1;
        }
      }
      for (const page of row.pages) {
        const pc = page.confidence;
        if (pc?.level && pc.value != null) {
          pageLevels[pc.level] += 1;
          scored.push({ level: pc.level, value: pc.value ?? 0, critical: Boolean(page.critical), junk: Boolean(page.junk) });
          if (page.overall) addVerdict(pageBands[bandIndex(pc.value, PAGE_BANDS)], fullOverall(page.overall));
          if (page.overall && page.matches != null) pageStreams[bandIndex(pc.value, PAGE_BANDS)][page.matches] += 1;
          const bucket = bucketIndex(pc);
          if (page.overall) addVerdict(bucketBands[bucket], fullOverall(page.overall));
          if (page.overall && page.matches != null) bucketStreams[bucket][page.matches] += 1;
          for (const metric of LIVE_METRICS) {
            const verdict = page.scores[metric.id];
            if (verdict != null) addVerdict(pageMetricBands.get(metric.id)![bandIndex(pc.value, PAGE_BANDS)], verdict);
            if (verdict != null) addVerdict(bucketMetricBands.get(metric.id)![bucket], verdict);
          }
          addVerdict(cross[pc.level], fullOverall(page.overall));
        }
        // Each metric on every page the accuracy scores it (2026-11-19, user): Blank / Junk
        // pages included, with that metric's own confidence.
        for (const metric of LIVE_METRICS) {
          const verdict = page.scores[metric.id];
          const key = METRIC_FEATURE[metric.id];
          const value = page.features?.[key];
          if (verdict == null || value == null) continue;
          const level = bandFor(key, value);
          const counts = perFeature.get(key) ?? { high: 0, medium: 0, low: 0 };
          counts[level] += 1;
          perFeature.set(key, counts);
          addVerdict(byMetric.get(metric.id)![level], verdict);
          addVerdict(deciles.get(metric.id)![bandIndex(value, metricBands(metric.id))], verdict);
          if (metric.id === "blankJunk" && page.blankJunkCall) {
            addRates(bjRates[bandIndex(value, metricBands(metric.id))], page.blankJunkCall.expected, page.blankJunkCall.predicted);
            if (page.blankJunkCall.predicted) addVerdict(bjCalled[bandIndex(value, metricBands(metric.id))], verdict);
          }
          addVerdict(scoreBuckets.get(metric.id)![5 - metricScore(key, value)], verdict);
        }
      }
    }
    const total = pageLevels.high + pageLevels.medium + pageLevels.low;
    // 2026-11-30 (user): the average of the pages' scores, banded; 2026-12-30: every page 1, a Junk page 0.5, capped.
    const score = chartScore(scored);
    // Every metric pooled, per level (each metric on each page it scores counts once).
    const pooled: Record<Level, LevelScore> = { high: emptyScore(), medium: emptyScore(), low: emptyScore() };
    for (const by of byMetric.values()) {
      for (const l of CONF_LEVELS) {
        pooled[l].pages += by[l].pages; pooled[l].yes += by[l].yes; pooled[l].maybe += by[l].maybe; pooled[l].no += by[l].no;
      }
    }
    // 2026-11-24 (user): Page Type and Codability accuracy per model / keyword agreement tier.
    const agreement = new Map<string, { pageType: LevelScore; codable: LevelScore; conf: number; confN: number }>();
    for (const t of AGREEMENT_TIERS) agreement.set(t, { pageType: emptyScore(), codable: emptyScore(), conf: 0, confN: 0 });
    for (const row of rows) {
      for (const page of row.pages) {
        const entry = page.tier ? agreement.get(page.tier) : undefined;
        if (!entry) continue;
        addVerdict(entry.pageType, page.scores.pageType);
        addVerdict(entry.codable, page.scores.codeable);
        const value = page.features?.page_type;
        if (value != null && page.scores.pageType != null) {
          entry.conf += value;
          entry.confN += 1;
        }
      }
    }
    const chartMean = chartValues.length ? Math.round((100 * chartValues.reduce((s, x) => s + x, 0)) / chartValues.length) : null;
    return { pageLevels, total, level: score?.level ?? null, reason: score?.reason ?? null, pageBands, pageMetricBands, pageStreams,
             bucketBands, bucketMetricBands, bucketStreams, chartBands, chartMetricBands, chartMean,
             mean: score ? Math.round(100 * score.value) : null, perFeature, cross, byMetric, pooled, deciles, scoreBuckets, agreement, bjRates,
             bjCalled, bandSets };
  }, [open, rows]);

  return (
    <>
      <button type="button" className="accuracy-extra-link" aria-expanded={open} onClick={() => setOpen(true)}>
        Confidence Analysis
      </button>
      {open && data
        ? createPortal(
            <div className="modal-backdrop" role="presentation" onClick={() => setOpen(false)}>
              <div className="modal-card chart-details-card confidence-metrics-card" role="dialog" aria-modal="true"
                   aria-labelledby="confidence-metrics-title" onClick={(event) => event.stopPropagation()}>
                <div className="modal-card-header">
                  <h2 id="confidence-metrics-title">
                    Confidence Analysis
                  </h2>
                  <button type="button" className="modal-close" onClick={() => setOpen(false)} aria-label="Close">
                    <X size={16} />
                  </button>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
                  <p className="chart-details-note" style={{ margin: 0 }}>
                    Average chart confidence · {rows.length.toLocaleString()} charts · {data.total.toLocaleString()} pages
                  </p>
                  {/* 2026-12-14 (user): as the report's own filters, on the right. */}
                  <div className="top-filter-bar" aria-label="Confidence Analysis filters" style={{ marginLeft: "auto" }}>
                    <TopCheckFilter label="Tag" options={tagOptions} selected={tagPicks} formatOption={tagLabel}
                                    onChange={setTagPicks} />
                    <TopCheckFilter label="Cluster" options={clusterOptions} selected={clusterPicks} onChange={setClusterPicks} />
                  </div>
                </div>
                <div className="output-tabs confidence-tabs" role="tablist" aria-label="Confidence Analysis views">
                  {(["overview", ...LIVE_METRICS.map((m) => m.id), "invoice", "duplicate", "sequencing", "serviceYear", "report"] as ConfidenceTab[]).map((id) => (
                    <button key={id} type="button" role="tab" aria-selected={tab === id}
                            className={tab === id ? "active" : undefined} onClick={() => setTab(id)}>
                      {id === "overview" ? "Overview" : id === "report" ? "Confidence Report" : id === "sequencing" ? "Page Sequencing"
                        : id === "invoice" ? "Invoice" : id === "duplicate" ? "Duplicate"
                        : id === "serviceYear" ? "Service Window"
                        : (LIVE_METRICS.find((m) => m.id === id)?.tableLabel ?? LIVE_METRICS.find((m) => m.id === id)?.label)}
                    </button>
                  ))}
                </div>
                {tab === "report" ? <ConfidenceReport rows={rows} tagRows={clusterRows} />
                  : tab === "sequencing" ? <SequencingReport rows={rows} />
                  : tab === "invoice" ? <CallsByConfidence rows={rows} title="Invoice" pick={(p) => p.invoiceCall} fixedBands={PAGE_TYPE_BANDS}
                      rule="Every scored page. Yes = Invoice: ground truth Is Invoice = Yes or an Invoice page type; pipeline: its Final page type is Invoice. Confidence: the page type's." />
                  : tab === "duplicate" ? <CallsByConfidence rows={rows} title="Duplicate" pick={(p) => p.duplicateCall}
                      rule="Pages with a ground-truth Is Duplicate. Yes = Duplicate (Partial counts as No on both sides). Confidence: the duplicate check's own (duplicate_confidence)." />
                  : tab === "serviceYear" ? <ServiceYearReport rows={rows} /> : tab !== "overview" ? (() => {
                  const metric = LIVE_METRICS.find((m) => m.id === tab)!;
                  const buckets = data.deciles.get(metric.id)!;
                  const feature = METRIC_FEATURE[metric.id];
                  const byScore = data.scoreBuckets.get(metric.id)!;
                  const partial = buckets.some((b) => b.maybe > 0);
                  const all = buckets.reduce((t, b) => ({ pages: t.pages + b.pages, yes: t.yes + b.yes, maybe: t.maybe + b.maybe, no: t.no + b.no }), emptyScore());
                  // 2026-12-21 (user: "Orientation pages, Match, No Match, Non 0 Match, Non 0 No Match, Overall Accuracy,
                  // Non Zero Recall"): the pages the ground truth turns (not 0°), by the same bands.
                  const orient = metric.id === "orientation";
                  const nonZero = data.bandSets.get(metric.id)!.map(() => ({ yes: 0, no: 0 }));
                  const turned = data.bandSets.get(metric.id)!.map(() => ({ yes: 0, no: 0 }));
                  if (orient) {
                    for (const chart of rows) {
                      for (const page of chart.pages) {
                        const verdict = page.scores.orientation;
                        const value = page.features?.[feature];
                        const gt = String(page.values?.["GT_Orientation"] ?? "").trim();
                        // 2026-12-21 (user: "Add another view like for match/no match with non zero predictions"): the
                        // pages the pipeline turned (not 0°), by the same bands.
                        const algo = String(page.values?.["Algo_Orientation"] ?? "").trim();
                        if (verdict != null && value != null && algo && Number(algo) !== 0) {
                          turned[bandIndex(value, data.bandSets.get(metric.id)!)][verdict === "no" ? "no" : "yes"] += 1;
                        }
                        if (verdict == null || value == null || !gt || Number(gt) === 0) continue;
                        nonZero[bandIndex(value, data.bandSets.get(metric.id)!)][verdict === "no" ? "no" : "yes"] += 1;
                      }
                    }
                  }
                  const nzAll = nonZero.reduce((t, b) => ({ yes: t.yes + b.yes, no: t.no + b.no }), { yes: 0, no: 0 });
                  const nzPct = (b: { yes: number; no: number }) => (b.yes + b.no ? `${Math.round((100 * b.yes) / (b.yes + b.no))}%` : "—");
                  return (
                    <>
                    {metric.id === "blankJunk" ? <YesNoSummary rows={rows} title="Blank / Junk" pick={(p) => p.blankJunkCall} /> : null}
                    <section>
                      <h3>
                        {metric.label}: accuracy by confidence band
                        {/* 2026-11-25 (user): the model / keyword agreement as an i on Codability. */}
                        {metric.id === "codeable" ? <InfoTip text={agreementInfo(data.agreement)} /> : null}
                        <CopySectionTable />
                      </h3>
                      <p className="chart-details-note">
                        Pages with ground truth, grouped by this metric's own confidence.
                      </p>
                      <table className="chart-details-table">
                        <thead>
                          <tr>
                            <th>Confidence</th>
                            <th className="num">Pages</th><th className="num">Match</th>
                            {partial ? <th className="num">Partial</th> : null}
                            <th className="num">No Match</th>
                            {orient ? <><th className="num">Non-0 Match</th><th className="num">Non-0 No Match</th></> : null}
                            <th className="num">{orient ? "Overall Accuracy" : "Accuracy"}</th>
                            {orient ? <th className="num">Non-Zero Recall</th> : null}
                          </tr>
                        </thead>
                        <tbody>
                          {data.bandSets.get(metric.id)!.map(([label, lo], i) => {
                            const b = buckets[i];
                            const level = bandFor(feature, lo);
                            return (
                              <tr key={label}>
                                <td className={`level-text-${level}`}>{label}</td>
                                <td className="num">{b.pages.toLocaleString()}</td>
                                <td className="num">{b.yes.toLocaleString()}</td>
                                {partial ? <td className="num">{b.maybe.toLocaleString()}</td> : null}
                                <td className="num">{b.no.toLocaleString()}</td>
                                {orient ? <><td className="num">{nonZero[i].yes.toLocaleString()}</td><td className="num">{nonZero[i].no.toLocaleString()}</td></> : null}
                                <td className="num">{scorePct(b)}</td>
                                {orient ? <td className="num">{nzPct(nonZero[i])}</td> : null}
                              </tr>
                            );
                          })}
                          <tr className="chart-details-total">
                            <td>Total</td><td className="num">{all.pages.toLocaleString()}</td>
                            <td className="num">{all.yes.toLocaleString()}</td>
                            {partial ? <td className="num">{all.maybe.toLocaleString()}</td> : null}
                            <td className="num">{all.no.toLocaleString()}</td>
                            {orient ? <><td className="num">{nzAll.yes.toLocaleString()}</td><td className="num">{nzAll.no.toLocaleString()}</td></> : null}
                            <td className="num">{scorePct(all)}</td>
                            {orient ? <td className="num">{nzPct(nzAll)}</td> : null}
                          </tr>
                        </tbody>
                      </table>
                      {orient ? (() => {
                        const all = turned.reduce((t, b) => ({ yes: t.yes + b.yes, no: t.no + b.no }), { yes: 0, no: 0 });
                        return (
                          <>
                            <h3>Orientation: pages the pipeline turned (not 0°), accuracy by confidence<CopySectionTable /></h3>
                            <p className="chart-details-note">
                              Only the pages the pipeline gave a non-zero orientation, by its confidence. Match: the ground
                              truth has the same angle.
                            </p>
                            <table className="chart-details-table">
                              <thead>
                                <tr>
                                  <th>Confidence</th><th className="num">Pages</th><th className="num">Match</th>
                                  <th className="num">No Match</th><th className="num">Accuracy</th>
                                </tr>
                              </thead>
                              <tbody>
                                {data.bandSets.get(metric.id)!.map(([label, lo], i) => (
                                  <tr key={label}>
                                    <td className={`level-text-${bandFor(feature, lo)}`}>{label}</td>
                                    <td className="num">{(turned[i].yes + turned[i].no).toLocaleString()}</td>
                                    <td className="num">{turned[i].yes.toLocaleString()}</td>
                                    <td className="num">{turned[i].no.toLocaleString()}</td>
                                    <td className="num">{nzPct(turned[i])}</td>
                                  </tr>
                                ))}
                                <tr className="chart-details-total">
                                  <td>Total</td><td className="num">{(all.yes + all.no).toLocaleString()}</td>
                                  <td className="num">{all.yes.toLocaleString()}</td><td className="num">{all.no.toLocaleString()}</td>
                                  <td className="num">{nzPct(all)}</td>
                                </tr>
                              </tbody>
                            </table>
                          </>
                        );
                      })() : null}
                      {metric.id === "blankJunk" ? (() => {
                        const calledAll = data.bjCalled.reduce((t, b) => ({ pages: t.pages + b.pages, yes: t.yes + b.yes,
                          maybe: t.maybe + b.maybe, no: t.no + b.no }), emptyScore());
                        return (
                          <>
                            <h3>Blank / Junk: pages called Blank / Junk, accuracy by confidence</h3>
                            <p className="chart-details-note">
                              Only the pages the algorithm called Blank / Junk, by that call's confidence. Accuracy: the
                              ground truth agrees the page is Blank / Junk.
                            </p>
                            <table className="chart-details-table">
                              <thead>
                                <tr>
                                  <th>Confidence</th><th className="num">Pages</th><th className="num">Match</th>
                                  <th className="num">No Match</th><th className="num">Accuracy</th>
                                </tr>
                              </thead>
                              <tbody>
                                {data.bandSets.get(metric.id)!.map(([label, lo], i) => {
                                  const b = data.bjCalled[i];
                                  return (
                                    <tr key={label}>
                                      <td className={`level-text-${bandFor(feature, lo)}`}>{label}</td>
                                      <td className="num">{b.pages.toLocaleString()}</td>
                                      <td className="num">{(b.yes + b.maybe).toLocaleString()}</td>
                                      <td className="num">{b.no.toLocaleString()}</td>
                                      <td className="num">{scorePct(b)}</td>
                                    </tr>
                                  );
                                })}
                                <tr className="chart-details-total">
                                  <td>Total</td><td className="num">{calledAll.pages.toLocaleString()}</td>
                                  <td className="num">{(calledAll.yes + calledAll.maybe).toLocaleString()}</td>
                                  <td className="num">{calledAll.no.toLocaleString()}</td>
                                  <td className="num">{scorePct(calledAll)}</td>
                                </tr>
                              </tbody>
                            </table>
                          </>
                        );
                      })() : null}
                      <h3>{metric.label}: accuracy by score</h3>
                      <p className="chart-details-note">
                        The same pages by the score their confidence earns. Accuracy should fall from 5 to 1.
                      </p>
                      <table className="chart-details-table">
                        <thead>
                          <tr>
                            <th>Score</th><th className="num">Pages</th><th className="num">Match</th>
                            {partial ? <th className="num">Partial</th> : null}
                            <th className="num">No Match</th><th className="num">Accuracy</th>
                          </tr>
                        </thead>
                        <tbody>
                          {SCORES.map((sc, i) => {
                            const b = byScore[i];
                            return (
                              <tr key={sc}>
                                <td className={`level-text-${scoreLevel(sc)}`}>{sc} ({levelLabel(scoreLevel(sc))})</td>
                                <td className="num">{b.pages.toLocaleString()}</td>
                                <td className="num">{b.yes.toLocaleString()}</td>
                                {partial ? <td className="num">{b.maybe.toLocaleString()}</td> : null}
                                <td className="num">{b.no.toLocaleString()}</td>
                                <td className="num">{scorePct(b)}</td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </section>
                    </>
                  );
                })() : (
                <>
                {/* 2026-12-13 (user): the chart-wise confidence tables removed. */}
                <BandTables title="Page Confidence" unit="Page" rows={PAGE_BAND_ROWS}
                  note="The page's score: each metric's confidence scored 1-5, added up and over the most it could reach (5 per metric), weighted (Page Type and Codability 0.5, the rest 1), Very High: 29+ of 30 points; High: 25+ with no metric scored 3 or below; Medium: 18+ with no metric scored 1; Low: the rest. Everything under 50% is one row. Each metric is coloured by its own score."
                  bands={data.pageBands} metricBands={data.pageMetricBands} streams={data.pageStreams} />
                <BandTables title="Page Buckets" unit="Page" rows={BUCKET_ROWS}
                  note="Pages by bucket. Very High: every counted metric scored 5 and not a short page. Very High: 29+ of 30 points. High: 25+ with no metric scored 3 or below. Medium: 18+ with no metric scored 1. Low: the rest. Very High pages not included in High."
                  bands={data.bucketBands} metricBands={data.bucketMetricBands} streams={data.bucketStreams} />
                </>
                )}
              </div>
            </div>,
            document.body,
          )
        : null}
    </>
  );
}

/** 2026-12-14 (user: "a Confidence Report ... one tab per tag ... all metrics together with chart level
 * confidence. Individually and 2 sets of overall accuracy, one on 7 metrics and other on 3"): per chart tag, every
 * metric's accuracy (plus DOS From / To / Year) by the chart's confidence band, Overall on the seven streams and on
 * Member + Blank / Junk + Orientation. The Excel has one tab per tag, each band's charts grouped under it. */
/** The report's page bands (2026-12-14, user: "<60% combine as single"). */
const REPORT_BANDS: [string, number][] = [...PAGE_BANDS.filter(([, lo]) => lo >= 0.6), ["<60%", 0]];
/** 2026-12-14 (user: "Member, Blank Junk, Orientation first, then [their] accuracy ... then the other metrics ... From,
 * To, Year in separate color and then overall on all"): the report's column groups, each with its colour. */
const REPORT_GROUPS: { title: string; color: string; columns: { key: string; label: string }[] }[] = [
  { title: "Member · Blank / Junk · Orientation", color: "#dbeafe", columns: [
    { key: "member", label: "Member" }, { key: "blankJunk", label: "Blank / Junk" },
    { key: "orientation", label: "Orientation" }] },
  { title: "Other metrics", color: "#ede9fe", columns: [
    { key: "dos", label: "DOS" }, { key: "pageType", label: "Page Type" }, { key: "codeable", label: "Codability" },
    // 2026-12-24 (user: "Invoice pages will have Invoice in page type only"): no Invoice column -- Page Type has it.
    { key: "signature", label: "Provider Signature" }] },
  // 2026-12-14 (user: "name and dob as separate member detail").
  { title: "Member detail", color: "#fce7f3", columns: [
    { key: "memberName", label: "Member Name" }, { key: "memberDob", label: "Member DOB" }] },
  { title: "DOS detail", color: "#fef3c7", columns: [
    { key: "dosFrom", label: "DOS From" }, { key: "dosTo", label: "DOS To" }, { key: "dosYear", label: "DOS Year" }] },
  // 2026-12-15 (user: "Top row - Remove the overall 3"): the use-case views below replace it.
  { title: "Overall", color: "#dcfce7", columns: [{ key: "overall7", label: "Overall (7)" }] },
];
/** 2026-12-17 (user): the pages the algorithm tagged Blank / Junk are measured on Blank / Junk and Orientation
 * only; Overall (2) = both match. */
const BJ_GROUPS: typeof REPORT_GROUPS = [
  { title: "Blank / Junk · Orientation", color: "#dbeafe", columns: [
    { key: "blankJunk", label: "Blank / Junk" }, { key: "orientation", label: "Orientation" }] },
  { title: "Overall", color: "#dcfce7", columns: [{ key: "overall2", label: "Overall (2)" }] },
];
/** 2026-12-21 (user: "In Invoice Page - Page Classification, DOS (if part of the metric) and Orientation will be
 * considered"): the pages the algorithm tagged Invoice. */
const INVOICE_GROUPS: typeof REPORT_GROUPS = [
  // 2026-12-24 (user: "Name pagetype in invoice table as Invoice").
  { title: "Invoice · DOS · Orientation", color: "#dbeafe", columns: [
    { key: "pageType", label: "Invoice" }, { key: "dos", label: "DOS" }, { key: "orientation", label: "Orientation" }] },
  { title: "Overall", color: "#dcfce7", columns: [{ key: "overallInvoice", label: "Overall (3)" }] },
];
/** The same colours, lighter, for the rows (2026-12-14, user: "rows ... light of the color their column headers are"). */
const REPORT_TINT: Record<string, string> = { "#dbeafe": "#eff6ff", "#ede9fe": "#f5f3ff", "#fef3c7": "#fffbeb", "#dcfce7": "#f0fdf4",
  "#fce7f3": "#fdf2f8" };
/** A set of column groups as keys, labels and each column's colour / tint (the Excel's fills). */
function columnsOf(groups: typeof REPORT_GROUPS) {
  const colors = groups.flatMap((g) => g.columns.map(() => g.color));
  return { groups, keys: groups.flatMap((g) => g.columns.map((c) => c.key)),
           labels: groups.flatMap((g) => g.columns.map((c) => c.label)), colors, tints: colors.map((c) => REPORT_TINT[c] ?? "") };
}
const REPORT_KEYS = REPORT_GROUPS.flatMap((g) => g.columns.map((c) => c.key));
/** An accuracy cell's colour: 90%+ green, 75%+ amber, else red. */
/** A report cell: "99% (F1 97%)" shows the F1 small under the accuracy, so the column stays narrow. */
function ReportValue({ value }: { value: string | number }) {
  const text = typeof value === "string" ? value.trim() : value;
  if (typeof text !== "string") return <>{text}</>;
  const at = text.indexOf(" (F1 ");
  if (at < 0) return <>{text}</>;
  return <>{text.slice(0, at)}<span className="report-f1">{text.slice(at + 1)}</span></>;
}

function reportCellClass(value: string | number): string | undefined {
  // The accuracy leads the cell ("97% (F1 88%)" on Blank / Junk).
  const lead = typeof value === "string" ? /^(\d+(?:\.\d+)?)%/.exec(value) : null;
  const n = lead ? Number(lead[1]) : NaN;
  if (Number.isNaN(n)) return undefined;
  return n >= 90 ? "level-text-high" : n >= 75 ? "level-text-medium" : "level-text-low";
}
const ALL_TAGS = "All charts";
const NO_TAG = "(No tag)";
const NO_CLUSTER = "(No cluster)";

function tagChoices(rows: ChartAccuracy[]): string[] {
  const named = [...new Set(rows.flatMap((r) => r.tags ?? []))].sort((a, b) => a.localeCompare(b));
  return [ALL_TAGS, ...named, ...(rows.some((r) => !(r.tags ?? []).length) ? [NO_TAG] : [])];
}

/** A date as YYYY-MM-DD from YYYY-MM-DD or M/D/YYYY (else ""). */
function reportIso(value: string | undefined): string {
  const t = (value ?? "").trim();
  let m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(t);
  if (m) return `${m[1]}-${m[2].padStart(2, "0")}-${m[3].padStart(2, "0")}`;
  m = /^(\d{1,2})\/(\d{1,2})\/(\d{2,4})/.exec(t);
  if (m) return `${m[3].length === 2 ? `20${m[3]}` : m[3]}-${m[1].padStart(2, "0")}-${m[2].padStart(2, "0")}`;
  return "";
}

/** One page's verdict per report key: the metrics, Member Name / DOB, DOS From / To / Year, Overall (7). */
function pageVerdicts(page: PageAccuracy): Record<string, Verdict | null> {
  const out: Record<string, Verdict | null> = {};
  for (const metric of LIVE_METRICS) out[metric.id] = page.scores[metric.id] ?? null;
  if (page.scores.dos != null) {
    // A side with no labelled date is Not Found: no pipeline date matches it (2026-12-14, user).
    const v = page.values ?? {};
    const side = (field: "From" | "To") => {
      const gt = reportIso(v[`GT_DOS ${field}`]);
      const algo = [reportIso(v[`Algo_DOS ${field}`]), reportIso(v[`Algo_Extracted DOS ${field}`])].filter(Boolean);
      return { gt, algo, verdict: (gt ? algo.includes(gt) : !algo.length) ? "yes" as const : "no" as const };
    };
    const from = side("From");
    const to = side("To");
    // 2026-12-30 (user: DOS off in the report): the DOS metric's own per-side verdicts when the page has them.
    const sides = page.dosSides;
    out.dosFrom = sides ? sides.from : from.verdict;
    out.dosTo = sides ? sides.to : to.verdict;
    const gtYear = (from.gt || to.gt).slice(0, 4);
    const algoYears = [...from.algo, ...to.algo].map((d) => d.slice(0, 4));
    out.dosYear = sides ? sides.year : (gtYear ? algoYears.includes(gtYear) : !algoYears.length) ? "yes" : "no";
    // DOS detail (2026-12-15, user: abstraction): From and To both right.
    out.dosDetail = out.dosFrom === "yes" && out.dosTo === "yes" ? "yes" : "no";
  }
  if (page.scores.member != null) {
    // 2026-12-14 (user: "member name and dob separate accuracy"): each field as the Member metric scores it --
    // Yes / No / Not Found on both sides agree (a Skipped field is Not Found; 2026-12-25, user: an unlabelled
    // field is not scored).
    const v = page.values ?? {};
    const side = (text: string | undefined) => {
      const t = (text ?? "").trim().toLowerCase();
      return t === "yes" ? "yes" : t.startsWith("no") && t !== "not found" ? "no" : "not_found";
    };
    const field = (gt: string | undefined, algo: string | undefined) =>
      !(gt ?? "").trim() ? null : side(gt) === side(algo) ? "yes" : "no";
    const name = field(v["GT_Member Name"], v["Algo_Member Name"]);
    const dob = field(v["GT_Member DOB"], v["Algo_Member DOB"]);
    if (name) out.memberName = name;
    if (dob) out.memberDob = dob;
  }
  // 2026-12-21 (user): Invoice in the RR sets -- both sides agree on Invoice (Yes or No).
  if (page.invoiceCall) out.invoice = page.invoiceCall.expected === page.invoiceCall.predicted ? "yes" : "no";
  // 2026-12-24 (user: "In Algo tagged invoice. convert Page Type to Invoice. and compare that"): a page the algorithm
  // tagged Invoice has Page Type Invoice -- a match when the ground truth calls it an Invoice, whatever else.
  if (algoCalledInvoice(page) && page.invoiceCall) out.pageType = page.invoiceCall.expected ? "yes" : "no";
  out.overall7 = fullOverall(page.overall);
  out.overall2 = out.blankJunk == null ? null : out.blankJunk !== "no" && out.orientation !== "no" ? "yes" : "no";
  // 2026-12-21 (user): an Invoice page's Overall -- Page Type, DOS (when scored) and Orientation all match.
  {
    const parts = [out.pageType, out.dos, out.orientation].filter((x): x is Verdict => x != null);
    out.overallInvoice = parts.length ? (parts.every((x) => x !== "no") ? "yes" : "no") : null;
  }
  // 2026-12-17 (user: "Not scored should count as match"): on a page both sides call Blank / Junk, a field the
  // accuracy leaves unscored (Member, DOS, Provider Signature ...) is a Match -- every column on the same pages.
  if (page.blankJunkCall?.expected && page.blankJunkCall.predicted && page.overall) {
    for (const key of [...REPORT_KEYS, "dosDetail"]) if (key !== "overall7" && out[key] == null) out[key] = "yes";
  }
  return out;
}

/** A report line's accuracy cells: each key's % (2026-12-17, user: no F1 in the report). */
function reportCells(scores: LevelScore[]): string[] {
  return scores.map((score) => scorePct(score));
}

/** 2026-12-17 (user: "Algo Tagged Non Blank Junk ... 7 metrics, ... Algo Tagged Blank Junk ... 2 metrics"): every
 * table of the report twice -- the pages the algorithm did not tag Blank / Junk on their metrics, the pages it tagged
 * Blank / Junk on Blank / Junk and Orientation. */
type ReportSubset = "main" | "bj" | "invoice" | "total";

function algoCalledBlankJunk(page: PageAccuracy): boolean {
  return page.blankJunkCall?.predicted === true;
}

/** 2026-12-21 (user): a page the algorithm tagged Invoice (its Final page type), not Blank / Junk. */
function algoCalledInvoice(page: PageAccuracy): boolean {
  return !algoCalledBlankJunk(page) && page.invoiceCall?.predicted === true;
}

/** 2026-12-22 (user: "keep it like algo says blank junk, invoice and non.. remove that or GT"): the algorithm's call
 * alone puts a page in a table. */
function subsetOf(page: PageAccuracy): Exclude<ReportSubset, "total"> {
  return algoCalledBlankJunk(page) ? "bj" : algoCalledInvoice(page) ? "invoice" : "main";
}


/** The page's part in the Total table (2027-01-02, user: the Total's member 1 point off the metric outside): as the
 * metrics outside score it -- Blank / Junk and Orientation only when BOTH sides call it Blank / Junk; a page only the
 * algorithm tagged Blank / Junk is scored on everything (a missed read is a miss). */
function totalPart(page: PageAccuracy): Exclude<ReportSubset, "total"> {
  if (algoCalledBlankJunk(page)) return page.blankJunkCall?.expected && page.blankJunkCall?.predicted ? "bj" : "main";
  return subsetOf(page);
}

function inSubset(page: PageAccuracy, subset: ReportSubset): boolean {
  // 2026-12-31 (user: "why count no match?"): a page both sides call a duplicate is not scored (overall null), so it is
  // left out here too -- the tables' Pages then add up to the header's Comparison pages.
  if (page.overall == null) return false;
  return subset === "total" || subsetOf(page) === subset;
}

/** A page's verdicts in a subset. Total (2026-12-17, user: "Total (Weighted Average)"): a page the algorithm tagged
 * Blank / Junk counts only on Blank / Junk and Orientation, its Overall = both match; any other page on everything --
 * so each Total cell is the two tables' accuracies weighted by their pages. */
function subsetVerdicts(page: PageAccuracy, subset: ReportSubset): Record<string, Verdict | null> {
  const v = pageVerdicts(page);
  const own = subset === "total" ? totalPart(page) : subsetOf(page);
  // 2026-12-24 (user: "Invoice pages will have Invoice in page type only"): an invoice page is scored on Page Type
  // (Invoice against the ground truth's type), with no Invoice column of its own.
  if (own === "main" || subset !== "total") return v;
  if (own === "bj") return { blankJunk: v.blankJunk, orientation: v.orientation, overall7: v.overall2, overall2: v.overall2 };
  // An Invoice page on Page Type (converted to Invoice), DOS and Orientation only.
  return { pageType: v.pageType, dos: v.dos, orientation: v.orientation, dosFrom: v.dosFrom, dosTo: v.dosTo,
           dosYear: v.dosYear, dosDetail: v.dosDetail, overall7: v.overallInvoice, overallInvoice: v.overallInvoice };
}

const REPORT_SUBSETS: { subset: ReportSubset; title: string; tab: string; columns: ReturnType<typeof columnsOf> }[] = [
  { subset: "main", title: "Algo Tagged NOT Blank / Junk & Invoice", tab: " · Non BJ", columns: columnsOf(REPORT_GROUPS) },
  { subset: "bj", title: "Algo Tagged Blank / Junk", tab: " · BJ", columns: columnsOf(BJ_GROUPS) },
  { subset: "invoice", title: "Algo Tagged Invoice", tab: " · Inv", columns: columnsOf(INVOICE_GROUPS) },
  { subset: "total", title: "Total (Weighted Average)", tab: " · Total", columns: columnsOf(REPORT_GROUPS) },
];

/** The report's scores for a set of pages: one LevelScore per key. */
function reportScores(pages: PageAccuracy[], keys: string[], subset: ReportSubset): LevelScore[] {
  const by = new Map(keys.map((k) => [k, emptyScore()] as [string, LevelScore]));
  for (const page of pages) {
    const verdicts = subsetVerdicts(page, subset);
    for (const key of keys) addVerdict(by.get(key)!, verdicts[key]);
  }
  return keys.map((k) => by.get(k)!);
}

/** 2026-12-15 (user): the three uses of a page, each scored on its own metrics and banded by the average of
 * those metrics' confidences only (sequencing, time frame and Provider Signature left out for now). Member is the
 * combined Member metric (Name + DOB, 2026-12-15, user). Accuracy = every scored metric of the set matches (a Page Type Partial counts). */
// 2026-12-21 (user: "organize like this into 4. No need of sequencing, timeframe and duplicate for now"): RR Only,
// RR + RADV (+ Provider Signature), Coding (RR + Page Type incl. invoice + DOS Year + Provider Signature), Abstraction
// (RR + Page Type incl. invoice + DOS detail + Provider Signature). Each its own tab.
const RR_METRICS = [{ key: "member", label: "Member (Name + DOB)" }, { key: "blankJunk", label: "Blank / Junk" },
  { key: "orientation", label: "Orientation" }];
const RR_CONFIDENCE = ["member", "blank_junk", "orientation"];
const INVOICE = { key: "invoice", label: "Invoice" };
const SIGNATURE = { key: "signature", label: "Provider Signature" };
const PAGE_TYPE = { key: "pageType", label: "Page Type (incl. Invoice)" };
const USE_CASES: { id: string; title: string; short: string; color: string; metrics: { key: string; label: string }[];
  confidence: string[] }[] = [
  { id: "rr", title: "RR Only", short: "RR", color: "#dbeafe",
    // 2027-01-02 (user): Page Type scores 1-3 in the band (pagePoints), the other metrics 1-5.
    metrics: [...RR_METRICS, INVOICE], confidence: [...RR_CONFIDENCE, "page_type"] },
  { id: "radv", title: "RR + RADV", short: "RADV", color: "#dcfce7",
    metrics: [...RR_METRICS, INVOICE, SIGNATURE], confidence: [...RR_CONFIDENCE, "page_type", "provider"] },
  { id: "coding", title: "Coding (RR + Page Type + DOS Year + Provider Signature)", short: "Coding", color: "#ede9fe",
    metrics: [...RR_METRICS, PAGE_TYPE, { key: "dosYear", label: "DOS Year" }, SIGNATURE],
    confidence: [...RR_CONFIDENCE, "page_type", "dos", "provider"] },
  { id: "abstraction", title: "Abstraction (RR + Page Type + DOS + Provider Signature)", short: "Abstraction", color: "#fef3c7",
    metrics: [...RR_METRICS, PAGE_TYPE, { key: "dosDetail", label: "DOS (From + To)" }, SIGNATURE],
    confidence: [...RR_CONFIDENCE, "page_type", "dos", "provider"] },
];

const CONFIDENCE_LABEL: Record<string, string> = Object.fromEntries(CONFIDENCE_FIELDS);

/** A use case's rows: [band, pages, % of pages, each metric's accuracy, the set's accuracy]. */
/** A use case on one subset: its own metrics on the pages the algorithm did not tag Blank / Junk, Blank / Junk and
 * Orientation (and their confidences for the band) on the pages it tagged Blank / Junk. */
function useCaseOn(use: (typeof USE_CASES)[number], subset: ReportSubset): (typeof USE_CASES)[number] {
  if (subset === "invoice") {
    // 2026-12-21 (user): Page Type, DOS (when the set has it) and Orientation.
    // 2026-12-24 (user: "So Invoice pages only Page type, DOS and Orientation to be compared"): in every view.
    // 2027-01-02 (user: "fix the RR invoice table missing Invoice column"): RR / RADV have an Invoice metric, not Page
    // Type -- on an invoice page it reads the page's Page Type verdict (Invoice against the ground truth's type).
    const kept = use.metrics.filter((m) => m.key === "pageType" || m.key === "invoice" || m.key.startsWith("dos") || m.key === "orientation")
      .map((m) => (m.key === "pageType" || m.key === "invoice" ? { key: "pageType", label: "Invoice" } : m));
    return { ...use, metrics: kept.filter((m, i) => kept.findIndex((x) => x.key === m.key) === i),
      // 2027-01-02 (user: "Invoice you still band on page type like earlier"; weight 1, RR and RADV too): an invoice
      // page is banded on Page Type (Invoice is its type) whether or not the use case bands other pages on it.
      confidence: ["page_type", ...use.confidence.filter((k) => k === "dos" || k === "orientation")] };
  }
  return subset !== "bj" ? use : { ...use, metrics: use.metrics.filter((m) => m.key === "blankJunk" || m.key === "orientation"),
    confidence: use.confidence.filter((k) => k === "blank_junk" || k === "orientation") };
}

/** 2027-01-02 (user: "Member score from 1-5; Orientation 1-5; Blank Junk 1-5; Page Type 1-3"): a metric's points in
 * the use-case band -- its 1-5 score, Page Type's on 1-3 (5 -> 3, 4 / 3 -> 2, 2 / 1 -> 1), so it carries less. */
function pagePoints(key: string, value: number): number {
  const score = metricScore(key, value);
  return key === "page_type" ? (score >= 5 ? 3 : score >= 3 ? 2 : 1) : score;
}
const pageMost = (key: string) => (key === "page_type" ? 3 : 5);

function useCaseRows(charts: ChartAccuracy[], whole: (typeof USE_CASES)[number], subset: ReportSubset,
  everyBand = false): (string | number)[][] {
  const use = useCaseOn(whole, subset);
  // 2026-12-17 (user: "No confidence ... club with <60%"): a page with no confidence is in the lowest band.
  const labels = REPORT_BANDS.map(([label]) => label);
  const bands = labels.map(() => ({ pages: 0, metrics: use.metrics.map(() => emptyScore()), all: emptyScore(), bj: emptyRates() }));
  const total = { pages: 0, metrics: use.metrics.map(() => emptyScore()), all: emptyScore(), bj: emptyRates() };
  for (const chart of charts) {
    for (const page of chart.pages) {
      if (!inSubset(page, subset)) continue;
      const verdicts = pageVerdicts(page);
      // Total: a page the algorithm tagged Blank / Junk on Blank / Junk and Orientation (and their confidences) only.
      const own = subset === "total" ? useCaseOn(whole, totalPart(page)) : use;
      const counted = new Set(own.metrics.map((m) => m.key));
      // 2026-12-15 (user: "same approach ... use 5, 4, 3 and then scale up to 100"): as the page confidence --
      // each metric's confidence to its 1-5 score (metricScore), the points over 5 x the metrics. Every metric
      // weighs 1 here, Page Type too (2026-12-15, user; the page confidence keeps its half).
      const present = own.confidence.filter((k) => typeof page.features?.[k] === "number");
      const mean = present.length
        ? present.reduce((sum, k) => sum + pagePoints(k, page.features![k]), 0) / present.reduce((sum, k) => sum + pageMost(k), 0)
        : null;
      const scored = own.metrics.map((m) => verdicts[m.key]).filter((x): x is Verdict => x != null);
      const all: Verdict | null = scored.length ? (scored.every((x) => x === "yes" || x === "maybe") ? "yes" : "no") : null;
      for (const b of [bands[mean == null ? labels.length - 1 : bandIndex(Math.round(mean * 10000) / 10000, REPORT_BANDS)], total]) {
        b.pages += 1;
        use.metrics.forEach((m, i) => { if (counted.has(m.key)) addVerdict(b.metrics[i], verdicts[m.key]); });
        addVerdict(b.all, all);
        if (page.blankJunkCall && verdicts.blankJunk != null) addRates(b.bj, page.blankJunkCall.expected, page.blankJunkCall.predicted);
      }
    }
  }
  const share = (n: number) => (total.pages ? `${Math.round((1000 * n) / total.pages) / 10}%` : "—");
  const row = (label: string, b: typeof total) => [label, b.pages, share(b.pages),
    ...b.metrics.map((score) => scorePct(score)),
    scorePct(b.all)];
  // ``everyBand`` (2026-12-17, user: "align them properly"): the side-by-side tables show every band, so their rows line up.
  return [...bands.map((b, i) => (b.pages || everyBand ? row(labels[i], b) : null)).filter((r): r is (string | number)[] => r != null),
    row("Total", total)];
}

function useCaseHeader(whole: (typeof USE_CASES)[number], subset: ReportSubset): string[] {
  const use = useCaseOn(whole, subset);
  return subsetLabels([`${use.short} confidence`, "Pages", "% of pages", ...use.metrics.map((m) => m.label),
    "Accuracy (all match)"], subset);
}

/** 2026-12-17 (user: "no need of () data ... keep that in overall/total tables only"): the tagged tables' headers drop
 * their bracketed detail ("Member (Name + DOB)" -> "Member", "Overall (7)" -> "Overall"); the Total tables keep it. */
function subsetLabels(labels: string[], subset: ReportSubset): string[] {
  return subset === "total" ? labels : labels.map((l) => l.replace(/\s*\([^)]*\)\s*$/, ""));
}

/** One use-case table (one subset of one use case). */
function UseCaseTable({ whole, subset, title, rows, paired = false }: { whole: (typeof USE_CASES)[number]; subset: ReportSubset;
  title: string; rows: ChartAccuracy[]; paired?: boolean }) {
  const use = useCaseOn(whole, subset);
  const header = useCaseHeader(whole, subset);
  const body = useMemo(() => useCaseRows(rows, whole, subset, paired), [rows, whole, subset, paired]);
  const note = `Banded by the score of ${use.confidence.map((k) => CONFIDENCE_LABEL[k] ?? k).join(", ")}${subset === "total"
    ? " (Blank / Junk and Orientation on a page the algorithm tagged Blank / Junk; Page Type, DOS and Orientation on one it tagged Invoice)" : ""}: each confidence to its score (Page Type 1–3, the rest 1–5), `
    + "the points over the maximum, scaled to 100. Accuracy: every scored metric of the set matches.";
  return (
    <section>
      <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
        {title}
        {/* Side by side, the note sits in the i so both tables start on the same line. */}
        {paired ? <InfoTip text={note} /> : null}
        <span style={{ marginLeft: "auto" }}><CopySectionTable /></span>
      </h3>
      {paired ? null : <p className="chart-details-note">{note}</p>}
      <div className="chart-details-table-wrap">
        <table className="chart-details-table confidence-report-table">
          <thead>
            <tr>{header.map((h, i) => (
              <th key={h} className={i ? "num" : undefined} >{h}</th>
            ))}</tr>
          </thead>
          <tbody>
            {body.map((r) => (
              <tr key={String(r[0])} className={r[0] === "Total" ? "chart-details-total" : undefined}>
                {r.map((c, i) => (
                  <td key={i} className={i ? `num ${i >= 3 ? reportCellClass(c) ?? "" : ""}` : undefined}
                      style={i >= 3 && i === r.length - 1 ? { fontWeight: 600 }
                        : undefined}><ReportValue value={c} /></td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** 2026-12-17 (user): a use case's box with the three tables. */
/** 2027-01-02 (user): the algorithm's call on a page -- Blank / Junk, Invoice, else its encounter in or out of the
 * chart's Service Window, or Not Classified (no date, or not an encounter page). */
type AlgoCall = "bj" | "invoice" | "out" | "in" | "none";
const ALGO_CALLS: { id: AlgoCall; label: string; color: string }[] = [
  { id: "bj", label: "Blank / Junk", color: "#94a3b8" },
  { id: "invoice", label: "Invoice", color: "#f59e0b" },
  { id: "out", label: "Out of Service", color: "#ef4444" },
  { id: "in", label: "In Service", color: "#22c55e" },
  { id: "none", label: "Not Classified", color: "#6366f1" },
];

function algoCall(page: PageAccuracy): AlgoCall {
  if (algoCalledBlankJunk(page)) return "bj";
  if (algoCalledInvoice(page)) return "invoice";
  const s = page.service?.algo;
  return s === "in" ? "in" : s === "out" ? "out" : "none";
}

/** The dropdown (2027-01-02, user: "only in service/out of service"): Out of Service takes the Not Classified too. */
type ServiceFilter = "all" | "in" | "out";
function serviceKept(page: PageAccuracy, filter: ServiceFilter): boolean {
  if (filter === "all") return true;
  const call = algoCall(page);
  return filter === "in" ? call === "in" : call === "out" || call === "none";
}

function scoredPages(rows: ChartAccuracy[]): PageAccuracy[] {
  return rows.flatMap((r) => r.pages.filter((p) => p.overall != null));
}

const callShare = (n: number, all: number) => (all ? `${Math.round((1000 * n) / all) / 10}%` : "—");

/** Section 1: every page by the algorithm's call. [call, pages, % of pages]. */
function callRows(rows: ChartAccuracy[]): (string | number)[][] {
  const pages = scoredPages(rows);
  const out = ALGO_CALLS.map((c) => {
    const n = pages.filter((p) => algoCall(p) === c.id).length;
    return [c.label, n, callShare(n, pages.length)];
  });
  return [...out, ["Total", pages.length, pages.length ? "100%" : "—"]];
}

/** Section 2: how many of each call are right, one group per call (2027-01-02, user): Blank / Junk by its Blank / Junk
 * confidence, Invoice by its page type confidence, Out of Service, Not Classified and In Service (apart) by their DOS
 * confidence -- the Service Window call against the ground truth's. Each group: its Total, then its bands. */
type CallRow = [string, number, number, number, string];
type CallGroup = { id: AlgoCall; call: string; total: CallRow; bands: CallRow[] };

function callAccuracyGroups(rows: ChartAccuracy[], filter: ServiceFilter): CallGroup[] {
  const pages = scoredPages(rows);
  const line = (band: string, list: PageAccuracy[], right: (p: PageAccuracy) => boolean | null): CallRow => {
    const verdicts = list.map(right).filter((v): v is boolean => v != null);
    const correct = verdicts.filter(Boolean).length;
    return [band, list.length, verdicts.length, correct, verdicts.length ? `${Math.round((100 * correct) / verdicts.length)}%` : "—"];
  };
  const group = (id: AlgoCall, key: string, bands: [string, number][], right: (p: PageAccuracy) => boolean | null): CallGroup => {
    const list = pages.filter((p) => algoCall(p) === id);
    const buckets = bands.map(() => [] as PageAccuracy[]);
    for (const p of list) {
      const v = p.features?.[key];
      buckets[typeof v === "number" ? bandIndex(Math.round(v * 10000) / 10000, bands) : bands.length - 1].push(p);
    }
    return { id, call: ALGO_CALLS.find((c) => c.id === id)!.label, total: line("Total", list, right),
      bands: buckets.map((b, i) => (b.length ? line(bands[i][0], b, right) : null)).filter((r): r is CallRow => r != null) };
  };
  const verdict = (v: Verdict | null | undefined) => (v == null ? null : v === "yes" || v === "maybe");
  const service = (p: PageAccuracy) => (p.service?.gt && p.service.algo ? p.service.gt === p.service.algo : null);
  const dosBands = metricBands("dos");
  const out: CallGroup[] = [];
  if (filter === "all") {
    out.push(group("bj", "blank_junk", REPORT_BANDS, (p) => verdict(pageVerdicts(p).blankJunk)));
    out.push(group("invoice", "page_type", REPORT_BANDS, (p) => verdict(p.scores.pageType)));
  }
  // 2027-01-02 (user: "check for all in non classified .. if not found - other not found match"): a Not Classified page
  // that is not a Service Window page type (no call either side) is scored too -- the algorithm's DOS against the
  // ground truth's: both Not Found a Match, both dated a Match when the From dates agree, else No Match.
  const dated = (v: unknown) => isoDate(String(v ?? "")) !== "";
  const notClassified = (p: PageAccuracy) => {
    if (p.service) return service(p);
    const gt = p.values?.["GT_DOS From"];
    const algo = p.values?.["Algo_DOS From"];
    if (!dated(gt) && !dated(algo)) return true;
    return dated(gt) && dated(algo) ? isoDate(gt) === isoDate(algo) : false;
  };
  if (filter !== "in") out.push(group("out", "dos", dosBands, service), group("none", "dos", dosBands, notClassified));
  if (filter !== "out") out.push(group("in", "dos", dosBands, service));
  return out;
}

/** The groups flat, for Excel: [call, confidence, pages, scored, correct, accuracy]. */
function callAccuracyRows(rows: ChartAccuracy[], filter: ServiceFilter): (string | number)[][] {
  return callAccuracyGroups(rows, filter).flatMap((g) => [[g.call, ...g.total], ...g.bands.map((b) => [g.call, ...b])]);
}

/** Every page, by the Service dropdown (2027-01-02, user: the aggregated table for all pages). */
function servicePages(rows: ChartAccuracy[], filter: ServiceFilter): ChartAccuracy[] {
  return rows.map((r) => ({ ...r, pages: r.pages.filter((p) => serviceKept(p, filter)) }));
}

/** Section 3's pages: the algorithm did not tag them Blank / Junk or Invoice (the member is scored), by the dropdown. */
function memberScoredRows(rows: ChartAccuracy[], filter: ServiceFilter): ChartAccuracy[] {
  return rows.map((r) => ({ ...r, pages: r.pages.filter((p) => subsetOf(p) === "main" && serviceKept(p, filter)) }));
}

const CALL_HEADER = ["Algo call", "Pages", "% of pages"];
const CALL_ACCURACY_HEADER = ["Algo call", "Confidence", "Pages", "Scored", "Correct", "Accuracy"];

/** The use case's Excel tabs (2027-01-02, user: "exportable"). */
function useCaseSheets(rows: ChartAccuracy[], whole: (typeof USE_CASES)[number], filter: ServiceFilter) {
  const head = useCaseHeader(whole, "main");
  const plain = (h: string[]) => h.map(() => "");
  return [
    { name: `${whole.short} · Calls`, header: CALL_HEADER, rows: callRows(rows), outline: [], header_colors: plain(CALL_HEADER), body_colors: plain(CALL_HEADER) },
    { name: `${whole.short} · Correct`, header: CALL_ACCURACY_HEADER, rows: callAccuracyRows(rows, "all"), outline: [],
      header_colors: plain(CALL_ACCURACY_HEADER), body_colors: plain(CALL_ACCURACY_HEADER) },
    { name: `${whole.short} · Member scored`, header: head, rows: useCaseRows(memberScoredRows(rows, filter), whole, "main"), outline: [],
      header_colors: head.map((_, i) => (i >= 3 ? whole.color : "")), body_colors: plain(head) },
    { name: `${whole.short} · All pages`, header: useCaseHeader(whole, "total"), rows: useCaseRows(servicePages(rows, filter), whole, "total"), outline: [],
      header_colors: useCaseHeader(whole, "total").map((_, i) => (i >= 3 ? whole.color : "")), body_colors: plain(useCaseHeader(whole, "total")) },
  ];
}

/** Section 1's donut: the pages by the algorithm's call. */
function CallDonut({ rows }: { rows: ChartAccuracy[] }) {
  const pages = scoredPages(rows);
  const counts = ALGO_CALLS.map((c) => ({ ...c, n: pages.filter((p) => algoCall(p) === c.id).length }));
  const radius = 36;
  const circumference = 2 * Math.PI * radius;
  let offset = 0;
  return (
    <section>
      <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
        All pages by the algorithm&apos;s call
        <InfoTip text="Every scored page once: Blank / Junk, else Invoice, else its encounter's date in or out of the chart's Service Window, else Not Classified (no date, or not an encounter page)." />
      </h3>
      {/* 2027-01-02 (user: "the Table with distribution on the right ... package that in a box"). */}
      <div className="use-case-call-box">
        <svg viewBox="0 0 100 100" width={160} height={160} style={{ flex: "none" }} role="img" aria-label="Pages by the algorithm's call">
          <circle cx="50" cy="50" r={radius} fill="none" stroke="#e5e7eb" strokeWidth={14} />
          {counts.map((c) => {
            if (!pages.length || !c.n) return null;
            const length = (c.n / pages.length) * circumference;
            const arc = (
              <circle key={c.id} cx="50" cy="50" r={radius} fill="none" stroke={c.color} strokeWidth={14}
                      strokeDasharray={length >= circumference - 0.01 ? undefined : `${length} ${circumference - length}`}
                      strokeDashoffset={-offset} transform="rotate(-90 50 50)" />
            );
            offset += length;
            return arc;
          })}
          <text x="50" y="49" textAnchor="middle" fontSize="13" fontWeight={600}>{pages.length.toLocaleString()}</text>
          <text x="50" y="62" textAnchor="middle" fontSize="7">pages</text>
        </svg>
        <table className="chart-details-table confidence-report-table">
          <thead><tr>{CALL_HEADER.map((h, i) => <th key={h} className={i ? "num" : undefined}>{h}</th>)}</tr></thead>
          <tbody>
            {callRows(rows).map((r) => (
              <tr key={String(r[0])} className={r[0] === "Total" ? "chart-details-total" : undefined}>
                <td>
                  {r[0] !== "Total" ? <span aria-hidden="true" style={{ display: "inline-block", width: 10, height: 10, borderRadius: 2, marginRight: 6,
                    background: ALGO_CALLS.find((c) => c.label === r[0])?.color }} /> : null}
                  {r[0]}
                </td>
                <td className="num">{Number(r[1]).toLocaleString()}</td>
                <td className="num">{r[2]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** Section 2's table (2027-01-02, user: "look like other tables"; "confidence thingy collapsible"): each call's Total,
 * its confidence bands open with the arrow. */
function CallAccuracyTable({ rows, filter }: { rows: ChartAccuracy[]; filter: ServiceFilter }) {
  const groups = useMemo(() => callAccuracyGroups(rows, filter), [rows, filter]);
  const [open, setOpen] = useState<Set<AlgoCall>>(new Set());
  const toggle = (id: AlgoCall) => setOpen((prev) => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const cells = (r: CallRow) => r.slice(1).map((c, i) => (
    <td key={i} className={`num ${i === 3 ? reportCellClass(c) ?? "" : ""}`}
        style={i === 3 ? { fontWeight: 600 } : undefined}>
      {typeof c === "number" ? c.toLocaleString() : c}
    </td>
  ));
  return (
    <section>
      <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
        How many of each call are correct
        <InfoTip text="Blank / Junk: the ground truth also says Blank / Junk, by the Blank / Junk confidence. Invoice: the ground truth also says Invoice, by the page type confidence. Out of Service, In Service: the page's Service Window call (in, out, no date) is the ground truth's, by the DOS confidence. Not Classified: a note page with no date matches a ground truth with no date; any other page matches when both sides have no DOS (or the same DOS). Open a call with the arrow for its confidence bands." />
        <span style={{ marginLeft: "auto" }}><CopySectionTable /></span>
      </h3>
      <div className="chart-details-table-wrap">
        <table className="chart-details-table confidence-report-table">
          <thead><tr>{CALL_ACCURACY_HEADER.map((h, i) => (
            <th key={h} className={i > 1 ? "num" : undefined} >{h}</th>
          ))}</tr></thead>
          <tbody>
            {groups.map((g) => {
              const isOpen = open.has(g.id);
              const swatch = ALGO_CALLS.find((c) => c.id === g.id)?.color;
              return (
                <Fragment key={g.id}>
                  <tr className="chart-details-total" style={{ cursor: g.bands.length ? "pointer" : undefined }}
                      onClick={() => g.bands.length && toggle(g.id)}>
                    <td>
                      {g.bands.length ? (isOpen ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />) : null}
                      <span aria-hidden="true" style={{ display: "inline-block", width: 10, height: 10, borderRadius: 2, margin: "0 6px 0 4px", background: swatch }} />
                      {g.call}
                    </td>
                    <td>{isOpen ? "Total" : "All"}</td>
                    {cells(g.total)}
                  </tr>
                  {isOpen ? g.bands.map((b) => (
                    <tr key={`${g.id}-${b[0]}`}>
                      <td />
                      <td>{b[0]}</td>
                      {cells(b)}
                    </tr>
                  )) : null}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** 2027-01-02 (user): a use case's view -- (1) every page by the algorithm's call (donut), (2) how many of each call
 * are correct, (3) the pages the algorithm did not tag Blank / Junk or Invoice (the member is scored) by the use
 * case's confidence (Page Type 1-3, the rest 1-5), Accuracy = every metric of the set right. A dropdown (All / In
 * service / Out of service) narrows (2) and (3); the view downloads as Excel. */
function UseCaseReport({ rows, only }: { rows: ChartAccuracy[]; only: string }) {
  const [filter, setFilter] = useState<ServiceFilter>("all");
  const [busy, setBusy] = useState(false);
  const whole = USE_CASES.find((u) => u.id === only);
  if (!whole) return null;
  async function download() {
    if (!whole) return;
    setBusy(true);
    try {
      const blob = await downloadXlsx(useCaseSheets(rows, whole, filter));
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${whole.short.toLowerCase()}_report${filter === "all" ? "" : `_${filter}_service`}_${new Date().toISOString().slice(0, 10)}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } finally {
      setBusy(false);
    }
  }
  const member = memberScoredRows(rows, filter);
  return (
    <ReportBox title={whole.title}>
      <div style={{ display: "flex", justifyContent: "flex-end", alignItems: "center", gap: "0.5rem" }}>
        <button type="button" className="action-icon-btn action-icon-only" onClick={download} disabled={busy}
                title="Download this view as Excel" aria-label="Download this view as Excel">
          {busy ? <Loader2 size={15} className="spin" aria-hidden="true" /> : <FileSpreadsheet size={15} aria-hidden="true" />}
        </button>
      </div>
      <div className="use-case-top">
        <CallDonut rows={rows} />
        <CallAccuracyTable rows={rows} filter="all" />
      </div>
      {/* 2027-01-02 (user: "put that drop down above that. Not overall page"): the Service dropdown narrows the banded
          tables below it only; the all-pages table (user: "that aggregated table also for all pages") follows. */}
      <div style={{ display: "flex", justifyContent: "flex-end", marginTop: "0.8rem" }}>
        <label style={{ display: "inline-flex", alignItems: "center", gap: "0.35rem", fontSize: "0.85rem" }}>
          Service
          <select value={filter} onChange={(e) => setFilter(e.target.value as ServiceFilter)}>
            <option value="all">All</option>
            <option value="in">In service</option>
            <option value="out">Out of service / Not classified</option>
          </select>
        </label>
      </div>
      <UseCaseTable whole={whole} subset="main" title="Algo tagged NOT Blank / Junk or Invoice (member scored)" rows={member} />
      <UseCaseTable whole={whole} subset="total" title="All pages" rows={servicePages(rows, filter)} />
    </ReportBox>
  );
}

/** 2026-12-17 (user: "column width and the overflow ... finesse"): fixed widths for the band, Pages and % columns,
 * the metric columns sharing the rest evenly, so no column overflows and side-by-side tables match. */

/** A box of the Confidence Report (2026-12-17, user: "4 boxes"). */
function ReportBox({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="confidence-report-box">
      <h3 className="confidence-report-box-title">{title}</h3>
      {children}
    </div>
  );
}

/** 2026-12-17 (user): Service Window -- the algorithm's Progress Note pages, in or out of the chart's service window
 * (the manifest's service note) by the algorithm's DOS and by the ground truth's DOS: a cross tab, then by the page's
 * DOS confidence. A page with no date of its own takes its continuity document's first Progress Note date. Kept on
 * its own tab for now. */
function ServiceYearReport({ rows }: { rows: ChartAccuracy[] }) {
  const CALLS: ServiceCall[] = ["in", "out", "none"];
  const CALL_LABEL: Record<ServiceCall, string> = { in: "In service", out: "Out of service", none: "No date" };
  type Tally = { pages: number; cross: Record<string, number>; match: number; algoDated: number; gtDated: number };
  const empty = (): Tally => ({ pages: 0, cross: {}, match: 0, algoDated: 0, gtDated: 0 });
  const bands = metricBands("dos");
  // 2026-12-17 (user): a page with no DOS confidence is in the lowest band.
  const labels = bands.map(([label]) => label);
  const tallies = labels.map(empty);
  const total = empty();
  // 2026-12-18 (user: "Can we get match rate by page types also?").
  const families = new Map(SERVICE_FAMILIES.map((f) => [f, empty()]));
  let charts = 0;
  for (const chart of rows) {
    if (chart.pages.some((p) => p.service)) charts += 1;
    for (const page of chart.pages) {
      const s = page.service;
      if (!s?.algo || !s.gt) continue;
      const value = page.features?.dos;
      for (const t of [tallies[value == null ? labels.length - 1 : bandIndex(value, bands)], total, families.get(s.family)!]) {
        t.pages += 1;
        if (s.algoDated) t.algoDated += 1;
        if (s.gtDated) t.gtDated += 1;
        t.cross[`${s.algo}|${s.gt}`] = (t.cross[`${s.algo}|${s.gt}`] ?? 0) + 1;
        if ((s.gt === "in") === (s.algo === "in")) t.match += 1;
      }
    }
  }
  // 2026-12-18 (user): "0 decimal place rounding".
  const pct = (n: number, d: number) => (d ? `${Math.round((100 * n) / d)}%` : "—");
  const n = (t: Tally, algo: ServiceCall | null, gt: ServiceCall | null) => CALLS.reduce((sum, a) => sum + CALLS.reduce(
    (inner, g) => inner + ((algo == null || algo === a) && (gt == null || gt === g) ? t.cross[`${a}|${g}`] ?? 0 : 0), 0), 0);
  return (
    <>
      <section>
        <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
          Service Window
          <span style={{ marginLeft: "auto" }}><CopySectionTable /></span>
        </h3>
        {/* 2026-12-17 (user): "number of charts, charts with service window and all stats". */}
        <table className="chart-details-table" style={{ marginBottom: "0.8rem" }}>
          <tbody>
            <tr><td>Charts</td><td className="num">{rows.length.toLocaleString()}</td></tr>
            <tr><td>Charts with a Service Window</td><td className="num">{charts.toLocaleString()} ({pct(charts, rows.length)})</td></tr>
            <tr><td>Pages with a Service Window (Progress / Operative / Procedure / Discharge / Clinical Summary / Lab Report)</td><td className="num">{total.pages.toLocaleString()}</td></tr>
            {/* 2026-12-18 (user: "Get how many have dates"): a date of the page's own, before the encounter's is taken. */}
            <tr><td>Algorithm pages with a date</td><td className="num">{total.algoDated.toLocaleString()} ({pct(total.algoDated, total.pages)})</td></tr>
            <tr><td>Ground truth pages with a date</td><td className="num">{total.gtDated.toLocaleString()} ({pct(total.gtDated, total.pages)})</td></tr>
            <tr><td>Algorithm in service</td><td className="num">{n(total, "in", null).toLocaleString()}</td></tr>
            <tr><td>Ground truth in service</td><td className="num">{n(total, null, "in").toLocaleString()}</td></tr>
            <tr><td>Both in service</td><td className="num">{n(total, "in", "in").toLocaleString()}</td></tr>
            <tr className="chart-details-total">
              <td>
                Accuracy
                <InfoTip text={[{ title: "Accuracy", lines: [
                  "The algorithm's Progress Note, Operative Note, Procedure Note, Discharge Summary, Clinical Summary and Lab Report pages (Final Page Type) with ground truth, in a chart with a Service Window (read from the manifest's service note).",
                  "A page in an encounter (a document with a note page, labs included) takes the encounter's date: the first date on its note pages, on each side.",
                  "A stand-alone lab report takes its own date, else the first date of its lab document.",
                  "A date is in service when it falls inside the window.",
                  "Accuracy = pages where both sides agree (both in service, or both not) / those note pages.",
                ] }]} />
              </td>
              <td className="num">{pct(total.match, total.pages)}</td>
            </tr>
          </tbody>
        </table>
        <table className="chart-details-table">
          <thead>
            <tr>
              <th>Algorithm \ Ground truth</th>
              {CALLS.map((g) => <th key={g} className="num">{CALL_LABEL[g]}</th>)}
              <th className="num">Total</th>
            </tr>
          </thead>
          <tbody>
            {CALLS.map((a) => (
              <tr key={a}>
                <td>{CALL_LABEL[a]}</td>
                {CALLS.map((g) => <td key={g} className="num">{n(total, a, g).toLocaleString()}</td>)}
                <td className="num">{n(total, a, null).toLocaleString()}</td>
              </tr>
            ))}
            <tr className="chart-details-total">
              <td>Total</td>
              {CALLS.map((g) => <td key={g} className="num">{n(total, null, g).toLocaleString()}</td>)}
              <td className="num">{total.pages.toLocaleString()}</td>
            </tr>
          </tbody>
        </table>
      </section>
      <section>
        <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
          By page type
          <span style={{ marginLeft: "auto" }}><CopySectionTable /></span>
        </h3>
        <div className="chart-details-table-wrap">
          <table className="chart-details-table">
            <thead>
              <tr>
                <th>Page type (algorithm)</th><th className="num">Pages</th>
                <th className="num">Algorithm with a date</th><th className="num">Ground truth with a date</th>
                <th className="num">Algorithm in service</th><th className="num">Ground truth in service</th>
                <th className="num">Both in service</th><th className="num">Accuracy</th>
              </tr>
            </thead>
            <tbody>
              {[...[...families].filter(([, t]) => t.pages), ["Total", total] as const].map(([label, t]) => (
                <tr key={label} className={label === "Total" ? "chart-details-total" : undefined}>
                  <td>{label}</td>
                  <td className="num">{t.pages.toLocaleString()}</td>
                  <td className="num">{t.algoDated.toLocaleString()} ({pct(t.algoDated, t.pages)})</td>
                  <td className="num">{t.gtDated.toLocaleString()} ({pct(t.gtDated, t.pages)})</td>
                  <td className="num">{n(t, "in", null).toLocaleString()}</td>
                  <td className="num">{n(t, null, "in").toLocaleString()}</td>
                  <td className="num">{n(t, "in", "in").toLocaleString()}</td>
                  <td className={`num ${reportCellClass(pct(t.match, t.pages)) ?? ""}`}>{pct(t.match, t.pages)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <section>
        <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
          By DOS confidence
          <span style={{ marginLeft: "auto" }}><CopySectionTable /></span>
        </h3>
        <div className="chart-details-table-wrap">
          <table className="chart-details-table">
            <thead>
              <tr>
                <th colSpan={2} />
                <th colSpan={3} style={{ textAlign: "center", background: "#dbeafe" }}>Algorithm</th>
                <th colSpan={3} style={{ textAlign: "center", background: "#dcfce7" }}>Ground truth</th>
                <th colSpan={2} />
              </tr>
              <tr>
                <th>DOS confidence</th><th className="num">Pages</th>
                {[...CALLS, ...CALLS].map((c, i) => <th key={i} className="num">{CALL_LABEL[c]}</th>)}
                <th className="num">Both in service</th><th className="num">Accuracy</th>
              </tr>
            </thead>
            <tbody>
              {[...labels.map((label, i) => [label, tallies[i]] as const).filter(([, t]) => t.pages), ["Total", total] as const].map(([label, t]) => (
                <tr key={label} className={label === "Total" ? "chart-details-total" : undefined}>
                  <td>{label}</td>
                  <td className="num">{t.pages.toLocaleString()}</td>
                  {CALLS.map((a) => <td key={`a${a}`} className="num">{n(t, a, null).toLocaleString()}</td>)}
                  {CALLS.map((g) => <td key={`g${g}`} className="num">{n(t, null, g).toLocaleString()}</td>)}
                  <td className="num">{n(t, "in", "in").toLocaleString()}</td>
                  <td className={`num ${reportCellClass(pct(t.match, t.pages)) ?? ""}`}>{pct(t.match, t.pages)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

/** 2026-12-14 (user: "a tab before Report on Page Sequencing"): the chart Page Sequencing table's measures over
 * every chart with a sequencing ground truth. 2026-12-17 (user): Charts, Pages and Breaks sections, the sequencing
 * accuracy last with an i; no cluster table. Accuracy = 1 - breaks / Main-page joins. */
function SequencingReport({ rows }: { rows: ChartAccuracy[] }) {
  const t = emptySequencing();
  let scored = 0;
  let inOrder = 0;
  for (const chart of rows) {
    const s = chart.sequencing;
    if (!s || s.inOrder == null) continue;
    scored += 1;
    if (s.inOrder) inOrder += 1;
    addSequencing(t, s);
  }
  const pct = (n: number, d: number) => (d ? `${Math.round((1000 * n) / d) / 10}%` : "—");
  const of = (n: number, d: number) => `${n.toLocaleString()} of ${d.toLocaleString()} (${pct(n, d)})`;
  const accuracy = t.joins ? pct(t.joins - t.breaks, t.joins) : "—";
  const group = (title: string) => (
    <tr><th colSpan={2} style={{ textAlign: "left", background: "#f3f4f6" }}>{title}</th></tr>
  );
  return (
    <section>
      <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
        Page Sequencing
        <span style={{ marginLeft: "auto" }}><CopySectionTable /></span>
      </h3>
      <table className="chart-details-table">
        <tbody>
          {group("Charts")}
          <tr><td>Charts scored</td><td className="num">{scored.toLocaleString()}</td></tr>
          <tr><td>Charts fully in order</td><td className="num">{of(inOrder, scored)}</td></tr>
          {group("Pages")}
          <tr><td>Pages scored</td><td className="num">{t.pages.toLocaleString()}</td></tr>
          <tr><td>Pages with the same sequence</td><td className="num">{of(t.same, t.pages)}</td></tr>
          {group("Breaks")}
          <tr><td>Main pages with the same number</td><td className="num">{of(t.mainSame, t.main)}</td></tr>
          <tr><td>Blank / Junk pages that agree</td><td className="num">{of(t.junkSame, t.junk)}</td></tr>
          <tr><td>Breaks in the Main-page order</td><td className="num">{t.breaks.toLocaleString()} in {t.joins.toLocaleString()} joins</td></tr>
          <tr className="chart-details-total">
            <td>
              Sequencing Accuracy (basis number of breaks)
              <InfoTip text={[{ title: "Sequencing Accuracy", lines: [
                "Walk the Main pages in the algorithm's order: each step from one page to the next is a join.",
                "A break is a join where the ground truth's order does not follow -- the next page is not the one the ground truth puts next.",
                "Accuracy = 1 − breaks / joins: the share of steps that follow the ground truth's order.",
                "Unlike \"Pages with the same sequence\", one page out of place costs one or two breaks, not every page after it.",
              ] }]} />
            </td>
            <td className="num">{accuracy}</td>
          </tr>
        </tbody>
      </table>
      <SequencingByConfidence rows={rows} />
    </section>
  );
}

/** One band of the report: its pages, and per chart the chart's pages in the band (the Excel's grouped rows). */
type ReportBand = { label: string; charts: number; byCluster: { cluster: string; charts: number; pages: PageAccuracy[] }[];
  pages: PageAccuracy[]; scores: LevelScore[] };

/** The report's bands (2026-12-14, user: "Confidence Report is at page level"): each page by its own confidence
 * (the Page Confidence bands, top first, then pages with none). */
function reportBands(charts: ChartAccuracy[], subset: ReportSubset): { bands: ReportBand[]; total: ReportBand } {
  const keys = REPORT_SUBSETS.find((x) => x.subset === subset)!.columns.keys;
  // 2026-12-17 (user: "No confidence ... club with <60%"): a page with no confidence is in the lowest band.
  // 2026-12-22 (user: "lets do basis the aggregate only"): every table by the page's own (aggregate) confidence.
  const bandSet = REPORT_BANDS;
  const labels = bandSet.map(([label]) => label);
  // 2026-12-14 (user: "expandable collapsible to see the metric by cluster"): each band's pages by chart cluster.
  type Cell = { pages: PageAccuracy[]; charts: Set<string> };
  const grouped = labels.map(() => new Map<string, Cell>());
  const all = new Map<string, Cell>();
  const add = (map: Map<string, Cell>, cluster: string, chart: string, page: PageAccuracy) => {
    const cell = map.get(cluster) ?? { pages: [], charts: new Set<string>() };
    cell.pages.push(page);
    cell.charts.add(chart);
    map.set(cluster, cell);
  };
  for (const chart of charts) {
    const cluster = chart.chartCluster || NO_CLUSTER;
    for (const page of chart.pages) {
      if (!inSubset(page, subset)) continue;
      const value = page.confidence?.value;
      add(grouped[value == null ? labels.length - 1 : bandIndex(value, bandSet)], cluster, chart.chartName, page);
      add(all, cluster, chart.chartName, page);
    }
  }
  const band = (label: string, map: Map<string, Cell>): ReportBand => {
    const byCluster = [...map].sort(([a], [b]) => a.localeCompare(b))
      .map(([cluster, cell]) => ({ cluster, charts: cell.charts.size, pages: cell.pages }));
    const pages = byCluster.flatMap((c) => c.pages);
    const charts = new Set([...map.values()].flatMap((c) => [...c.charts])).size;
    return { label, charts, byCluster, pages, scores: reportScores(pages, keys, subset) };
  };
  return { bands: labels.map((label, i) => band(label, grouped[i])).filter((b) => b.pages.length), total: band("Total", all) };
}

function reportTagOf(rows: ChartAccuracy[], tag: string): ChartAccuracy[] {
  if (tag === ALL_TAGS) return rows;
  if (tag === NO_TAG) return rows.filter((r) => !(r.tags ?? []).length);
  return rows.filter((r) => (r.tags ?? []).includes(tag));
}

/** ``rows``: the charts of the chosen tag and cluster (the screen); ``tagRows``: the cluster's charts, one Excel
 * tab per tag. */
/** ``rows``: the charts of the chosen tag and cluster (the screen); ``tagRows``: the cluster's charts, one Excel
 * tab per tag and subset. 2026-12-17 (user): one view -- the Algo Tagged Non Blank / Junk table, then the Algo Tagged
 * Blank / Junk one, and the same for RR, Coding and Abstraction. */
function ConfidenceReport({ rows: allRows, tagRows: allTagRows }: { rows: ChartAccuracy[]; tagRows: ChartAccuracy[] }) {
  // 2026-12-18 (user: "Toggle by pages (Remove pages out of service) Yes/No ... the junk and all will still be
  // considered"): Yes leaves out the pages the algorithm puts out of the Service Window; every other page stays.
  const [dropOut, setDropOut] = useState(false);
  const [view, setView] = useState<string>(USE_CASES[0].id);
  const rows = useMemo(() => (dropOut ? withoutOutOfService(allRows) : allRows), [allRows, dropOut]);
  const tagRows = useMemo(() => (dropOut ? withoutOutOfService(allTagRows) : allTagRows), [allTagRows, dropOut]);
  const removed = useMemo(() => allRows.reduce((sum, r) => sum + r.pages.filter((p) => p.service?.algo === "out").length, 0), [allRows]);
  const tags = useMemo(() => tagChoices(tagRows), [tagRows]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const reports = useMemo(() => REPORT_SUBSETS.map((set) => ({ set, report: reportBands(rows, set.subset) })), [rows]);

  async function download() {
    setBusy(true);
    setError(null);
    try {
      // One tab per tag and subset; each band's clusters follow it, grouped (outline level 1, collapsed).
      const sheets = REPORT_SUBSETS.flatMap((set) => tags.map((name) => {
        const { bands, total } = reportBands(reportTagOf(tagRows, name), set.subset);
        const out: (string | number)[][] = [];
        const outline: number[] = [];
        for (const b of [...bands, total]) {
          out.push(reportLine(b, total.pages.length));
          outline.push(0);
          for (const c of b.byCluster) {
            out.push(reportClusterLine(c, total.pages.length, set.columns.keys, set.subset));
            outline.push(1);
          }
        }
        return { name: `${name.slice(0, 31 - set.tab.length)}${set.tab}`, header: reportHeader(subsetLabels(set.columns.labels, set.subset)), rows: out,
                 outline, header_colors: ["", "", "", ...set.columns.colors], body_colors: ["", "", "", ...set.columns.tints] };
      }));
      // 2026-12-15 (user): the RR / Coding / Abstraction views, one tab each per subset, over the charts on screen.
      for (const whole of USE_CASES) sheets.push(...useCaseSheets(rows, whole, "all"));
      const blob = await downloadXlsx(sheets);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `confidence_report${dropOut ? "_in_service" : ""}_${new Date().toISOString().slice(0, 10)}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section>
      <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
        Confidence Report
        <span style={{ marginLeft: "auto", display: "inline-flex", alignItems: "center", gap: "0.3rem" }}>
          {/* 2026-12-18 (user): a switch, not a dropdown; off (No) by default. */}
          <button type="button" role="switch" aria-checked={dropOut} className="report-switch" onClick={() => setDropOut((v) => !v)}
                  title={`Leave out the pages the algorithm dates outside the chart's Service Window (${removed.toLocaleString()} pages); Blank / Junk and every other page stay`}>
            Remove pages out of service
            <span className="report-switch-track" aria-hidden="true"><span className="report-switch-knob" /></span>
          </button>
          <button type="button" className="action-icon-btn action-icon-only" onClick={download} disabled={busy}
                  title="Download Excel (one tab per tag and table)" aria-label="Download Excel (one tab per tag and table)">
            {busy ? <Loader2 size={15} className="spin" aria-hidden="true" /> : <FileSpreadsheet size={15} aria-hidden="true" />}
          </button>
        </span>
      </h3>
      {error ? <p className="chart-details-note">{error}</p> : null}
      {/* 2026-12-21 (user: "Keep them as separate tabs"): All Metrics and each use case on its own tab. */}
      <div className="output-tabs confidence-tabs" role="tablist" aria-label="Confidence Report views">
        {/* 2027-01-02 (user: "Move the all metrics tab to last"). */}
        {[...USE_CASES.map((u) => [u.id, u.title.split(" (")[0]]), ["all", "All Metrics"]].map(([id, label]) => (
          <button key={id} type="button" role="tab" aria-selected={view === id}
                  className={view === id ? "active" : undefined} onClick={() => setView(id)}>{label}</button>
        ))}
      </div>
      {view === "all" ? (
        <ReportBox title="All Metrics">
          {/* 2026-12-21 (user): Non Blank / Junk & Invoice on top, Blank / Junk and Invoice side by side, the weighted
              Total at the bottom. */}
          {reports.filter(({ set }) => set.subset === "main").map(({ set, report }) => <ReportTable key={set.subset} set={set} report={report} />)}
          <div className="confidence-report-pair">
            {reports.filter(({ set }) => set.subset === "bj" || set.subset === "invoice").map(({ set, report }) => (
              <ReportTable key={set.subset} set={set} report={report} />
            ))}
          </div>
          {reports.filter(({ set }) => set.subset === "total").map(({ set, report }) => <ReportTable key={set.subset} set={set} report={report} />)}
        </ReportBox>
      ) : <UseCaseReport rows={rows} only={view} />}
    </section>
  );
}

/** The charts with the pages the algorithm puts out of the Service Window left out (2026-12-18, user). */
function withoutOutOfService(rows: ChartAccuracy[]): ChartAccuracy[] {
  return rows.map((r) => (r.pages.some((p) => p.service?.algo === "out")
    ? { ...r, pages: r.pages.filter((p) => p.service?.algo !== "out") } : r));
}

// 2026-12-14 (user): "Charts remove"; "the Distribution of pages along with the count": % of pages beside the count.
const reportHeader = (labels: string[]) => ["Page confidence", "Pages", "% of pages", ...labels];
const reportShare = (n: number, all: number) => (all ? `${Math.round((1000 * n) / all) / 10}%` : "—");
const reportLine = (b: ReportBand, all: number): (string | number)[] =>
  [b.label, b.pages.length, reportShare(b.pages.length, all), ...reportCells(b.scores)];
const reportClusterLine = (c: ReportBand["byCluster"][number], all: number, keys: string[], subset: ReportSubset): (string | number)[] =>
  [`   ${c.cluster}`, c.pages.length, reportShare(c.pages.length, all), ...reportCells(reportScores(c.pages, keys, subset))];

/** One table of the report: bands top first, then Total, each opening onto its clusters. */
function ReportTable({ set, report }: { set: (typeof REPORT_SUBSETS)[number]; report: { bands: ReportBand[]; total: ReportBand } }) {
  const [openBands, setOpenBands] = useState<Set<string>>(new Set());
  const toggle = (label: string) => setOpenBands((now) => {
    const next = new Set(now);
    if (next.has(label)) next.delete(label); else next.add(label);
    return next;
  });
  const all = report.total.pages.length;
  const { keys, labels } = set.columns;
  const header = reportHeader(subsetLabels(labels, set.subset));
  const note = set.subset === "main"
    ? "Pages the algorithm did not tag Blank / Junk or Invoice, by page confidence. Overall (7): a page matches when none of the 7 metrics is a No Match."
    : set.subset === "bj"
      ? "Pages the algorithm tagged Blank / Junk, by page confidence: measured on Blank / Junk and Orientation only. Overall (2): both match."
      : set.subset === "invoice"
        ? "Pages the algorithm tagged Invoice (not Blank / Junk), by page confidence: measured on Page Type, DOS and Orientation."
        : "Every page, by page confidence: the two tables above together, each column weighted by its pages (a page tagged Blank / Junk counts on Blank / Junk, Orientation and Overall only).";
  return (
    <section>
      <h3 style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
        {set.title}
        {/* 2026-12-17 (user): how many pages each column is calculated on. */}
        <InfoTip text={[{ title: `Pages each column is calculated on (Total: ${all.toLocaleString()} pages)`,
          lines: [...labels.map((label, i) => `${label}: ${report.total.scores[i].pages.toLocaleString()} pages`),
            "Each page is Match or No Match. A page both sides call Blank / Junk counts as a Match on the fields the "
            + "accuracy does not score there (Member, DOS, Provider Signature)."] }]} />
        <span style={{ marginLeft: "auto" }}><CopySectionTable /></span>
      </h3>
      <p className="chart-details-note">{note}</p>
      <div className="chart-details-table-wrap">
        <table className="chart-details-table confidence-report-table">
          <thead>
            <tr>{header.map((h, i) => (
              <th key={h} className={i ? "num" : undefined} >{h}</th>
            ))}</tr>
          </thead>
          <tbody>
            {[...report.bands, report.total].map((b) => {
              const open = openBands.has(b.label);
              return (
                <Fragment key={b.label}>
                  <tr className={b === report.total ? "chart-details-total" : undefined} style={{ cursor: "pointer" }}
                      onClick={() => toggle(b.label)} aria-expanded={open} title="Show / hide its clusters">
                    {reportLine(b, all).map((c, i) => (
                      <td key={i} className={i ? `num ${i >= 3 ? reportCellClass(c) ?? "" : ""}` : undefined}
                          >
                        {i === 0 ? <span title={String(c)}>{`${open ? "▾" : "▸"} ${c}`}</span> : <ReportValue value={c} />}
                      </td>
                    ))}
                  </tr>
                  {open ? b.byCluster.map((c, k) => (
                    <tr key={`${b.label}|${c.cluster}`} className={`confidence-report-cluster${k % 2 ? " is-odd" : ""}`}>
                      {reportClusterLine(c, all, keys, set.subset).map((v, i) => (
                        <td key={i} className={i ? `num ${i >= 3 ? reportCellClass(v) ?? "" : ""}` : undefined}
                            style={i ? undefined : { paddingLeft: "1.6rem" }}
                            title={i === 0 ? String(v).trim() : undefined}>
                          <ReportValue value={v} />
                        </td>
                      ))}
                    </tr>
                  )) : null}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** The Overview tables' Band and Charts column widths (2026-11-25, user: aligned across groups). */
const BAND_COL = "6rem";
const CHARTS_COL = "4.2rem";

/** 0/7 .. 7/7: pages by how many of the seven streams match (2026-11-25, user). */
const STREAM_HEADS = Array.from({ length: OVERALL_STREAMS + 1 }, (_, k) => `${k}/${OVERALL_STREAMS}`);

/** One Overview group (2026-11-25, user: Chart Confidence, Page Confidence, Page Score, each
 * clearly set apart with two tables): pages by the measure's band (Match = every metric
 * matching), then each metric's accuracy by the same band. ``charts``: the chart group's
 * chart counts per band. */
function BandTables({ title, note, unit, bands, charts, metricBands, streams, rows = BAND_ROWS }: {
  title: string; note: string; unit: "Chart" | "Page"; bands: LevelScore[]; charts?: number[];
  metricBands: Map<MetricId, LevelScore[]>; streams: number[][];
  /** The rows: [label, its colour class]; the % bands by default. */
  rows?: [string, string][];
}) {
  const streamTotal = streams.reduce((acc, row) => acc.map((n, k) => n + row[k]), new Array<number>(OVERALL_STREAMS + 1).fill(0));
  const share = (n: number, total: number) => (total ? `${Math.round((100 * n) / total)}%` : "—");
  // Accuracy (6/7), 2026-11-25 (user): pages with at least 6 of the 7 streams matching, of the
  // pages counted by streams.
  const nearShare = (row: number[]) => share(row[OVERALL_STREAMS - 1] + row[OVERALL_STREAMS], row.reduce((sum, n) => sum + n, 0));
  const t = bands.reduce((acc, b) => ({ pages: acc.pages + b.pages, yes: acc.yes + b.yes }), { pages: 0, yes: 0 });
  const chartTotal = charts?.reduce((sum, n) => sum + n, 0);
  return (
    <div className="confidence-group">
      <h3 className="confidence-group-title">{title}</h3>
      <p className="chart-details-note">{note} Match = every metric on the page matches.</p>
      <section>
        <h4>{unit} level: accuracy by band <CopySectionTable /></h4>
        <table className="chart-details-table confidence-band-table">
          {/* 2026-11-25 (user): the same column widths in all three groups; without a Charts
              column the Band column takes its width, so every later column lines up. */}
          <colgroup>
            <col style={{ width: charts ? BAND_COL : `calc(${BAND_COL} + ${CHARTS_COL})` }} />
            {charts ? <col style={{ width: CHARTS_COL }} /> : null}
            <col style={{ width: "4.8rem" }} />
            {STREAM_HEADS.map((h) => <col key={h} style={{ width: "4rem" }} />)}
            <col style={{ width: "4.6rem" }} /><col style={{ width: "5rem" }} />
            <col style={{ width: "5rem" }} /><col style={{ width: "5.6rem" }} />
          </colgroup>
          <thead>
            <tr><th>Band</th>{charts ? <th className="num">Charts</th> : null}<th className="num">Pages</th>
              {STREAM_HEADS.map((h) => <th key={h} className="num">{h}</th>)}
              <th className="num">Match</th><th className="num">No Match</th><th className="num">Accuracy</th>
              <th className="num" title={`Pages with at least ${OVERALL_STREAMS - 1} of the ${OVERALL_STREAMS} metrics matching`}>
                Accuracy ({OVERALL_STREAMS - 1}/{OVERALL_STREAMS})
              </th></tr>
          </thead>
          <tbody>
            {rows.map(([label, level], i) => {
              const b = bands[i];
              return (
                <tr key={label}>
                  <td className={`level-text-${level}`}>{label}</td>
                  {charts ? <td className="num">{charts[i].toLocaleString()}</td> : null}
                  <td className="num">{b.pages.toLocaleString()}</td>
                  {streams[i].map((n, k) => <td key={k} className="num">{n.toLocaleString()}</td>)}
                  <td className="num">{b.yes.toLocaleString()}</td>
                  <td className="num">{(b.no + b.maybe).toLocaleString()}</td>
                  <td className="num">{b.pages ? share(b.yes, b.pages) : "—"}</td>
                  <td className="num">{nearShare(streams[i])}</td>
                </tr>
              );
            })}
            <tr className="chart-details-total">
              <td>Total</td>
              {chartTotal != null ? <td className="num">{chartTotal.toLocaleString()}</td> : null}
              <td className="num">{t.pages.toLocaleString()}</td>
              {streamTotal.map((n, k) => <td key={k} className="num">{n.toLocaleString()}</td>)}
              <td className="num">{t.yes.toLocaleString()}</td>
              <td className="num">{(t.pages - t.yes).toLocaleString()}</td><td className="num">{share(t.yes, t.pages)}</td>
              <td className="num">{nearShare(streamTotal)}</td>
            </tr>
          </tbody>
        </table>
      </section>
      <section>
        <h4>Metric level: each metric's accuracy by band <CopySectionTable /></h4>
        <table className="chart-details-table confidence-band-table">
          <colgroup>
            <col style={{ width: `calc(${BAND_COL} + ${CHARTS_COL})` }} />
            {LIVE_METRICS.map((m) => <col key={m.id} />)}
          </colgroup>
          <thead>
            <tr><th>Band</th>
              {LIVE_METRICS.map((m) => <th key={m.id} className="num">{m.tableLabel ?? m.label}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map(([label, level], i) => (
              <tr key={label}>
                <td className={`level-text-${level}`}>{label}</td>
                {LIVE_METRICS.map((m) => {
                  const b = metricBands.get(m.id)![i];
                  return <td key={m.id} className="num">{b.pages ? scorePct(b) : "—"}</td>;
                })}
              </tr>
            ))}
            <tr className="chart-details-total">
              <td>Total</td>
              {LIVE_METRICS.map((m) => {
                const all = metricBands.get(m.id)!.reduce((acc, b) => ({ pages: acc.pages + b.pages, yes: acc.yes + b.yes, maybe: acc.maybe + b.maybe, no: acc.no + b.no }), emptyScore());
                return <td key={m.id} className="num">{scorePct(all)}</td>;
              })}
            </tr>
          </tbody>
        </table>
      </section>
    </div>
  );
}

/** Shown while the report loads: the scoring reads every chart with ground truth. */
function CalculatingPanel() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return (
    <div className="accuracy-calculating" role="status" aria-live="polite">
      <Loader2 className="accuracy-calculating-spin" size={28} aria-hidden="true" />
      <p className="accuracy-calculating-title">Please wait while we calculate accuracy…</p>
      <p className="accuracy-calculating-detail">
        Comparing every page that has ground truth with the pipeline&apos;s results.
        {seconds >= 3 ? ` ${seconds}s` : ""}
      </p>
    </div>
  );
}

const CHARTS_PER_PAGE = 10;

type SortKey = "name" | "run" | "verified" | "pages" | "overall" | MetricId;
type SortDir = "asc" | "desc";

/** A score column: one metric, or Overall. */
type ScoreColumn = MetricId | "overall";

/** Inclusive percent range; a row with no score is hidden while a range is set. */
type Range = { min: number; max: number };

/** What a column can be filtered on: its Accuracy, and Precision / Recall / F1 of Class Yes
 * (Cred. Match in place of F1 for Provider Signature). */
type Measure = "accuracy" | "precision" | "recall" | "f1" | "credMatch" | "invoiceMatch" | "duplicateMatch"
  | "readableAccuracy";
type ColumnRanges = Partial<Record<Measure, Range>>;
const RATE_MEASURES = [
  { key: "precision", label: "Precision", percent: precisionPercent },
  { key: "recall", label: "Recall", percent: recallPercent },
  { key: "f1", label: "F1", percent: f1Percent },
  { key: "credMatch", label: "Cred. M", percent: credMatchPercent },
] as const;

/** Match % on the pages either side calls Yes: both Yes over Yes on either side (No / No
 * left out, as the Additional Metrics tables). Null when neither side calls any page Yes. */
function yesMatchPercent(rates: ClassRates | undefined): number | null {
  if (!rates) return null;
  const total = rates.tp + rates.fp + rates.fn;
  return total === 0 ? null : Math.round((100 * rates.tp) / total);
}

/** Beside B/J (2026-11-14, user): sliders for Invoice and Duplicate Match, e.g. to list the
 * files under 100%. Duplicate = Yes only (Partial counts as No). */
const BJ_EXTRA_MEASURES = [
  { key: "invoiceMatch", label: "Invoice Match", percent: (row: ChartAccuracy) => yesMatchPercent(row.invoiceRates) },
  { key: "duplicateMatch", label: "Duplicate Match", percent: (row: ChartAccuracy) => yesMatchPercent(row.duplicateRates) },
] as const;

/** Readable accuracy (2026-11-30, user): a chart's Readability match on its scored pages (matching /
 * scored; blank, Not Applicable and unlabelled pages left out). Null when no page is scored. */
function readableAccuracyPercent(row: ChartAccuracy): number | null {
  const r = row.readabilityRates;
  const total = r ? r.tp + r.tn + r.fp + r.fn : 0;
  return r && total ? Math.round((100 * (r.tp + r.tn)) / total) : null;
}

/** Beside Orientation (2026-11-30, user): a slider for Readable Accuracy (Readability is an
 * Additional Metric, not a column). */
const ORIENTATION_EXTRA_MEASURES = [
  { key: "readableAccuracy", label: "Readable Accuracy", percent: readableAccuracyPercent },
] as const;

/** The rate measures a column offers: F1, or Cred. Match on Provider Signature. */
function measuresFor(column: ScoreColumn) {
  return RATE_MEASURES.filter((measure) =>
    column === "signature" ? measure.key !== "f1" : measure.key !== "credMatch",
  );
}

/** Filters keyed by column, then by measure. */
type Filters = Partial<Record<ScoreColumn, ColumnRanges>>;

const NO_TALLY: Tally = { yes: 0, no: 0, maybe: 0, scored: 0, na: 0 };

/** A column's tally; a column that is no longer a metric (a saved view from before it was removed,
 * e.g. Readability, 2026-11-30) reads as nothing scored instead of breaking the page. */
function columnTally(row: ChartAccuracy, column: ScoreColumn): Tally {
  return (column === "overall" ? row.overall : row.metrics[column]) ?? NO_TALLY;
}

function inRange(value: number | null, range: Range | undefined): boolean {
  if (!range) return true;
  return value !== null && value >= range.min && value <= range.max;
}

function passesFilters(row: ChartAccuracy, filters: Filters): boolean {
  for (const [column, f] of Object.entries(filters) as [ScoreColumn, Filters[ScoreColumn]][]) {
    if (!f) continue;
    if (!inRange(accuracyPercent(columnTally(row, column)), f.accuracy)) return false;
    const rates = column === "overall" ? undefined : rowRatesFor(row, column);
    for (const measure of RATE_MEASURES) {
      if (f[measure.key] && !inRange(rates ? measure.percent(rates) : null, f[measure.key])) return false;
    }
    for (const measure of [...BJ_EXTRA_MEASURES, ...ORIENTATION_EXTRA_MEASURES]) {
      if (f[measure.key] && !inRange(measure.percent(row), f[measure.key])) return false;
    }
  }
  return true;
}

/** One 0–100 bar with a Min and a Max handle: two range inputs stacked on one
 * track, where only the handles take the pointer. */
/** A typed percent for one end of a range: applied on Enter or leaving the box, clamped to
 * 0-100; Escape or a non-number puts the current value back. */
function PercentBox({
  label,
  value,
  onCommit,
}: {
  label: string;
  value: number;
  onCommit: (value: number) => void;
}) {
  const [draft, setDraft] = useState(String(value));
  useEffect(() => setDraft(String(value)), [value]);
  function commit() {
    const typed = Number(draft.trim().replace(/%$/, ""));
    if (draft.trim() === "" || Number.isNaN(typed)) {
      setDraft(String(value));
      return;
    }
    const next = Math.round(Math.min(100, Math.max(0, typed)));
    setDraft(String(next));
    if (next !== value) onCommit(next);
  }
  return (
    <label className="accuracy-range-box">
      <input
        type="text"
        inputMode="numeric"
        value={draft}
        aria-label={label}
        onFocus={(e) => e.target.select()}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit();
          if (e.key === "Escape") {
            e.stopPropagation();
            setDraft(String(value));
          }
        }}
      />
      %
    </label>
  );
}

function RangeSliders({
  label,
  range,
  onChange,
}: {
  label: string;
  range: Range;
  onChange: (range: Range) => void;
}) {
  return (
    <fieldset className="accuracy-filter-range">
      <legend>
        {/* The range only once it is narrowed: an untouched slider reads just its name. */}
        {label}
        {range.min > 0 || range.max < 100 ? (
          <>
            : <strong>{range.min}%–{range.max}%</strong>
          </>
        ) : null}
      </legend>
      <div className="accuracy-range">
        <div className="accuracy-range-track" aria-hidden="true">
          <div
            className="accuracy-range-fill"
            style={{ left: `${range.min}%`, right: `${100 - range.max}%` }}
          />
        </div>
        <input
          type="range"
          min={0}
          max={100}
          value={range.min}
          aria-label={`${label} minimum`}
          // When both handles meet at the top, the Min handle must stay grabbable.
          className={range.min > 50 ? "on-top" : undefined}
          onChange={(e) => onChange({ min: Math.min(Number(e.target.value), range.max), max: range.max })}
        />
        <input
          type="range"
          min={0}
          max={100}
          value={range.max}
          aria-label={`${label} maximum`}
          onChange={(e) => onChange({ min: range.min, max: Math.max(Number(e.target.value), range.min) })}
        />
      </div>
      {/* Or click and type: each box takes 0-100 and keeps Min at or under Max. */}
      <div className="accuracy-range-scale">
        <PercentBox
          label={`${label} minimum`}
          value={range.min}
          onCommit={(value) => onChange({ min: Math.min(value, range.max), max: range.max })}
        />
        <PercentBox
          label={`${label} maximum`}
          value={range.max}
          onCommit={(value) => onChange({ min: range.min, max: Math.max(value, range.min) })}
        />
      </div>
    </fieldset>
  );
}

const FULL_RANGE: Range = { min: 0, max: 100 };

/** The filter button at the right of a score column's header, and its slider popover. */
function ColumnFilter({
  label,
  value,
  classLabel,
  column,
  onChange,
}: {
  label: string;
  column: ScoreColumn;
  value: ColumnRanges | undefined;
  /** Set on a column with a Class Yes block ("Name & DOB = Yes"): also filter on its
   * Precision, Recall and F1. */
  classLabel?: string;
  onChange: (value: ColumnRanges | undefined) => void;
}) {
  const active = isActive(value);

  function set(part: Measure, range: Range) {
    const full = range.min === 0 && range.max === 100;
    const next: ColumnRanges = { ...value, [part]: full ? undefined : range };
    onChange(Object.values(next).some(Boolean) ? next : undefined);
  }

  return (
    <ColumnFilterButton label={label} active={active} icon={<Filter size={11} aria-hidden="true" />}>
      {() => (
        <>
          <RangeSliders label="Accuracy" range={value?.accuracy ?? FULL_RANGE} onChange={(r) => set("accuracy", r)} />
          {classLabel
            ? measuresFor(column).map((measure) => (
                <RangeSliders
                  key={measure.key}
                  label={`${measure.label} (${classLabel})`}
                  range={value?.[measure.key] ?? FULL_RANGE}
                  onChange={(r) => set(measure.key, r)}
                />
              ))
            : null}
          {column === "blankJunk"
            ? BJ_EXTRA_MEASURES.map((measure) => (
                <RangeSliders
                  key={measure.key}
                  label={`${measure.label} (Yes on either side)`}
                  range={value?.[measure.key] ?? FULL_RANGE}
                  onChange={(r) => set(measure.key, r)}
                />
              ))
            : null}
          {column === "orientation"
            ? ORIENTATION_EXTRA_MEASURES.map((measure) => (
                <RangeSliders
                  key={measure.key}
                  label={`${measure.label} (scored pages)`}
                  range={value?.[measure.key] ?? FULL_RANGE}
                  onChange={(r) => set(measure.key, r)}
                />
              ))
            : null}
          <button type="button" className="column-filter-clear" disabled={!active} onClick={() => onChange(undefined)}>
            Clear
          </button>
        </>
      )}
    </ColumnFilterButton>
  );
}

function isActive(value: ColumnRanges | undefined): boolean {
  return Boolean(value && Object.values(value).some(Boolean));
}

/** The filter button on the Last Run At header: keep files last run from a date and time, up
 * to another (a range, 2026-12-04, user). Same button and popover as the score columns. */
function RunAfterColumnFilter({
  value,
  onChange,
}: {
  value: string | null;
  onChange: (next: string | null) => void;
}) {
  return (
    <ColumnFilterButton
      label="Last Run At"
      active={Boolean(value)}
      icon={<CalendarClock size={11} aria-hidden="true" />}
      width={288}
      align="start"
      popoverClassName="run-after-popover"
    >
      {(close) => (
        <RunAfterForm
          value={value}
          range
          onApply={(next) => {
            onChange(next);
            close();
          }}
        />
      )}
    </ColumnFilterButton>
  );
}

/** chart_list.language says Spanish (2026-12-18, user). */
const isSpanish = (value: string | null | undefined) => (value ?? "").trim().toLowerCase() === "spanish";
/** 2026-12-20 (user: "Remove Spanish Remove ... Instead in Chart column give like a filter to filter language"): the
 * chart's language for the filter; no language on record reads English. */
const languageOf = (value: string | null | undefined) => {
  const v = (value ?? "").trim().toLowerCase();
  return v ? v[0].toUpperCase() + v.slice(1) : "English";
};

/** A chart's values for one metadata filter: one for Scope / Source / Measure / Retrieval,
 * any number for Tag (2026-11-07). None reads "(Blank)". */
function metaValues(row: ChartAccuracy, key: MetaFilterKey): string[] {
  if (key === "tag") return row.tags ?? [];
  if (key === "cluster") return row.chartCluster ? [row.chartCluster] : [];
  const value =
    key === "scope" ? row.projectScope
    : key === "source" ? row.sourceName
    : key === "measure" ? row.measure
    : row.rrMethod;
  return value ? [value] : [];
}

function passesMeta(row: ChartAccuracy, filters: MetaFilters): boolean {
  return CHART_META_FILTERS.every(({ key }) => {
    const wanted = filters[key];
    if (!wanted?.length) return true;
    const values = metaValues(row, key);
    // 2026-12-30 (user): a Tag can be excluded ("!tag").
    return passesIncludeExclude(values.length ? values : [BLANK_META], wanted);
  });
}

/** Milliseconds for sorting; a missing date sorts last whichever way. */
function timeOf(value: string | null | undefined): number | null {
  const t = value ? new Date(value).getTime() : NaN;
  return Number.isNaN(t) ? null : t;
}

/** One file's Class 1 counts for a metric, where the metric has a Class 1. */
function rowRatesFor(row: ChartAccuracy, id: MetricId): ClassRates | undefined {
  if (id === "blankJunk") return row.blankJunkRates;
  if (id === "member") return row.memberRates;
  if (id === "orientation") return row.orientationRates;
  if (id === "signature") return row.signatureRates;
  if (id === "dos") return row.dosRates;
  return undefined;
}

/** The number a column sorts on: a time, a page count or an accuracy percent. */
function sortValue(row: ChartAccuracy, key: Exclude<SortKey, "name">): number | null {
  if (key === "run") return timeOf(row.lastUpdatedAt);
  // 2026-11-19 (user): the Confidence column (was Last Verified At): High > Medium > Low, then the %.
  if (key === "verified") {
    const cc = row.confidence;
    if (!cc?.level) return null;
    return ({ high: 3, medium: 2, low: 1 } as const)[cc.level] * 1000 + Math.round((cc.value ?? 0) * 100);
  }
  if (key === "pages") return row.overall.scored;
  return accuracyPercent(columnTally(row, key));
}

/** A missing value sorts last whichever way; ties fall back to the chart name. */
function compareRows(a: ChartAccuracy, b: ChartAccuracy, key: SortKey, dir: SortDir): number {
  const sign = dir === "asc" ? 1 : -1;
  const byName = a.chartName.localeCompare(b.chartName, undefined, { numeric: true });
  if (key === "name") return sign * byName;
  const va = sortValue(a, key);
  const vb = sortValue(b, key);
  if (va === null || vb === null) {
    if (va === vb) return byName;
    return va === null ? 1 : -1;
  }
  return sign * (va - vb) || byName;
}

/** The last scored rows, kept while review-ui is open so reopening the page (or
 * Back from a chart) shows them at once while a fresh copy loads behind them. */
let lastRows: { source: string; rows: ChartAccuracy[] } | null = null;

/** The cache holds rows scored one way: ground truth, and Extracted, Final or Final (LLM). */
function scoringKey(): string {
  return `${readGroundTruthSource()}|${currentAccuracyBasis()}|${accuracyTruth()}`;
}


/** 2026-12-16 (user: "make each mode have a URL at top"): ?view=extracted | final | llm | client. */
const VIEW_PARAM = "view";
const VIEW_OF: Record<AccuracyBasis, string> = { raw: "extracted", final: "final", final_llm: "llm", client: "client" };
const BASIS_OF: Record<string, AccuracyBasis> = { extracted: "raw", final: "final", llm: "final_llm", client: "client" };

/** The Final table a basis reads (X-Final). */
function finalTableOf(basis: AccuracyBasis): "final" | "final_llm" | "client" {
  return basis === "final_llm" || basis === "client" ? basis : "final";
}

/** The page's view (2026-12-16, user: "In main also default to Client on opening"; "in client - accuracy view -
 * show only Client"): the client's copy is always Client; ours takes the URL's ?view= (a refresh keeps it), else
 * opens on Client. */
function savedBasis(): AccuracyBasis {
  if (isClientCopy()) return "client";
  try {
    const fromUrl = BASIS_OF[new URLSearchParams(window.location.search).get(VIEW_PARAM) ?? ""];
    if (fromUrl) return fromUrl;
  } catch {
    /* no URL API */
  }
  return "client";
}

const BASIS_CHOICES: { basis: AccuracyBasis; label: string }[] = [
  { basis: "raw", label: "Extracted" },
  { basis: "final", label: "Final" },
  { basis: "final_llm", label: "Final (LLM)" },
  { basis: "client", label: "Client" },
];

/** Puts the view in the URL (?view=...), keeping the rest of it; no new history entry. */
function writeViewParam(basis: AccuracyBasis): void {
  if (isClientCopy()) return; // 2026-12-23 (user): the client's copy names no view in its URL
  try {
    const url = new URL(window.location.href);
    url.searchParams.set(VIEW_PARAM, VIEW_OF[basis]);
    window.history.replaceState(window.history.state, "", url.toString());
  } catch {
    /* no URL API: the toggle still works */
  }
}

/** Accuracy page: Extracted, Final or Final (LLM) (2026-12-12, user). Opens on Final. */
function BasisToggle({ value, onChange }: { value: AccuracyBasis; onChange: (next: AccuracyBasis) => void }) {
  return (
    <span className="accuracy-truth-toggle" role="group" aria-label="Score on Extracted, Final, Final (LLM) or Client"
          title="Extracted: the stages' own values. Final: the final stage, without the LLM. Final (LLM): Final with every LLM answer. Client: Final with the LLM's DOS, Blank / Junk, page type and codability (what the client sees). The choice is in the URL (?view=).">
      <span className="include-extracted">
        {(isClientCopy() ? BASIS_CHOICES.filter((c) => c.basis === "client") : BASIS_CHOICES).map(({ basis, label }) => (
          <button key={basis} type="button" aria-pressed={value === basis}
                  className={`include-extracted-option${value === basis ? " is-active" : ""}`}
                  onClick={() => { if (value !== basis) onChange(basis); }}>
            {label}
          </button>
        ))}
      </span>
    </span>
  );
}

/** 2026-11-25 (user): the testing user scores on Client or QA ground truth (this browser). */
function TruthToggle({ value, onChange }: { value: AccuracyTruth; onChange: (next: AccuracyTruth) => void }) {
  if (!isQaUser()) return null;
  return (
    <span className="accuracy-truth-toggle" role="group" aria-label="Ground truth to score against"
          title="Client: the client's ground truth. QA: the QA ground truth (Manual Review files and the chart view's QA column); charts with no QA are left out.">
      <span className="accuracy-truth-label">Ground Truth</span>
      <span className="include-extracted">
        {(["client", "qa"] as const).map((choice) => (
          <button key={choice} type="button" aria-pressed={value === choice}
                  className={`include-extracted-option${value === choice ? " is-active" : ""}`}
                  onClick={() => { if (value !== choice) onChange(choice); }}>
            {choice === "qa" ? "QA" : "Client"}
          </button>
        ))}
      </span>
    </span>
  );
}

/** Download Page Level Accuracy (2026-11-16, user): verdicts only (the default), or with the
 * values each metric compared, as GT_ / Algo_ columns after the verdicts. Always a CSV. */
/** Where a running accuracy download is (2026-11-29, user: show the pages as they are built and
 * the file as it streams in). */
type DownloadProgress = {
  step: "pages" | "sending" | "receiving" | "csv";
  done: number;
  total: number | null;
};

function megabytes(bytes: number): string {
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function progressText(progress: DownloadProgress): string {
  const { step, done, total } = progress;
  if (step === "pages") return `Building pages… ${done.toLocaleString()} / ${(total ?? 0).toLocaleString()}`;
  if (step === "sending") return `Sending ${done.toLocaleString()} pages to the server… building the Excel file`;
  if (step === "receiving") return total ? `Downloading… ${megabytes(done)} / ${megabytes(total)}` : `Downloading… ${megabytes(done)}`;
  return "Excel failed: writing the CSV instead…";
}

function progressShare(progress: DownloadProgress): number | null {
  if (progress.step === "sending" || progress.step === "csv" || !progress.total) return null;
  return Math.min(1, progress.done / progress.total);
}

function PageAccuracyDownloadDialog({
  charts,
  pages,
  progress,
  onCancel,
  onDownload,
}: {
  charts: number;
  pages: number;
  progress: DownloadProgress | null;
  onCancel: () => void;
  onDownload: (withValues: boolean) => void;
}) {
  const [withValues, setWithValues] = useState(false);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);
  const choices: [boolean, string, string][] = [
    [false, "Match only", "Match / No Match per metric."],
    [true, "Along with values", "Adds GT_ and Algo_ value columns."],
  ];
  return createPortal(
    <div className="modal-backdrop" role="presentation" onClick={onCancel}>
      <div
        className="modal-card accuracy-download-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="page-accuracy-download-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-card-header">
          <div className="blob-auth-title-row">
            <Download size={18} aria-hidden="true" />
            <h2 id="page-accuracy-download-title">Download Accuracy</h2>
          </div>
          <button type="button" className="modal-close" onClick={onCancel} aria-label="Close">
            <X size={16} />
          </button>
        </div>
        <p className="blob-auth-copy">
          {pages.toLocaleString()} scored page{pages === 1 ? "" : "s"} from {charts.toLocaleString()} chart
          {charts === 1 ? "" : "s"} (filters applied), as an Excel file with two tabs: Pages (page level,
          with each page's confidence) and Charts (chart level accuracy and confidence).
        </p>
        {progress ? (
          <div className="accuracy-download-progress" role="status" aria-live="polite">
            <div className="accuracy-download-progress-bar">
              {progressShare(progress) == null ? (
                <span className="indeterminate" />
              ) : (
                <span style={{ width: `${Math.round((progressShare(progress) ?? 0) * 100)}%` }} />
              )}
            </div>
            <p>{progressText(progress)}</p>
          </div>
        ) : null}
        <div className="download-results-choice" role="radiogroup" aria-label="What to include">
          {choices.map(([value, title, detail]) => (
            <label key={title} className={withValues === value ? "active" : undefined}>
              <input
                type="radio"
                name="page-accuracy-download"
                checked={withValues === value}
                disabled={progress != null}
                onChange={() => setWithValues(value)}
              />
              <span>
                <strong>{title}</strong>
                <span>{detail}</span>
              </span>
            </label>
          ))}
        </div>
        <div className="download-results-actions">
          <button type="button" className="landing-file-viewer-btn" onClick={onCancel}>
            Cancel
          </button>
          <button
            type="button"
            className="landing-file-viewer-btn landing-file-viewer-btn-primary"
            onClick={() => onDownload(withValues)}
            disabled={progress != null}
            autoFocus
          >
            <Download size={14} aria-hidden="true" />
            {progress ? "Downloading…" : "Download"}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

export default function AccuracyView({ onBack, onOpenChart, chartHref }: Props) {
  const cached = lastRows?.source === scoringKey() ? lastRows.rows : null;
  const [allRows, setRows] = useState<ChartAccuracy[]>(cached ?? []);
  // Nothing to show yet: the full Calculating panel. Cached rows on screen: a small note.
  const [loading, setLoading] = useState(cached === null);
  const [refreshing, setRefreshing] = useState(false);
  const [reloads, setReloads] = useState(0);
  // The testing user's Client / QA ground truth (2026-11-25); everyone else: Client.
  const [truth, setTruth] = useState<AccuracyTruth>(accuracyTruth());
  const changeTruth = (next: AccuracyTruth) => {
    setAccuracyTruth(next);
    setTruth(next);
  };
  // 2026-12-12 (user): opens on Final (LLM). 2026-12-13 (user: "Refresh at top bring you back to the LLM Final
  // or Final view or Extracted as per previous"): the last choice, kept across a refresh.
  const [basis, setBasis] = useState<AccuracyBasis>(savedBasis);
  const changeBasis = (next: AccuracyBasis) => {
    setAccuracyBasis(next);
    setFinalOverride(finalTableOf(next));
    setBasis(next);
    writeViewParam(next);
  };
  useEffect(() => {
    setAccuracyBasis(basis);
    setFinalOverride(finalTableOf(basis));
    writeViewParam(basis);
    return () => {
      setAccuracyBasis("final");
      setFinalOverride(null); // back to the deployment's default
    };
  }, []);
  const [downloadOpen, setDownloadOpen] = useState(false);
  const [downloadProgress, setDownloadProgress] = useState<DownloadProgress | null>(null);
  const downloadAbort = useRef<AbortController | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Search, column filters, sort and page survive opening a chart and coming Back.
  // Newest run first, like the home page.
  const [view, setView] = useViewState<{
    query: string;
    page: number;
    sortKey: SortKey;
    sortDir: SortDir;
    filters: Filters;
    /** ISO date-time (India offset): only files last run at or after it; null = all. */
    runAfter: string | null;
    /** Source / Measure / Retrieval. */
    meta: MetaFilters;
    runs: string[];
    batches: string[];
    /** Pages (scored pages) and Confidence column filters (2026-11-25, user). */
    pagesRange?: NumberRange | null;
    confidenceFilter?: ConfidenceFilter | null;
    /** 2026-12-20 (user): the Chart column's Language filter; unset = every language but Spanish (2026-12-17, user:
     * "Spanish charts are removed from Accuracy View"), [] = every language. */
    languages?: string[];
  }>("accuracy", {
    query: "", page: 1, sortKey: "run", sortDir: "desc", filters: {}, runAfter: null, meta: {}, runs: [], batches: [],
  });
  // 2026-11-30: a saved sort / filter on a column that no longer exists (Readability moved to
  // Additional Metrics) is dropped, not read.
  const known = new Set<string>(["overall", ...METRICS.map((metric) => metric.id)]);
  const { query, page, sortDir } = view;
  const sortKey: SortKey = ["name", "run", "verified", "pages"].includes(view.sortKey) || known.has(view.sortKey)
    ? view.sortKey : "run";
  const filters: Filters = useMemo(() => Object.fromEntries(
    Object.entries(view.filters ?? {}).filter(([column]) => ["overall", ...METRICS.map((metric) => metric.id)].includes(column)),
  ) as Filters, [view.filters]);
  const runAfter = view.runAfter ?? null;
  const meta = useMemo(() => view.meta ?? {}, [view.meta]);
  const runs = useMemo(() => view.runs ?? [], [view.runs]);
  const batches = useMemo(() => view.batches ?? [], [view.batches]);
  const pagesRange = view.pagesRange ?? null;
  const confidenceFilter = view.confidenceFilter ?? null;
  const languageOptions = useMemo(
    () => [...new Set(allRows.map((r) => languageOf(r.language)))].sort((a, b) => a.localeCompare(b)),
    [allRows],
  );
  const languages = useMemo(
    () => view.languages ?? languageOptions.filter((l) => !isSpanish(l)),
    [view.languages, languageOptions],
  );
  const languageOn = languages.length > 0 && languages.length < languageOptions.length;
  // The chart-level filters (Run after, Run, Batch, Source, Measure, Retrieval).
  const rows = useMemo(
    () =>
      allRows.filter(
        (row) =>
          ranAfter(row.lastUpdatedAt, runAfter) &&
          passesMeta(row, meta) &&
          (!runs.length || (row.runId != null && runs.includes(row.runId))) &&
          (!batches.length || (row.batchId != null && batches.includes(row.batchId))) &&
          inNumberRange(row.overall.scored, pagesRange) &&
          passesConfidence(row.confidence, confidenceFilter) &&
          (!languageOn || languages.includes(languageOf(row.language))),
      ),
    [allRows, runAfter, meta, runs, batches, pagesRange, confidenceFilter, languages, languageOn],
  );
  const byNumber = (a: string, b: string) => a.localeCompare(b, undefined, { numeric: true });
  const runOptions = useMemo(
    () => [...new Set(allRows.map((row) => row.runId).filter((v): v is string => Boolean(v)))].sort(byNumber),
    [allRows],
  );
  // Batches of the chosen run(s), or every batch when no run is chosen.
  const batchOptions = useMemo(
    () =>
      [
        ...new Set(
          allRows
            .filter((row) => !runs.length || (row.runId != null && runs.includes(row.runId)))
            .map((row) => row.batchId)
            .filter((v): v is string => Boolean(v)),
        ),
      ].sort(byNumber),
    [allRows, runs],
  );
  const metaOptions = useMemo(() => {
    const out = {} as Record<MetaFilterKey, string[]>;
    for (const { key } of CHART_META_FILTERS) {
      const values = new Set<string>();
      let blank = false;
      for (const row of allRows) {
        const found = metaValues(row, key);
        for (const value of found) values.add(value);
        if (!found.length) blank = true;
      }
      // A chart with no value is offered as "(Blank)", last.
      out[key] = [...values].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
      if (blank) out[key].push(BLANK_META);
    }
    return out;
  }, [allRows]);
  const setQuery = (value: string) => setView({ query: value });
  const setPage = (value: number) => setView({ page: value });

  function setFilter(column: ScoreColumn, value: Filters[ScoreColumn]) {
    const next = { ...filters };
    if (value) next[column] = value;
    else delete next[column];
    setView({ filters: next, page: 1 });
  }

  // Same behaviour as the home page: click again to flip; name starts A→Z, numbers highest first.
  function toggleSort(key: SortKey) {
    if (sortKey === key) {
      setView({ sortDir: sortDir === "asc" ? "desc" : "asc", page: 1 });
    } else {
      setView({ sortKey: key, sortDir: key === "name" ? "asc" : "desc", page: 1 });
    }
  }

  function sortIndicator(key: SortKey): string {
    if (sortKey !== key) return "";
    return sortDir === "asc" ? " ↑" : " ↓";
  }

  function SortHeader({
    sort,
    label,
    filter,
    runFilter = false,
    extra,
    extraActive = false,
  }: {
    sort: SortKey;
    label: string;
    filter?: ScoreColumn;
    runFilter?: boolean;
    /** Another filter button after the title (Pages, Confidence). */
    extra?: ReactNode;
    extraActive?: boolean;
  }) {
    const rates = filter && filter !== "overall" ? ratesFor(filter) : undefined;
    const filtered =
      (filter ? isActive(filters[filter]) : false) || (runFilter && Boolean(runAfter)) || extraActive;
    return (
      <th
        scope="col"
        className={filtered ? "is-filtered" : undefined}
        aria-sort={sortKey === sort ? (sortDir === "asc" ? "ascending" : "descending") : "none"}
      >
        <span className="column-th">
          <button
            type="button"
            className={`th-sort${sortKey === sort ? " active" : ""}`}
            onClick={() => toggleSort(sort)}
          >
            {label}
            {sortIndicator(sort)}
          </button>
          {filter ? (
            <ColumnFilter
              label={label}
              column={filter}
              value={filters[filter]}
              classLabel={rates && filter !== "overall" ? ratesLabelFor(filter) : undefined}
              onChange={(value) => setFilter(filter, value)}
            />
          ) : null}
          {runFilter ? (
            <RunAfterColumnFilter value={runAfter} onChange={(next) => setView({ runAfter: next, page: 1 })} />
          ) : null}
          {extra}
        </span>
      </th>
    );
  }

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const showing = lastRows?.source === scoringKey();
      if (showing) setRefreshing(true);
      else setLoading(true);
      setError(null);
      try {
        // Refresh (reloads > 0) skips the backend's minute-long reuse.
        // 2026-12-27 (user): scored on the backend; QA scoring (the testing user) still scores in the browser.
        const report = await getAccuracyReport(
          reloads > 0,
          scoringMode() === "extracted" ? "extracted" : "final",
          truth === "qa",
        );
        // QA scoring (the testing user): each page's QA entry as its ground truth; a chart
        // with no QA is left out, a page with none is not scored.
        const qa = truth === "qa" ? (await getAllQaGroundTruth()).charts ?? {} : null;
        if (cancelled) return;
        const scored: ChartAccuracy[] = [];
        for (const chart of report.charts) {
          const fromBackend = !qa && chart.scored ? (chart.scored as ChartAccuracy) : null;
          if (!fromBackend && !chart.document) continue;
          let document = chart.document as ImagingDocumentResponse;
          if (qa) {
            const pagesQa = qa[chart.chartId] ?? qa[chart.chartName];
            if (!pagesQa) continue;
            document = {
              ...document,
              pages: document.pages.map((page) => {
                const entry = pagesQa[String(page.pageNumber)];
                return { ...page, groundTruth: entry ? qaGroundTruth(page, entry) : null };
              }),
            };
          }
          const row = fromBackend
            ? { ...fromBackend, chartId: chart.chartId, chartName: chart.chartName }
            : scoreChart(chart.chartId, chart.chartName, document, chart.confidencePages ?? []);
          row.lastUpdatedAt = chart.lastUpdatedAt ?? null;
          row.lastVerifiedAt = chart.lastVerifiedAt ?? null;
          row.runId = chart.runId ?? null;
          row.batchId = chart.batchId ?? null;
          row.projectScope = chart.projectScope ?? null;
          row.sourceName = chart.sourceName ?? null;
          row.measure = chart.measure ?? null;
          row.rrMethod = chart.rrMethod ?? null;
          row.tags = chart.tags ?? [];
          row.chartCluster = chart.chartCluster ?? null;
          row.language = chart.language ?? null;
          // Runs before MIN_LAST_RUN used older rules; leave them out.
          const ranAt = row.lastUpdatedAt ? new Date(row.lastUpdatedAt) : null;
          const recent = ranAt != null && !Number.isNaN(ranAt.getTime()) && ranAt >= new Date(`${MIN_LAST_RUN}T00:00:00+05:30`);
          if (row.overall.scored > 0 && recent) scored.push(row);
        }
        scored.sort((a, b) => a.chartName.localeCompare(b.chartName));
        if (!cancelled) {
          lastRows = { source: scoringKey(), rows: scored };
          setRows(scored);
        }
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : "Could not load accuracy");
      } finally {
        if (!cancelled) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [reloads, truth, basis]);

  // "By chart": search by file / chart name and the column filters, 10 per page. The
  // donuts stay on all files.
  const filterCount = Object.keys(filters).length;
  const allFilterCount =
    filterCount + (runAfter ? 1 : 0) + metaFilterCount(meta) + (runs.length ? 1 : 0) + (batches.length ? 1 : 0) +
    (rangeOn(pagesRange) ? 1 : 0) + (confidenceFilterOn(confidenceFilter) ? 1 : 0) + (languageOn ? 1 : 0);
  const clearAll = () =>
    setView({
      filters: {}, runAfter: null, meta: {}, runs: [], batches: [], pagesRange: null, confidenceFilter: null, languages: [],
      page: 1,
    });
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matched = rows.filter(
      (row) => (!needle || row.chartName.toLowerCase().includes(needle)) && passesFilters(row, filters),
    );
    return matched.sort((a, b) => compareRows(a, b, sortKey, sortDir));
  }, [rows, query, filters, sortKey, sortDir]);
  // The donuts score the charts the table lists: every filter and the search apply.
  const overallByMetric = useMemo(() => {
    const out = {} as Record<MetricId, Tally>;
    for (const metric of METRICS) {
      out[metric.id] = sumTallies(filtered.map((row) => row.metrics[metric.id]));
    }
    return out;
  }, [filtered]);

  const overall = useMemo(() => sumTallies(filtered.map((row) => row.overall)), [filtered]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / CHARTS_PER_PAGE));
  // Back from a chart: the scroll position too, once the rows are back (2026-11-16, user).
  const scrollRef = useScrollRestore("accuracy", !loading && filtered.length > 0);
  const currentPage = Math.min(page, totalPages);
  const pageRows = filtered.slice(
    (currentPage - 1) * CHARTS_PER_PAGE,
    currentPage * CHARTS_PER_PAGE,
  );
  const rangeStart = filtered.length === 0 ? 0 : (currentPage - 1) * CHARTS_PER_PAGE + 1;
  const rangeEnd = Math.min(currentPage * CHARTS_PER_PAGE, filtered.length);
  const pageNumbers = useMemo(() => {
    const maxButtons = 7;
    if (totalPages <= maxButtons) return Array.from({ length: totalPages }, (_, i) => i + 1);
    const pages = new Set<number>([1, totalPages, currentPage]);
    for (let d = 1; pages.size < maxButtons - 1; d++) {
      if (currentPage - d >= 1) pages.add(currentPage - d);
      if (currentPage + d <= totalPages) pages.add(currentPage + d);
    }
    return [...pages].sort((a, b) => a - b);
  }, [currentPage, totalPages]);

  const blankJunkRates = useMemo(
    () => sumRates(filtered.map((row) => row.blankJunkRates)),
    [filtered],
  );
  const memberRates = useMemo(() => sumRates(filtered.map((row) => row.memberRates)), [filtered]);
  const memberMatrix = useMemo(() => sumMemberMatrix(filtered.map((row) => row.memberMatrix)), [filtered]);
  const dosMatrix = useMemo(() => sumMemberMatrix(filtered.map((row) => row.dosMatrix)), [filtered]);
  const codableMatrix = useMemo(() => sumMemberMatrix(filtered.map((row) => row.codableMatrix)), [filtered]);
  const signatureRates = useMemo(
    () => sumRates(filtered.map((row) => row.signatureRates)),
    [filtered],
  );
  const dosRates = useMemo(() => sumRates(filtered.map((row) => row.dosRates)), [filtered]);
  const orientationRates = useMemo(
    () => sumRates(filtered.map((row) => row.orientationRates)),
    [filtered],
  );
  const readabilityRates = useMemo(
    () => sumRates(filtered.flatMap((row) => (row.readabilityRates ? [row.readabilityRates] : []))),
    [filtered],
  );
  /** Class 1 counts across all files. */
  const ratesFor = (id: MetricId) =>
    id === "blankJunk"
      ? blankJunkRates
      : id === "member"
        ? memberRates
        : id === "orientation"
          ? orientationRates
          : id === "signature"
            ? signatureRates
            : id === "dos"
              ? dosRates
              : undefined;
  const ratesLabelFor = (id: MetricId) =>
    id === "member"
      ? "Name & DOB = Yes"
      : id === "orientation"
        ? "Rotated (not 0°) = Yes"
        : id === "signature"
          ? "Signature = Yes"
          : id === "dos"
            ? "Date = Yes"
            : "Blank/Junk = Yes";

  // 2026-11-19 (user): one .xlsx, two tabs: Pages (page level) and Charts (chart level). If
  // the server cannot build it, the page-level CSV as before.
  // 2026-11-29 (user): the dialog stays open and shows the pages as they are built, then the
  // file as it streams back; Cancel stops it.
  async function downloadPageAccuracy(withValues: boolean) {
    const day = new Date().toISOString().slice(0, 10);
    const save = (blob: Blob, name: string) => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
    const controller = new AbortController();
    downloadAbort.current = controller;
    const { signal } = controller;
    let pages: Table | null = null;
    try {
      pages = await pageAccuracyTableInBatches(filtered, withValues,
        (done, total) => setDownloadProgress({ step: "pages", done, total }), signal);
      const charts = chartAccuracyTable(filtered);
      setDownloadProgress({ step: "sending", done: pages.rows.length, total: null });
      const blob = await downloadXlsx([
        { name: "Pages", header: pages.header, rows: pages.rows },
        { name: "Charts", header: charts.header, rows: charts.rows },
      ], { signal, onProgress: (received, total) => setDownloadProgress({ step: "receiving", done: received, total }) });
      save(blob, `accuracy${withValues ? "_with_values" : ""}_${day}.xlsx`);
    } catch (error) {
      if (!signal.aborted) {
        setDownloadProgress({ step: "csv", done: 0, total: null });
        try {
          const table = pages ?? (await pageAccuracyTableInBatches(filtered, withValues, () => undefined, signal));
          save(new Blob(["\ufeff" + tableCsv(table)], { type: "text/csv;charset=utf-8" }),
            `page_level_accuracy${withValues ? "_with_values" : ""}_${day}.csv`);
        } catch {
          // cancelled while the CSV was built
        }
      } else if (!(error instanceof DOMException && error.name === "AbortError")) {
        console.warn("accuracy download stopped", error);
      }
    } finally {
      if (downloadAbort.current === controller) downloadAbort.current = null;
      setDownloadProgress(null);
      setDownloadOpen(false);
    }
  }

  return (
    <div className="workspace accuracy-view" ref={scrollRef}>
      {downloadOpen ? (
        <PageAccuracyDownloadDialog
          charts={filtered.length}
          pages={filtered.reduce((sum, chart) => sum + chart.pages.length, 0)}
          progress={downloadProgress}
          onCancel={() => {
            downloadAbort.current?.abort();
            setDownloadOpen(false);
          }}
          onDownload={(withValues) => {
            void downloadPageAccuracy(withValues);
          }}
        />
      ) : null}
      <div className="workspace-header">
        <div className="workspace-header-start">
          <button type="button" className="back-btn" onClick={onBack}>
            <ArrowLeft size={15} aria-hidden="true" />
            Back
          </button>
          <div className="workspace-title">
            <h1>Accuracy View</h1>
          </div>
          {/* 2026-12-02 (user): the Score switch is only in the profile menu (was also here). */}
        </div>
        <div className="accuracy-refresh">
          {!loading ? (
          <>
            {refreshing ? (
              <span className="accuracy-refresh-note">
                <Loader2 size={13} className="accuracy-calculating-spin" aria-hidden="true" />
                Updating…
              </span>
            ) : null}
            <button
              type="button"
              className="back-btn"
              disabled={refreshing || filtered.length === 0}
              title="Every scored page of the charts shown (filters applied): Match / No Match per metric, as a CSV"
              onClick={() => setDownloadOpen(true)}
            >
              <Download size={14} aria-hidden="true" />
              Download Page Level Accuracy
            </button>
            <button
              type="button"
              className="back-btn"
              disabled={refreshing}
              title="Recalculate from the latest pipeline results and ground truth"
              onClick={() => setReloads((n) => n + 1)}
            >
              <RefreshCw size={14} aria-hidden="true" />
              Refresh
            </button>
          </>
          ) : null}
          {isClientCopy() ? null : <BasisToggle value={basis} onChange={changeBasis} />}
        </div>
      </div>

      {error ? <div className="error-banner">{error}</div> : null}


      {loading ? (
        <CalculatingPanel />
      ) : allRows.length === 0 ? (
        <p className="accuracy-status">
          No pages with {truth === "qa" ? "QA " : ""}ground truth to score from runs on or after {MIN_LAST_RUN_LABEL}.{" "}
          <TruthToggle value={truth} onChange={changeTruth} />
        </p>
      ) : (
        <>
          <section className="accuracy-section" aria-label="Accuracy by metric">
            <div className="accuracy-metric-head">
              <h2>By metric</h2>
              <span className="accuracy-extra-links">
                <TruthToggle value={truth} onChange={changeTruth} />
                <ConfidenceMetrics rows={filtered} />
                <AdditionalMetrics readability={readabilityRates} />
              </span>
            </div>
            <p className="accuracy-compared">
              {runAfter ? <>{runAfter.includes("|") ? "Last run" : "Run after"} <strong>{fmtRunAfter(runAfter)}</strong> · </> : null}
              {allFilterCount || query.trim() ? <>Filtered · </> : null}
              Comparison: <strong>{filtered.length}</strong> {filtered.length === 1 ? "Chart" : "Charts"},{" "}
              <strong>{overall.scored}</strong> {overall.scored === 1 ? "Page" : "Pages"}
            </p>
            <p className="accuracy-note">
              Match counts as 1 and No Match as 0. Only Page Type has a Partial, counted as a full match for now. Overall = pages with all seven streams matching (7/7), a Page Type Partial counting as a match.
            </p>
            <div className="accuracy-donuts">
              <OverallDonut tally={overall} />
              {METRICS.map((metric) =>
                metric.comingSoon ? (
                  <figure key={metric.id} className="accuracy-donut-card accuracy-coming-soon" aria-label={`${metric.label}: coming soon`}>
                    <svg className="accuracy-donut" viewBox="0 0 100 100" aria-hidden="true">
                      <circle className="accuracy-donut-track" cx="50" cy="50" r="36" />
                    </svg>
                    <figcaption>{metric.label}</figcaption>
                    <p>Coming soon</p>
                  </figure>
                ) : (
                <Donut
                  key={metric.id}
                  label={metric.label}
                  detail={metric.rule}
                  tally={overallByMetric[metric.id]}
                  info={metric.id === "member"
                    ? memberInfo(metric.rule, overallByMetric.member, memberRates, memberMatrix)
                    : metric.id === "dos"
                      ? [...metricInfo(metric.rule, overallByMetric.dos, true, undefined, "", dosTables(dosMatrix)), dosYesSection(dosMatrix)]
                      : metricInfo(
                        metric.rule,
                        overallByMetric[metric.id],
                        Boolean(metric.binary),
                        // DOS has its own Yes view (page counts), above.
                        ["blankJunk", "orientation", "signature"].includes(metric.id) ? ratesFor(metric.id) : undefined,
                        ratesLabelFor(metric.id),
                        metric.id === "codeable" ? codableTables(codableMatrix) : [],
                      ).concat(metric.id === "signature" ? [credentialSection(signatureRates)] : [])}
                  rates={ratesFor(metric.id)}
                  ratesLabel={ratesLabelFor(metric.id)}
                  binary={metric.binary}
                />
                ),
              )}
            </div>
          </section>

          <section className="accuracy-section" aria-label="Accuracy by chart">
            <div className="accuracy-chart-head">
              {/* The count of charts the filters and search leave, as History shows its total. */}
              <div className="landing-history-title">
                <h2>By chart</h2>
                <span
                  className="landing-history-count"
                  title={allFilterCount || query.trim() ? `Charts matching the filters, of ${allRows.length}` : "Charts"}
                >
                  {filtered.length}
                </span>
              </div>
              {/* Search, then Run, Batch, Source, Measure, Retrieval beside it: they narrow
                  the table and the donuts above it. */}
              <div className="top-filter-bar accuracy-chart-filters" aria-label="Chart filters">
                <label className="landing-search accuracy-search">
                  <Search size={14} aria-hidden="true" />
                  <input
                    type="search"
                    value={query}
                    onChange={(e) => {
                      setQuery(e.target.value);
                      setPage(1);
                    }}
                    placeholder="Search file / chart…"
                    aria-label="Search files"
                  />
                </label>

                <TopCheckFilter
                  label="Run"
                  options={runOptions}
                  selected={runs}
                  formatOption={formatRunLabel}
                  onChange={(next) => setView({ runs: next, batches: next.length ? batches : [], page: 1 })}
                />
                <TopCheckFilter
                  label="Batch"
                  options={batchOptions}
                  selected={batches}
                  formatOption={formatBatchLabel}
                  onChange={(next) => setView({ batches: next, page: 1 })}
                />
                <MetaFilterBar only={CHART_META_FILTERS} options={metaOptions} filters={meta} onChange={(next) => setView({ meta: next, page: 1 })} />
                <ClearAllFilters count={allFilterCount} onClear={clearAll} />
              </div>
            </div>
            <div className="accuracy-table-scroll">
            <table className="landing-history-table accuracy-table">
              <thead>
                <tr>
                  {SortHeader({
                    sort: "name",
                    label: "Chart",
                    extraActive: languageOn,
                    extra: (
                      <ColumnFilterButton label="Language" active={languageOn} icon={<Filter size={11} aria-hidden="true" />}>
                        {() => (
                          <CheckListFilter
                            options={languageOptions}
                            selected={languages}
                            formatOption={(v) => v}
                            onChange={(next) => setView({ languages: next, page: 1 })}
                          />
                        )}
                      </ColumnFilterButton>
                    ),
                  })}
                  {SortHeader({ sort: "run", label: "Last Run At", runFilter: true })}
                  {SortHeader({
                    sort: "verified",
                    label: "Confidence",
                    extraActive: confidenceFilterOn(confidenceFilter),
                    extra: (
                      <ColumnFilterButton
                        label="Confidence"
                        active={confidenceFilterOn(confidenceFilter)}
                        icon={<Filter size={11} aria-hidden="true" />}
                      >
                        {() => (
                          <ConfidenceFilterForm
                            value={confidenceFilter}
                            onChange={(next) => setView({ confidenceFilter: next, page: 1 })}
                          />
                        )}
                      </ColumnFilterButton>
                    ),
                  })}
                  {SortHeader({
                    sort: "pages",
                    label: "Pages",
                    extraActive: rangeOn(pagesRange),
                    extra: (
                      <ColumnFilterButton
                        label="Pages"
                        active={rangeOn(pagesRange)}
                        icon={<Filter size={11} aria-hidden="true" />}
                      >
                        {(close) => (
                          <NumberRangeForm
                            value={pagesRange}
                            onApply={(next) => {
                              setView({ pagesRange: next, page: 1 });
                              close();
                            }}
                          />
                        )}
                      </ColumnFilterButton>
                    ),
                  })}
                  {LIVE_METRICS.map((metric) => (
                    <Fragment key={metric.id}>
                      {SortHeader({ sort: metric.id, label: metric.tableLabel ?? metric.label, filter: metric.id })}
                    </Fragment>
                  ))}
                  {SortHeader({ sort: "overall", label: "Overall", filter: "overall" })}
                </tr>
              </thead>
              <tbody>
                {pageRows.length === 0 ? (
                  <tr>
                    <td colSpan={LIVE_METRICS.length + 5} className="accuracy-empty">
                      {query.trim()
                        ? `No file matches “${query.trim()}”${filterCount ? " and the column filters" : ""}.`
                        : "No file matches the column filters."}
                    </td>
                  </tr>
                ) : null}
                {pageRows.map((row) => (
                  <tr
                    key={row.chartId}
                    title={row.confidence?.level
                      ? `Confidence ${row.confidence.level}: pages Very High ${row.confidence.veryHigh ?? 0} · High ${row.confidence.counts.high - (row.confidence.veryHigh ?? 0)} · Medium ${row.confidence.counts.medium} · Low ${row.confidence.counts.low}`
                      : undefined}
                  >
                    <th
                      scope="row"
                      // 2026-12-04 (user): hovering the chart name shows its tags, run, batch and cluster.
                      title={[
                        `Tags: ${row.tags?.length ? row.tags.join(", ") : "None"}`,
                        `Run: ${row.runId || "None"}`,
                        `Batch: ${row.batchId || "None"}`,
                        `Cluster: ${row.chartCluster || "None"}`,
                      ].join("\n")}
                    >
                      <a
                        className="accuracy-chart-link"
                        href={chartHref(row.chartId)}
                        onClick={(event) => {
                          // Cmd / Ctrl / Shift / middle click keep the browser's new-tab behaviour.
                          if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
                          event.preventDefault();
                          saveAccuracyOrder(filtered.map((r) => ({ id: r.chartId, name: r.chartName })));
                          onOpenChart(row.chartId);
                        }}
                      >
                        {row.chartName}
                      </a>
                      {/* 2026-12-18 (user: "a rounded S logo along with the chart"): chart_list.language = spanish. */}
                      {isSpanish(row.language) ? (
                        <span className="chart-lang-badge" title="Spanish chart (utilities/spanish_check.py)" aria-label="Spanish">S</span>
                      ) : null}
                      <button
                        type="button"
                        className="accuracy-chart-newtab"
                        title="Open in new tab"
                        aria-label={`Open ${row.chartName} in a new tab`}
                        // window.open (not a target=_blank link) so the new tab keeps this tab's sign-in.
                        onClick={() => {
                          saveAccuracyOrder(filtered.map((r) => ({ id: r.chartId, name: r.chartName })));
                          window.open(chartHref(row.chartId), "_blank");
                        }}
                      >
                        <ExternalLink size={12} aria-hidden="true" />
                      </button>
                    </th>
                    <td className="landing-col-updated accuracy-col-date">
                      <DateLines iso={row.lastUpdatedAt} />
                    </td>
                    <td className="accuracy-col-confidence"
                        title="Chart confidence: High = 80%+ of pages High; Low = 20%+ of pages Low; else Medium">
                      {row.confidence?.level ? (
                        <div className="accuracy-cell">
                          <strong>
                            {Math.round((row.confidence.value ?? 0) * 100)}%{" "}
                            <span className={`chart-glance-pill level-${row.confidence.level}`}>
                              {levelLabel(row.confidence.level)}
                            </span>
                          </strong>
                          <dl className="accuracy-class-grid">
                            {(["high", "medium", "low"] as const).map((lv) => (
                              <div key={lv}>
                                <dt>{levelLabel(lv)}</dt>
                                <dd>{row.confidence?.counts[lv] ?? 0}</dd>
                              </div>
                            ))}
                          </dl>
                        </div>
                      ) : "—"}
                    </td>
                    <td className="landing-col-num">{row.overall.scored}</td>
                    {LIVE_METRICS.map((metric) => (
                      <td key={metric.id}>
                        <CompactScore
                          tally={row.metrics[metric.id]}
                          binary={metric.binary}
                          rates={rowRatesFor(row, metric.id)}
                          narrow={NARROW_METRICS.has(metric.id)}
                          wide={WIDE_METRICS.has(metric.id)}
                          member={MEMBER_METRICS.has(metric.id)}
                        />
                      </td>
                    ))}
                    <td>
                      <CompactScore tally={row.overall} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
            {filtered.length > 0 ? (
              <div className="landing-pagination" aria-label="Files pagination">
                <span className="landing-pagination-meta">
                  {rangeStart}–{rangeEnd} of {filtered.length}
                  {query.trim() || filterCount ? ` (of ${rows.length})` : ""}
                </span>
                <div className="landing-pagination-controls">
                  <button
                    type="button"
                    className="landing-page-btn"
                    disabled={currentPage <= 1}
                    onClick={() => setPage(Math.max(1, currentPage - 1))}
                    aria-label="Previous page"
                  >
                    <ChevronLeft size={14} />
                  </button>
                  {pageNumbers.map((n, idx) => {
                    const prev = pageNumbers[idx - 1];
                    return (
                      <span key={n} className="landing-page-num-wrap">
                        {prev != null && n - prev > 1 ? (
                          <span className="landing-page-ellipsis">…</span>
                        ) : null}
                        <button
                          type="button"
                          className={`landing-page-num${n === currentPage ? " active" : ""}`}
                          onClick={() => setPage(n)}
                          aria-label={`Page ${n}`}
                          aria-current={n === currentPage ? "page" : undefined}
                        >
                          {n}
                        </button>
                      </span>
                    );
                  })}
                  <button
                    type="button"
                    className="landing-page-btn"
                    disabled={currentPage >= totalPages}
                    onClick={() => setPage(Math.min(totalPages, currentPage + 1))}
                    aria-label="Next page"
                  >
                    <ChevronRight size={14} />
                  </button>
                </div>
              </div>
            ) : null}
          </section>
        </>
      )}
    </div>
  );
}
