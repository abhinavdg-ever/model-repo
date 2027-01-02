import { CONFIDENCE_FIELDS, setExtractedMatches, chartConfidence, featureConfidences, isCriticalPageType, isJunkPage, levelLabel, pageConfidence, pageLevelLabel, type ChartConfidence, type PageConfidence } from "./confidenceLevel";
import { chartSequencing, pageSequenceMarks, type SequencingTally } from "./sequencing";
import { finalLlmView, finalView, lastBlankOrJunk } from "./finalView";
import type { ImagingManifestDetails,
  ImagingDocumentResponse,
  ImagingPageResult,
  ImagingSectionsProcessed,
} from "./api";
import {
  blankJunkTruth,
  groundTruthBits,
  gtCredentials,
  gtPageTypeLabel,
  gtSignature,
  hasGroundTruth,
  invoiceFlag,
  type GtBit,
} from "./groundTruth";
import { DEFAULT_DOS, NON_VISIT_DOS, splitPageType } from "./ImagingPanel";
import { scoreExtractedOnly, scoreFinalOnly } from "./clientView";
import { dobMatchesManifest, nameMatchesManifest, twoDobs } from "./memberMatch";

export type Verdict = "yes" | "maybe" | "no";

export type MetricId =
  | "member"
  | "dos"
  | "blankJunk"
  | "pageType"
  | "codeable"
  | "signature"
  | "orientation";

/** ``inOverall: false`` = scored, but not part of the page's overall match.
 * ``binary`` = Match or No Match only, never Partial (only Page Type has a Partial).
 * ``comingSoon`` = shown greyed as "Coming soon", not in the chart table. */
export const METRICS: {
  id: MetricId;
  label: string;
  /** Shorter header for the By chart table, where it differs. */
  tableLabel?: string;
  rule: string;
  inOverall?: boolean;
  binary?: boolean;
  comingSoon?: boolean;
}[] = [
  {
    id: "member",
    label: "Member Verification",
    binary: true,
    rule: "Name and DOB: the ground truth (Yes / No / Not Found; blank = not scored) vs what the pipeline found. Match = both agree, Not Found = Not Found included. Not scored on a page the ground truth and the pipeline both call Blank / Junk (as Provider). Member ID is not scored.",
  },
  {
    id: "dos",
    label: "DOS",
    binary: true,
    rule: "Labelled From / To equal the Final or Extracted DOS = Match. Not Found = Not Found is a Match (no label and no pipeline date). Not scored on a page the ground truth and the pipeline both call Blank / Junk (as Member and Provider).",
  },
  {
    id: "blankJunk",
    label: "Blank / Junk",
    binary: true,
    rule: "Blank / Junk Yes or No equals the ground truth. Blank vs Junk does not matter.",
  },
  {
    id: "pageType",
    label: "Page Type",
    rule: "The client label mapped to our L1 > L2 > L3. Match = our Final or Extracted path starts with it; Partial = same L1 or a listed neighbour (counted as a full match for now). A page Blank / Junk or Duplicate = Yes (not Partial) on both sides is a Match whatever its type; on one side only, the types are compared as on any page. A pipeline duplicate carries its original page's type and is scored on it.",
  },
  {
    id: "codeable",
    label: "Codable / Non-Codable",
    tableLabel: "Codability",
    binary: true,
    rule: "Pipeline Codable vs ground truth Codable = Match; pipeline Discharge vs ground truth Codable = Match; pipeline Non-Codable vs ground truth Non-Codable = Match; anything else = No Match. The better of Final and Extracted. A Blank / Junk page with no codability of its own is Non-Codable (both sides Blank / Junk: Non-Codable). Unlabelled pages are not scored.",
  },
  {
    id: "signature",
    label: "Provider Signature",
    binary: true,
    rule: "Provider Signature Yes / No (blank = No) equals whether the pipeline found a signature. Cred. M: of the pages whose ground truth says Provider Signature Yes and gives credentials, those sharing at least one with the pipeline. Not scored on a page the ground truth and the pipeline both call Blank / Junk (as Member).",
  },
  {
    id: "orientation",
    label: "Orientation",
    binary: true,
    rule: "Text angle (0 / 90 / 180 / 270) equals the ground truth; NA = 0°.",
  },
];

/** The metrics with a score on screen (the chart table's columns). */
export const LIVE_METRICS = METRICS.filter((metric) => !metric.comingSoon);

/** The metrics a page's overall match is built from: the seven streams. */
const OVERALL_METRICS = METRICS.filter((metric) => metric.inOverall !== false);
export const OVERALL_STREAMS = OVERALL_METRICS.length;

/** yes = Match, maybe = Partial, no = No Match; na = Not Available (counted, not scored).
 * Overall only: ``matched[k]`` = pages with k of the seven streams matching (0..7), and
 * ``fullOnly`` = the accuracy counts full matches only (7 of 7; a Partial scores 0). */
export type Tally = {
  yes: number;
  no: number;
  maybe: number;
  scored: number;
  na: number;
  matched?: number[];
  fullOnly?: boolean;
};

/** Counts for Class 1 (the "Yes" class): true / false positives and negatives. */
export type ClassRates = {
  tp: number;
  fp: number;
  fn: number;
  tn: number;
  /** Provider Signature only: pages the ground truth gives credentials for, and of
   * them, those whose extracted credentials match. */
  credCases?: number;
  credMatch?: number;
};

/** Charts whose last run is before this date are left out of the report. */
export const MIN_LAST_RUN = "2026-10-12";
/** MIN_LAST_RUN as people read it ("12 Oct 2026"), for the page's text. */
export const MIN_LAST_RUN_LABEL = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC",
}).format(new Date(`${MIN_LAST_RUN}T00:00:00Z`));

export type ChartAccuracy = {
  chartId: string;
  chartName: string;
  lastUpdatedAt?: string | null;
  lastVerifiedAt?: string | null;
  /** Run / Batch and chart metadata, for the filters above the By chart table. */
  runId?: string | null;
  batchId?: string | null;
  projectScope?: string | null;
  sourceName?: string | null;
  measure?: string | null;
  rrMethod?: string | null;
  tags?: string[];
  chartCluster?: string | null;
  /** chart_list.language: spanish / mixed / english / unknown (2026-12-18, user). */
  language?: string | null;
  metrics: Record<MetricId, Tally>;
  /** Page sequencing against its ground truth (2026-12-14, user: Confidence Analysis' Page Sequencing tab). */
  sequencing?: SequencingTally;
  overall: Tally;
  /** Class 1 = a blank or junk page. */
  blankJunkRates: ClassRates;
  /** Class 1 = a rotated page (not 0°). */
  orientationRates: ClassRates;
  /** Readability (2026-11-30, user: in Additional Metrics, not a metric): Class 1 = not readable. */
  readabilityRates?: ClassRates;
  /** Class 1 = both the member's Name and DOB are on the page. */
  memberRates: ClassRates;
  /** Member Stats: ground truth x pipeline counts (2026-11-14). */
  memberMatrix?: MemberMatrix;
  /** DOS Stats: From / To Match, No Match, Not Found and Both counts (2026-11-14). */
  dosMatrix?: MemberMatrix;
  /** Codability Stats: ground truth x pipeline counts (2026-11-14). */
  codableMatrix?: MemberMatrix;
  /** Class 1 = Invoice; Class 1 = a duplicate (Yes or Partial) (2026-11-14). */
  invoiceRates?: ClassRates;
  duplicateRates?: ClassRates;
  /** Duplicate Stats: ground truth Yes / No x pipeline Yes / No (2 x 2; ground-truth Partial not scored, 2026-12-19). */
  dupMatrix?: MemberMatrix;
  /** Class 1 = the ground truth says the page is signed; credMatch counts its credentials. */
  signatureRates: ClassRates;
  /** Class 1 = the ground truth dates the page. */
  dosRates: ClassRates;
  /** Each scored page's verdicts, for the page-level download. */
  pages: PageAccuracy[];
  /** Additional Metrics: Visibility and Invoice (not in the seven streams). */
  extra: ExtraCounts;
  /** The chart's confidence level (2026-11-19, user; confidenceLevel.ts): shades its row. */
  confidence?: ChartConfidence;
};

/** Additional Metrics (2026-11-12, user), shown behind the Accuracy View's link.
 * Visibility: pages the ground truth labels Visible Yes / No and the pipeline measured;
 * ``na`` = labelled, not measured. Invoice: ``both`` = pages the ground truth and the
 * pipeline both call an invoice; ``gtOnly`` / ``algoOnly`` = one side only. */
export type ExtraCounts = {
  visibility: { match: number; scored: number; na: number };
  /** ``neither`` (2026-11-13): labelled pages neither side calls an invoice. */
  invoice: { both: number; gtOnly: number; algoOnly: number; neither: number };
  /** Duplicate (2026-11-13, user): pages with a ground-truth Is Duplicate, by
   * "<truth>|<pipeline>" over yes / partial / no, e.g. ``"yes|partial"``. */
  duplicate: Record<string, number>;
};

export type DupState = "yes" | "partial" | "no";
export const DUP_STATES: DupState[] = ["yes", "partial", "no"];

function emptyExtra(): ExtraCounts {
  return {
    visibility: { match: 0, scored: 0, na: 0 },
    invoice: { both: 0, gtOnly: 0, algoOnly: 0, neither: 0 },
    duplicate: {},
  };
}

/** A ground-truth Is Duplicate as yes / partial / no. */
/** 2026-11-29 (user): Member, Provider Signature / Credentials and DOS are not scored only on a page
 * the ground truth and the pipeline BOTH call Blank / Junk; a page one side calls Blank / Junk, and
 * a duplicate, is scored (2026-11-14: either side, or a duplicate). */
export function notScoredForPeople(page: ImagingPageResult): boolean {
  const gt = page.groundTruth;
  const pipelineBlankJunk = page.isDuplicate !== true && (page.blankOrJunk ?? "").trim().toLowerCase().startsWith("yes");
  const gtBlankJunk = gt ? (blankJunkTruth(gt) ?? "").toLowerCase().startsWith("yes") : false;
  // 2026-12-02 (user): an Invoice page (either side) is scored as any other page. 2026-12-23 (user): not when
  // both sides call it Blank / Junk: a real invoice is Main, so that page's Invoice type is a carried label.
  return pipelineBlankJunk && gtBlankJunk;
}

/** 2026-12-17 (user: "Duplicate page if matched ... not scored, exclude"): a page the ground truth
 * and the pipeline BOTH call a Duplicate (Yes, not Partial) is left out of every metric and of
 * Overall; only the Duplicate metric still counts it. */
export function bothDuplicate(page: ImagingPageResult): boolean {
  return gtDuplicate(page.groundTruth?.isDuplicate) === "yes" && page.isDuplicate === true && !isInvoicePage(page);
}

/** 2026-12-02 (user): an Invoice page -- the ground truth's or the pipeline's -- is treated as any
 * other page: every metric scored, never left out as Blank / Junk. */
export function isInvoicePage(page: ImagingPageResult): boolean {
  return gtInvoice(page) || algoInvoice(page);
}

/** Page Type (2026-11-16, user): a page Blank / Junk = Yes or Duplicate = Yes (not Partial) on
 * both sides is a Match whatever type each gives. 2026-12-02 (user): on one side only, the types
 * are still compared as on any page (no longer a No Match by itself); the pipeline's duplicate and
 * Blank / Junk page carry their own Page Type. ``gt`` and ``pipeline`` are both true only when both
 * sides leave the page out. */
export function pageTypeOut(page: ImagingPageResult): { gt: boolean; pipeline: boolean } {
  const gt = page.groundTruth;
  const gtBlankJunk = gt ? (blankJunkTruth(gt) ?? "").toLowerCase().startsWith("yes") : false;
  const pipelineBlankJunk = (page.blankOrJunk ?? "").trim().toLowerCase().startsWith("yes");
  // 2026-12-23 (user): a page both sides call Blank / Junk is out even if a side's type says Invoice.
  const both = (gtBlankJunk && pipelineBlankJunk && page.isDuplicate !== true)
    || ((gtBlankJunk || gtDuplicate(gt?.isDuplicate) === "yes") && (pipelineBlankJunk || page.isDuplicate === true)
      && !isInvoicePage(page));
  return { gt: both, pipeline: both };
}

function gtDuplicate(value: string | null | undefined): DupState | null {
  const folded = (value ?? "").trim().toLowerCase();
  if (folded === "1" || folded.startsWith("yes") || folded === "y" || folded === "true") return "yes";
  if (folded.startsWith("partial")) return "partial";
  if (folded === "0" || folded.startsWith("no") || folded === "n" || folded === "false") return "no";
  return null;
}

/** The pipeline's Duplicate: Yes (a duplicate), Partial (a 100% text match a hard block
 * kept a normal page), else No. */
function algoDuplicate(page: ImagingPageResult): DupState {
  if (page.isDuplicate === true) return "yes";
  if (page.isDuplicateContent === true) return "partial";
  return "no";
}


/** The ground truth's invoice (2026-11-12, user): Is Invoice = Yes / 1, or Invoice as its
 * page type (Encounter Type, else the Page Type cell). */
function gtInvoice(page: ImagingPageResult): boolean {
  const gt = page.groundTruth;
  // 2026-12-21 (user: "GT should have \"Invoice\" too"; "invoice_flag is needed"): Is Invoice = Yes, or a ground-truth
  // page type that is Invoice (not Billing & Invoices).
  return Boolean(gt) && (invoiceFlag(gt?.isInvoice) || /^\s*invoice\b/i.test(text(gt ? gtPageTypeLabel(gt) : null)));
}

/** The pipeline's invoice (2026-11-12, user): its Final Page Type is Invoice
 * (imaging_final.page_type; shown as "Invoice (sub-type)"). */
function algoInvoice(page: ImagingPageResult): boolean {
  // Invoice, Invoice (Invoice Page) or Invoice Page; the Final, else the Extracted type.
  // 2026-12-21 (user: "Final page type = Invoice should be used"): the Final page type only, no Extracted fallback.
  return /^\s*invoice\b/i.test(text(page.finalPageType));
}

/** Both the ground truth and the pipeline call the page Blank / Junk (a duplicate is not the pipeline's Blank / Junk). */
function pageBothBlankJunk(page: ImagingPageResult): boolean {
  const gt = (page.groundTruth ? (blankJunkTruth(page.groundTruth) ?? "") : "").toLowerCase().startsWith("yes");
  return gt && page.isDuplicate !== true && (page.blankOrJunk ?? "").trim().toLowerCase().startsWith("yes");
}

function addExtra(extra: ExtraCounts, page: ImagingPageResult): void {
  const truth = yesNo(page.groundTruth?.isVisible);
  if (truth) {
    // Is Readable (2026-11-28, user): the pipeline's is_readable, else the page-tag model's
    // visibility; against the ground truth's Yes / No.
    const high = page.isReadable ?? page.isVisible;
    // Readability v2 (2026-11-28): a blank page (R0, Not Applicable) or one the reviewer calls blank is not counted.
    const blankTruth = /^\s*(yes|y|true|blank)/i.test(String(page.groundTruth?.blankPage ?? ""));
    if (page.readabilityRule === "R0" || blankTruth) extra.visibility.na += 1;
    else if (high == null) extra.visibility.na += 1;
    else {
      extra.visibility.scored += 1;
      if (high === (truth === "yes")) extra.visibility.match += 1;
    }
  }
  // 2026-12-21 (user: "both side marked junk - not to be used in invoice calculation").
  const bjBoth = pageBothBlankJunk(page);
  if (!bjBoth) {
    const gt = gtInvoice(page);
    const algo = algoInvoice(page);
    if (gt && algo) extra.invoice.both += 1;
    else if (gt) extra.invoice.gtOnly += 1;
    else if (algo) extra.invoice.algoOnly += 1;
    else extra.invoice.neither += 1;
  }
  // 2026-12-21 (user: "I mean both sides agree ones"): a page both sides call Blank / Junk is not scored for Duplicate.
  const dupTruth = bjBoth ? null : gtDuplicate(page.groundTruth?.isDuplicate);
  // 2026-12-21 (user: "match partial with both Yes, no and partial. else match yes with yes and no with no"): a
  // ground-truth Partial matches whatever the pipeline says (scored as the pipeline's own side); the pipeline's
  // Copy of N is No.
  if (dupTruth) {
    const algo = algoDuplicate(page) === "yes" ? "yes" : "no";
    const key = `${dupTruth === "partial" ? algo : dupTruth}|${algo}`;
    extra.duplicate[key] = (extra.duplicate[key] ?? 0) + 1;
  }
}

/** Precision, recall, F1 and accuracy from a 2 x 2 table (null when undefined). */
export type BinaryScores = { precision: number | null; recall: number | null; f1: number | null; accuracy: number | null };

export function binaryScores(tp: number, fp: number, fn: number, tn: number): BinaryScores {
  const precision = tp + fp ? tp / (tp + fp) : null;
  const recall = tp + fn ? tp / (tp + fn) : null;
  const f1 = precision != null && recall != null && precision + recall > 0 ? (2 * precision * recall) / (precision + recall) : null;
  const total = tp + fp + fn + tn;
  return { precision, recall, f1, accuracy: total ? (tp + tn) / total : null };
}

/** Duplicate as a yes / no call: only Yes is a duplicate, on either side; Partial counts as
 * No (2026-11-16, user: Duplicate accuracy shows only the Yes ones, not Partial). */
export function duplicateScores(counts: Record<string, number>): BinaryScores & { tp: number; fp: number; fn: number; tn: number } {
  let tp = 0, fp = 0, fn = 0, tn = 0;
  for (const [key, n] of Object.entries(counts)) {
    const [truth, algo] = key.split("|");
    const t = truth === "yes";
    const a = algo === "yes";
    if (t && a) tp += n;
    else if (a) fp += n;
    else if (t) fn += n;
    else tn += n;
  }
  return { ...binaryScores(tp, fp, fn, tn), tp, fp, fn, tn };
}

export function sumExtras(rows: ExtraCounts[]): ExtraCounts {
  const total = emptyExtra();
  for (const row of rows) {
    total.visibility.match += row.visibility.match;
    total.visibility.scored += row.visibility.scored;
    total.visibility.na += row.visibility.na;
    total.invoice.both += row.invoice.both;
    total.invoice.gtOnly += row.invoice.gtOnly;
    total.invoice.algoOnly += row.invoice.algoOnly;
    total.invoice.neither += row.invoice.neither ?? 0;
    for (const [key, n] of Object.entries(row.duplicate ?? {})) {
      total.duplicate[key] = (total.duplicate[key] ?? 0) + n;
    }
  }
  return total;
}

/** One page's verdict per metric (null = not scored) and its overall: Match when all seven
 * streams match, else No Match (``matches`` of seven). */
/** A page's DOS From / To / Year verdicts, scored as the DOS metric scores the page (2026-12-30). */
export type DosSides = { from: Verdict; to: Verdict; year: Verdict };

export type PageAccuracy = {
  pageNumber: number;
  fileName: string;
  scores: Record<MetricId, Verdict | null>;
  overall: Verdict | null;
  matches: number | null;
  /** The values each metric compared, ground truth and pipeline, for the download's "with
   * values" option (2026-11-16, user). */
  values?: Record<string, string>;
  dosSides?: DosSides | null;
  /** The page's confidence level and each metric's confidence (2026-11-19, user; download). */
  confidence?: PageConfidence;
  /** Every feature's confidence, Blank / Junk pages included (Confidence Analysis). */
  features?: Record<string, number>;
  /** Blank / Junk as each side calls it (Yes = blank or junk), for its F1 by confidence (2026-12-15, user). */
  blankJunkCall?: { expected: boolean; predicted: boolean } | null;
  /** The page classifier's model / keyword agreement tier (A-E), for the Agreement view. */
  tier?: string | null;
  /** A critical page (CRITICAL_PAGE_TYPES, its Final page type; 2026-11-23, user). */
  critical?: boolean;
  /** A Junk page: weighs 0.5 in the chart's confidence (2026-12-30, user). */
  junk?: boolean;
  /** 2026-12-17 (user): Service Window -- each side's call on a note / lab page: in / out of the chart's service
   * window, or no date; null when that side does not call the page one (or the chart has no window). 2026-12-18:
   * ``family`` = the algorithm's page type, ``gtDated`` / ``algoDated`` = the page carries a date of its own. */
  service?: ServiceWindowCall;
  /** 2026-12-19 (user: "Invoice and Duplicate by confidence ... sequencing accuracy by confidence"), for the
   * Confidence Analysis: each side's call and the pipeline's confidence in it. Invoice: the Final page type's
   * confidence; Duplicate: duplicate_confidence, only on pages with a ground-truth Is Duplicate (Yes only, Partial
   * = No); Sequence: v9's page confidence (none on J pages / scan order). */
  invoiceCall?: PageCall | null;
  duplicateCall?: PageCall | null;
  sequenceCall?: { gtJunk: boolean; algoJunk: boolean; match: boolean | null; confidence: number | null } | null;
};

export type PageCall = { expected: boolean; predicted: boolean; confidence: number | null };

export type ServiceCall = "in" | "out" | "none";

/** A date as YYYY-MM-DD from YYYY-MM-DD or M/D/YYYY (else ""). */
export function isoDate(value: string | null | undefined): string {
  const t = (value ?? "").trim();
  let m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(t);
  if (m) return `${m[1]}-${m[2].padStart(2, "0")}-${m[3].padStart(2, "0")}`;
  m = /^(\d{1,2})\/(\d{1,2})\/(\d{2,4})/.exec(t);
  if (m) return `${m[3].length === 2 ? `20${m[3]}` : m[3]}-${m[1].padStart(2, "0")}-${m[2].padStart(2, "0")}`;
  return "";
}

export type ServiceWindowCall = { gt: ServiceCall | null; algo: ServiceCall | null; family: string; gtDated: boolean; algoDated: boolean };

/** 2026-12-18 (user): the page types the Service Window reads, in the report's order. */
export const SERVICE_FAMILIES = ["Progress Note", "Operative Note", "Procedure Note", "Discharge Summary", "Clinical Summary", "Lab Report"];
const SERVICE_FAMILY_KEYS = new Map(SERVICE_FAMILIES.map((f) => [f.toLowerCase(), f]));
const LAB_FAMILY = "Lab Report";

/** 2026-12-17 (user: "service year ... consider only progress note ... continue logic will apply"): on the
 * algorithm's note pages, each side's Service Window call -- the algorithm's DOS and the ground truth's DOS.
 * 2026-12-18 (user: "For ones with Encounter those dates - use entire encounter date and check across both. For
 * stand alone lab reports - match on lab reports"): a page of an encounter (a continuity document holding a
 * non-lab note page) takes the encounter's date -- the first date on its note pages -- on both sides; a lab page
 * in no such encounter takes its own date, else the first date of its lab document. In = inside the manifest's
 * service window. */
function serviceCalls(pages: ImagingPageResult[], from: string, to: string): Map<number, ServiceWindowCall> {
  const sides = pages.map((page) => {
    const gt = page.groundTruth;
    // 2026-12-17 (user: "Take algos progress Notes and then compare"): the algorithm's pages, the ground truth's date on them.
    const family = SERVICE_FAMILY_KEYS.get(splitPageType(text(page.finalPageType) || text(page.pageType)).family?.trim().toLowerCase() ?? "") ?? "";
    const gtOn = !!family && hasGroundTruth(gt);
    const algoDate = finalNotFound(page) ? "" : isoDate(pipelineDate(page.finalDosFrom) || pipelineDate(page.dosFrom));
    return { page, family, gtOn, gtDate: gtOn ? isoDate(gt?.dosFrom) : "", algoDate: family ? algoDate : "" };
  });
  type DocDates = { note: boolean; gtNote: string; algoNote: string; gtLab: string; algoLab: string };
  const docs = new Map<number, DocDates>();
  for (const side of [...sides].sort((a, b) => a.page.pageNumber - b.page.pageNumber)) {
    const doc = side.page.documentSeq;
    if (doc == null || !side.family) continue;
    const d = docs.get(doc) ?? { note: false, gtNote: "", algoNote: "", gtLab: "", algoLab: "" };
    if (side.family === LAB_FAMILY) {
      d.gtLab ||= side.gtDate;
      d.algoLab ||= side.algoDate;
    } else {
      d.note = true;
      d.gtNote ||= side.gtDate;
      d.algoNote ||= side.algoDate;
    }
    docs.set(doc, d);
  }
  const call = (date: string): ServiceCall => (!date ? "none" : date >= from && date <= to ? "in" : "out");
  const out = new Map<number, ServiceWindowCall>();
  for (const side of sides) {
    if (!side.family) continue;
    const d = side.page.documentSeq != null ? docs.get(side.page.documentSeq) : undefined;
    const inEncounter = !!d?.note;
    const gtDate = inEncounter ? d!.gtNote || side.gtDate : side.gtDate || d?.gtLab || "";
    const algoDate = inEncounter ? d!.algoNote || side.algoDate : side.algoDate || d?.algoLab || "";
    out.set(side.page.pageNumber, {
      gt: side.gtOn ? call(gtDate) : null, algo: call(algoDate), family: side.family,
      gtDated: !!side.gtDate, algoDated: !!side.algoDate,
    });
  }
  return out;
}

/** The value columns of the page-level download, in order: [name, ground truth, pipeline
 * (Final), pipeline Extracted when the score also takes it]. Member is Yes / No / Not Found
 * on both sides (the member's own name / DOB found or not), never the name or DOB itself. */
const VALUE_COLUMNS: { name: string; extracted?: boolean }[] = [
  { name: "Member Name" },
  { name: "Member DOB" },
  { name: "DOS From", extracted: true },
  { name: "DOS To", extracted: true },
  { name: "Blank/Junk" },
  { name: "Duplicate" },
  { name: "Invoice" },
  { name: "Page Type", extracted: true },
  { name: "Page Subtype", extracted: true },
  { name: "Codability", extracted: true },
  { name: "Provider Signature" },
  { name: "Provider Credentials" },
  { name: "Orientation" },
  { name: "Readable" },
];

const MEMBER_SIDE_TEXT: Record<MemberSide, string> = {
  yes: "Yes", no: "No (another person)", not_found: "Not Found", skipped: "Skipped",
};

function pageValues(
  raw: ImagingPageResult,
  manifest?: ImagingManifestDetails | null,
): Record<string, string> {
  const gt = raw.groundTruth;
  const nameIsMember = (!manifest?.member || nameMatchesManifest(raw.memberName, manifest.member))
    && !memberNameConflict(raw, manifest);
  const dobIsMember = !manifest?.dob || dobMatchesManifest(raw.memberDob, manifest.dob);
  const gtMember = (value: string | null | undefined) => {
    const side = memberTruth(value);
    return side ? MEMBER_SIDE_TEXT[side] : text(value);
  };
  const finalType = splitPageType(text(raw.finalPageType) || text(raw.pageType));
  const ownType = splitPageType(raw.pageType);
  const gtDup = gtDuplicate(gt?.isDuplicate);
  const algoDup = algoDuplicate(raw);
  const turns = orientationTurns(raw);
  const out: Record<string, string> = {
    "GT_Member Name": gtMember(gt?.memberName),
    // 2026-12-14 (user: "No (Multiple Patients)"): the member and another patient on the page.
    "Algo_Member Name": memberNameConflict(raw, manifest)
      ? "No (Multiple Patients)" : MEMBER_SIDE_TEXT[memberPipeline(raw.memberName, nameIsMember)],
    "GT_Member DOB": gtMember(gt?.memberDob),
    "Algo_Member DOB": MEMBER_SIDE_TEXT[memberPipeline(raw.memberDob, dobIsMember)],
    "GT_DOS From": text(gt?.dosFrom),
    "Algo_DOS From": finalNotFound(raw) ? "" : pipelineDate(raw.finalDosFrom) || pipelineDate(raw.dosFrom),
    "Algo_Extracted DOS From": pipelineDate(raw.dosFrom),
    "GT_DOS To": text(gt?.dosTo),
    "Algo_DOS To": finalNotFound(raw) ? "" : pipelineDate(raw.finalDosTo) || pipelineDate(raw.dosTo),
    "Algo_Extracted DOS To": pipelineDate(raw.dosTo),
    "GT_Blank/Junk": gt ? blankJunkTruth(gt) ?? "" : "",
    "Algo_Blank/Junk": text(raw.blankOrJunk),
    "GT_Duplicate": gtDup ? gtDup[0].toUpperCase() + gtDup.slice(1) : "",
    "Algo_Duplicate": algoDup[0].toUpperCase() + algoDup.slice(1),
    "GT_Invoice": gt ? (gtInvoice(raw) ? "Yes" : "No") : "",
    "Algo_Invoice": algoInvoice(raw) ? "Yes" : "No",
    "GT_Page Type": text(gt ? gtPageTypeLabel(gt) : null),
    "Algo_Page Type": text(finalType.family),
    "Algo_Extracted Page Type": text(ownType.family),
    "GT_Page Subtype": text(gt?.pageSubtype),
    "Algo_Page Subtype": text(finalType.subtype),
    "Algo_Extracted Page Subtype": text(ownType.subtype),
    "GT_Codability": text(gt?.codeable),
    "Algo_Codability": text(raw.finalCodeable) || text(raw.isCodeable),
    "Algo_Extracted Codability": text(raw.isCodeable),
    "GT_Provider Signature": gtSignature(gt) ?? "",
    "Algo_Provider Signature": yesNo(raw.providerSignature) === "yes" ? "Yes" : yesNo(raw.providerSignature) === "no" ? "No" : "",
    "GT_Provider Credentials": text(gtCredentials(gt)),
    "Algo_Provider Credentials": text(raw.providerCredentials),
    "GT_Orientation": `${turns.expected}`,
    "Algo_Orientation": `${turns.read}`,
    "GT_Readable": readableText(readabilityTruth(raw)),
    "Algo_Readable": readableText(readabilityAlgo(raw)),
  };
  return out;
}

/** The value headers, in VALUE_COLUMNS order. */
function valueHeaders(): string[] {
  return VALUE_COLUMNS.flatMap(({ name, extracted }) =>
    [`GT_${name}`, `Algo_${name}`, ...(extracted ? [`Algo_Extracted ${name}`] : [])]);
}

const EMPTY_SECTIONS: ImagingSectionsProcessed = {
  member: false,
  dos: false,
  hw: false,
  quality: false,
  rotation: false,
  junk: false,
  codeable: false,
  encounter: false,
  sequencing: false,
  verification: false,
};

function emptyTally(): Tally {
  return { yes: 0, no: 0, maybe: 0, scored: 0, na: 0 };
}

export function emptyRates(): ClassRates {
  return { tp: 0, fp: 0, fn: 0, tn: 0 };
}

export function addRates(rates: ClassRates, expected: boolean, predicted: boolean): void {
  if (expected && predicted) rates.tp += 1;
  else if (expected) rates.fn += 1;
  else if (predicted) rates.fp += 1;
  else rates.tn += 1;
}

/** 0..359 from "270", "270°" or "-90"; null when it is not a number. */
function quarterTurn(value: string | number | null | undefined): number | null {
  const n = typeof value === "number" ? value : Number(String(value ?? "").trim().replace(/°$/, ""));
  if (!Number.isFinite(n)) return null;
  return ((Math.round(n) % 360) + 360) % 360;
}

/** The ground truth's and the pipeline's text orientation, in degrees. A ground truth of
 * NA / blank (Not Found) is upright, 0°; so is a page with no stored angle. */
function orientationTurns(page: ImagingPageResult): { expected: number; actual: number; read: number } {
  const label = page.groundTruth?.rotation;
  const expected = noValue(label) ? 0 : quarterTurn(label) ?? 0;
  const actual = quarterTurn(page.orientationAngle) ?? 0;
  // 2026-12-23 (user: "Rotation 90 and 270 show as Match as users are getting confused while marking"): a page
  // turned sideways matches either way round.
  // ``read``: the pipeline's own angle, for display (Algo_Orientation).
  return { expected, actual: sideways(expected) && sideways(actual) ? expected : actual, read: actual };
}

/** 90 or 270 degrees: a sideways page (2026-12-23, user: the two count as one). */
export function sideways(turn: number): boolean {
  return turn === 90 || turn === 270;
}

/** Readability (2026-11-30, user): the ground truth's Is Readable? (stored as is_visible): Yes / No;
 * Not Applicable, a blank page or no label -> null (not scored). */
export function readabilityTruth(page: ImagingPageResult): "yes" | "no" | null {
  const gt = page.groundTruth;
  if (!gt) return null;
  if ((blankJunkTruth(gt) ?? "").toLowerCase().startsWith("yes (blank")) return null;
  const t = text(gt.isVisible).toLowerCase();
  if (!t || /not\s*applicable|^n\/?a$/.test(t)) return null;
  if (/^(no|n|false|0)\b|not\s*(visible|readable)|non[-\s]?visible|unreadable/.test(t)) return "no";
  if (/^(yes|y|true|1)\b|visible|readable/.test(t)) return "yes";
  return null;
}

/** The pipeline's Is Readable?: its readability (older runs: stage 1's visibility); a blank page
 * (Blank / Junk "Yes (Blank)", or rule R0) is Not Applicable -> null. */
export function readabilityAlgo(page: ImagingPageResult): "yes" | "no" | null {
  if ((page.blankOrJunk ?? "").trim().toLowerCase().startsWith("yes (blank")) return null;
  if (page.readabilityRule === "R0") return null;
  const value = page.isReadable ?? page.isVisible;
  return value === true ? "yes" : value === false ? "no" : null;
}

function readableText(value: "yes" | "no" | null): string {
  return value === "yes" ? "Yes" : value === "no" ? "No" : "Not Applicable";
}

/** Class 1 = a page that is not readable: not readable on both sides = TP, ground truth readable
 * but the pipeline says not = FP, and so on. Pages not scored are left out. */
function addReadabilityRates(rates: ClassRates, page: ImagingPageResult): void {
  const expected = readabilityTruth(page);
  const predicted = readabilityAlgo(page);
  if (expected == null || predicted == null) return;
  addRates(rates, expected === "no", predicted === "no");
}

/** Class 1 = a rotated page (not 0°). Rotated in the ground truth and found at
 * the same angle = TP; reported upright = FN; another angle = FP + FN (a wrong
 * call that also misses the page). Upright in the ground truth but turned = FP.
 * Upright on both sides = TN. */
function addOrientationRates(rates: ClassRates, page: ImagingPageResult): void {
  const { expected: expectedTurn, actual: actualTurn } = orientationTurns(page);
  if (expectedTurn === 0) {
    if (actualTurn === 0) rates.tn += 1;
    else rates.fp += 1;
  } else if (actualTurn === expectedTurn) {
    rates.tp += 1;
  } else if (actualTurn === 0) {
    rates.fn += 1;
  } else {
    rates.fp += 1;
    rates.fn += 1;
  }
}

/** Blank / junk as Yes / No: blank vs junk and the junk sub-type do not count.
 * A page the pipeline has not judged yet is left out. */
function blankJunkCall(bits: GtBit[]): { expected: boolean; predicted: boolean } | null {
  if (!labeled(bits) || bits[0].mark === "unknown") return null;
  const expected = bits[0].label.trim().toLowerCase().startsWith("yes");
  // Blank against Junk is a match (both Yes).
  const right = bits[0].mark === "match";
  return { expected, predicted: right ? expected : !expected };
}

/** A pipeline value that says "nothing found". */
const NOT_FOUND_VALUES = new Set(["", "na", "n/a", "not found", "not available", "none"]);

function found(value: string | null | undefined): boolean {
  return !NOT_FOUND_VALUES.has(text(value).toLowerCase());
}

/** Name and DOB on every page: [Name, DOB] as the ground truth has them (Yes is Yes; No,
 * NA, blank or anything else is No) and as the pipeline found them (extracted or not). */
/** Yes / No / Not Found, as Page Details' Member Name and DOB take them (2026-10-28,
 * user): Yes = the member's, No = one is there but not the member's, Not Found = none. */
export type MemberSide = "yes" | "no" | "not_found" | "skipped";

export function memberTruth(value: string | null | undefined): MemberSide | null {
  const folded = text(value).toLowerCase();
  if (folded === "not found") return "not_found";
  if (folded === "skipped") return "skipped";
  const side = yesNo(value);
  return side === "yes" ? "yes" : side === "no" ? "no" : null;
}

/** The pipeline's side: its value is the manifest member's (Yes), someone else's (No), or
 * there is none (Not Found). ``matches`` says whether the value is the member's. */
export function memberPipeline(value: string | null | undefined, matches: boolean, skipped = false): MemberSide {
  // A blank / junk page with nothing read: Skipped, as its label says (2026-10-28 / 11-04).
  if (skipped) return "skipped";
  if (!found(value)) return "not_found";
  return matches ? "yes" : "no";
}

function memberCall(
  page: ImagingPageResult,
  manifest?: ImagingManifestDetails | null,
): MemberCall {
  const gt = page.groundTruth;
  const nameIsMember = (!manifest?.member || nameMatchesManifest(page.memberName, manifest.member))
    && !memberNameConflict(page, manifest);
  const dobIsMember = !manifest?.dob || dobMatchesManifest(page.memberDob, manifest.dob);
  // 2026-11-14 (user): a Skipped member label is Not Found, and Not Found = Not Found is a match that
  // counts. 2026-12-25 (user: "This shouldn't be a no match.. add in not scored"): a blank label is not
  // scored (as Page Details and the Excel compare leave it). A page with no ground truth row is not scored.
  const side = (value: string | null | undefined): MemberSide | null => {
    if (!gt) return null;
    const t = memberTruth(value);
    return t === "skipped" ? "not_found" : t;
  };
  const truth = [side(gt?.memberName), side(gt?.memberDob)];
  // 2026-11-29 (user): not scored only on a page both sides call Blank / Junk.
  if (gt && notScoredForPeople(page)) {
    return { expected: [false, false], predicted: [false, false], verdict: null, excluded: true, cells: [] };
  }
  // Nothing read on a page the pipeline skipped is Not Found.
  const piped = [
    memberPipeline(page.memberName, nameIsMember, false),
    memberPipeline(page.memberDob, dobIsMember, false),
  ];
  // Each labelled field must agree; an unlabelled one is not scored; none labelled, no score.
  const labelled = truth.map((side, index) => [side, piped[index]] as const).filter(([side]) => side != null);
  return {
    expected: [truth[0] === "yes", truth[1] === "yes"],
    predicted: [piped[0] === "yes", piped[1] === "yes"],
    verdict: labelled.length === 0 ? null : labelled.every(([side, pipe]) => side === pipe) ? "yes" : "no",
    excluded: false,
    // The Stats matrix (2026-11-14, user): ground truth x pipeline per field, labelled only.
    cells: [
      ...(["name", "dob"] as const).flatMap((field, index) =>
        truth[index] == null ? [] : [`${field}|${truth[index]}|${piped[index]}`]),
      // Both (2026-11-14, user): how many of Name and DOB match (2 / 1 / 0), when both are labelled.
      ...(truth[0] != null && truth[1] != null
        ? [`both|${(truth[0] === piped[0] ? 1 : 0) + (truth[1] === piped[1] ? 1 : 0)}`]
        : []),
    ],
  };
}

type MemberCall = {
  expected: [boolean, boolean];
  predicted: [boolean, boolean];
  verdict: Verdict | null;
  /** Both the ground truth and the pipeline call the page Blank / Junk: not scored. */
  excluded: boolean;
  /** "name|yes|not_found" ...: one per labelled field. */
  cells: string[];
};

/** Member Stats: raw counts per "field|ground truth|pipeline", and pages left out because
 * both call them Blank / Junk. */
export type MemberMatrix = { cells: Record<string, number>; excluded: number };

export function sumMemberMatrix(rows: (MemberMatrix | undefined)[]): MemberMatrix {
  const out: MemberMatrix = { cells: {}, excluded: 0 };
  for (const row of rows) {
    if (!row) continue;
    out.excluded += row.excluded;
    for (const [key, n] of Object.entries(row.cells)) out.cells[key] = (out.cells[key] ?? 0) + n;
  }
  return out;
}

function add(tally: Tally, verdict: Verdict | null) {
  if (!verdict) return;
  tally[verdict] += 1;
  tally.scored += 1;
}

/** Accuracy score = (Match + PARTIAL_WEIGHT × Partial) / (Match + Partial + No Match); Overall
 * counts full matches only: Match / (Match + Partial + No Match). */
export const PARTIAL_WEIGHT = 1;

export function accuracyPercent(tally: Tally): number | null {
  if (tally.scored === 0) return null;
  // 2026-12-14 (user: "Partial Match count as full match for now in %"): a Partial counts 1 (was 0.5).
  const partialWeight = tally.fullOnly ? 0 : PARTIAL_WEIGHT;
  return Math.round((100 * (tally.yes + partialWeight * tally.maybe)) / tally.scored);
}

function matched(bits: GtBit[]): boolean {
  return bits.some((bit) => bit.mark === "match");
}

function partial(bits: GtBit[]): boolean {
  return bits.some((bit) => bit.mark === "partial");
}

function labeled(bits: GtBit[]): boolean {
  return bits.length > 0;
}

function grade(bits: GtBit[]): Verdict {
  if (matched(bits)) return "yes";
  if (partial(bits)) return "maybe";
  return "no";
}

function text(value: string | null | undefined): string {
  return (value ?? "").trim();
}

/** A pipeline DOS, "" for none. The continuity stage writes DOS_DEFAULT_DATE
 * (2222-02-02) as the Final DOS of a page with no date: that is no date. */
/** The Final DOS is Not Found (imaging_final stored none). */
function finalNotFound(page: ImagingPageResult): boolean {
  return text(page.finalDosFrom).toLowerCase() === "not found";
}

function pipelineDate(value: string | null | undefined): string {
  const date = text(value);
  // 2026-12-01 (user): no 2222-02-22 either -- an older run's non-visit placeholder is no date, so
  // the page's own date (or none) is its Final DOS.
  return date.startsWith(DEFAULT_DOS) || date.startsWith(NON_VISIT_DOS) ? "" : date;
}

/** Each labelled date (From, To) must match exactly. A date that only shares
 * its year or month is wrong: the 0.5 is kept for "matches the Extracted DOS". */
function dosVerdict(bits: { dosFrom: GtBit[]; dosTo: GtBit[] }): Verdict | null {
  const grades = [bits.dosFrom, bits.dosTo].filter(labeled).map(grade);
  if (grades.length === 0) return null;
  return grades.every((item) => item === "yes") ? "yes" : "no";
}

/** Page type: the Final or the Extracted value matching is a full match (1), a
 * partial on either is Partial (0.5), neither is No Match (0). */
function finalOrExtracted(final: Verdict | null, extracted: Verdict | null): Verdict | null {
  if (scoreFinalOnly()) return final;
  if (scoreExtractedOnly()) return extracted;
  if (final === null && extracted === null) return null;
  if (final === "yes" || extracted === "yes") return "yes";
  if (final === "maybe" || extracted === "maybe") return "maybe";
  return "no";
}

/** Match when the Final or the Extracted value matches, else No Match: no Partial. */
function finalOrExtractedMatch(final: Verdict | null, extracted: Verdict | null): Verdict | null {
  if (scoreFinalOnly()) return final === null ? null : final === "yes" ? "yes" : "no";
  if (scoreExtractedOnly()) return extracted === null ? null : extracted === "yes" ? "yes" : "no";
  if (final === null && extracted === null) return null;
  return final === "yes" || extracted === "yes" ? "yes" : "no";
}

function pageScores(
  page: ImagingPageResult,
  sections: ImagingSectionsProcessed,
  manifest?: ImagingManifestDetails | null,
  read: ImagingPageResult = page,
): {
  scores: Record<MetricId, Verdict | null>;
  blankJunk: ReturnType<typeof blankJunkCall>;
  rotation: GtBit[];
  /** The metrics a page is held to. */
  applicable: typeof METRICS;
  member: ReturnType<typeof memberCall>;
  dos: PresenceCall | null;
  dosCells: string[];
  dosSides: DosSides | null;
  invoiceCall: { expected: boolean; predicted: boolean } | null;
  dupCell: string | null;
  dupCall: { expected: boolean; predicted: boolean } | null;
  codableCell: string | null;
  signature: SignatureCall | null;
  /** Metrics only the Extracted value matched (the Final did not): their confidence is the
   * Extracted value's (2026-12-03, user). */
  extractedOnly: string[];
} {
  const parts = splitPageType(page.pageType);
  const input = {
    gt: page.groundTruth,
    memberName: page.memberName,
    memberDob: page.memberDob,
    memberId: page.memberId,
    memberKnown: sections.member,
    orientationAngle: page.orientationAngle,
    rotationKnown: sections.rotation,
    dosFrom: pipelineDate(page.dosFrom) || null,
    dosTo: pipelineDate(page.dosTo) || null,
    dosKnown: sections.dos,
    blankOrJunk: page.blankOrJunk,
    isDuplicate: page.isDuplicate,
    // 2027-01-01 (user: "member scored only on 1"): a page whose Final row carries a blank / junk value or a page type
    // is known even when the stage tables hold no rows for the chart (a run cut short after Final was written).
    junkKnown: Boolean(sections.junk) || String(page.blankOrJunk ?? "").trim() !== "",
    pageType: parts.family,
    pageSubtype: parts.subtype,
    pageTypeKnown: Boolean(sections.junk || sections.codeable) || String(page.pageType ?? "").trim() !== "",
    pageTypeSemantic: page.pageTypeSemantic,
    pageSpecialty: page.specialty,
    isCodeable: page.isCodeable,
    codeableKnown:
      Boolean(sections.codeable) ||
      (page.isCodeable != null && String(page.isCodeable).trim() !== ""),
    actualSequence: page.actualSequence,
    sequenceKnown: Boolean(sections.sequencing),
  };
  const bits = groundTruthBits(input);
  // Final (imaging_final, after continuity) where the run has one; a field the
  // Final stage left empty is the Extracted value, so it scores in full.
  const finalType = text(page.finalPageType) || text(page.pageType);
  const finalParts = splitPageType(finalType);
  // 2026-12-04 (user): a Final DOS of Not Found (imaging_final stored none) is no date, not the
  // Extracted one.
  const finalNone = finalNotFound(page);
  const finalFrom = finalNone ? "" : pipelineDate(page.finalDosFrom) || pipelineDate(page.dosFrom);
  const finalTo = finalNone
    ? ""
    : pipelineDate(page.finalDosTo) ||
      (pipelineDate(page.finalDosFrom) ? pipelineDate(page.finalDosFrom) : pipelineDate(page.dosTo));
  const finalBits = groundTruthBits({
    ...input,
    pageType: finalParts.family,
    pageSubtype: finalParts.subtype,
    pageTypeSemantic: finalType === text(page.pageType) ? page.pageTypeSemantic : null,
    pageSpecialty: page.finalSpecialty ?? page.specialty,
    isCodeable: text(page.finalCodeable) || page.isCodeable,
    dosFrom: finalFrom || null,
    dosTo: finalTo || null,
  });

  // Name and DOB on every page: the ground truth's Yes is Yes, anything else (No, NA,
  // blank) is No; the pipeline's is whether it extracted one. Both right = Match, else
  // No Match. Member ID has no ground truth.
  // Against the page as read (its own name / DOB), not the manifest-filtered copy.
  const memberCalls = memberCall(read, manifest);
  const member: Verdict | null = memberCalls.verdict;
  const blankJunkCalls = blankJunkCall(bits.blankJunk);

  const truth = page.groundTruth ? blankJunkTruth(page.groundTruth) : null;
  const blankOrJunk = (truth ?? "").toLowerCase().startsWith("yes");
  // A duplicate carries its original's values (withDuplicateValues) and is scored on
  // them: only true blank / junk pages have no content (2026-10-26, user).
  const pipelineBlankJunk =
    page.isDuplicate !== true && (page.blankOrJunk ?? "").trim().toLowerCase().startsWith("yes");

  // DOS on every page, Match or No Match. A page the ground truth calls blank / junk has no
  // date (Not Found). A labelled date matches when the Final or the Extracted DOS equals it
  // (From and To). No date in the ground truth matches when the Extracted or the Final DOS is
  // empty (either side matching is a Match).
  // The 2222-02-02 placeholder is no date.
  // A non-visit document's 2222-02-22 matches a labelled 2222-02-22 (or the page's own date
  // does); against no labelled date it is no date either (2026-10-27, user).
  const pipelineDated = Boolean(finalFrom || finalTo) && !finalFrom.startsWith(NON_VISIT_DOS);
  const extractedDated = Boolean(pipelineDate(page.dosFrom) || pipelineDate(page.dosTo));
  const gtDated = !blankOrJunk && (!noValue(page.groundTruth?.dosFrom) || !noValue(page.groundTruth?.dosTo));
  const finalOnly = scoreFinalOnly();
  // 2026-11-30 (user): Only E -- the Extracted DOS alone.
  const extractedOnly = scoreExtractedOnly();
  const dosCall: PresenceCall = extractedOnly
    ? gtDated
      ? { expected: true, predicted: extractedDated, verdict: dosVerdict(bits) === "yes" ? "yes" : "no" }
      : { expected: false, predicted: extractedDated, verdict: extractedDated ? "no" : "yes" }
    : finalOnly
    ? gtDated
      ? {
          expected: true,
          predicted: pipelineDated || (finalFrom.startsWith(NON_VISIT_DOS) && extractedDated),
          // A non-visit Final shows the page's own date first, "(P: 2222-02-22)" after: either matches.
          verdict:
            dosVerdict(finalBits) === "yes" || (finalFrom.startsWith(NON_VISIT_DOS) && dosVerdict(bits) === "yes")
              ? "yes"
              : "no",
        }
      : { expected: false, predicted: pipelineDated, verdict: pipelineDated ? "no" : "yes" }
    : gtDated
    ? {
        expected: true,
        predicted: pipelineDated || extractedDated,
        verdict: dosVerdict(finalBits) === "yes" || dosVerdict(bits) === "yes" ? "yes" : "no",
      }
    : // Either undated (Final or Extracted) is a Match.
      { expected: false, predicted: extractedDated && pipelineDated, verdict: extractedDated && pipelineDated ? "no" : "yes" };
  // 2026-11-14 (user): DOS is not scored on a Blank / Junk page (either side), as the page
  // view shows no mark there.
  // 2026-11-29 (user): as Member and Provider -- not scored only where both sides say Blank / Junk.
  // 2026-12-14 (user): DOS is not scored when either side calls the page Blank / Junk (Page Details shows no mark
  // there). A ground truth with no date is Not Found ("Ground truth has no date is Not Found"): scored -- no
  // pipeline date a Match, a date a No Match.
  const dosSkipped = Boolean(page.groundTruth) && (blankOrJunk || pipelineBlankJunk);
  // 2026-12-01 (user): a ground truth of 2222-02-22 (a non-visit page, entered before) matches
  // whatever the page shows, its own date or none.
  const gtNonVisit = [page.groundTruth?.dosFrom, page.groundTruth?.dosTo].some((v) => text(v).startsWith(NON_VISIT_DOS));
  const dos = dosSkipped ? null : gtNonVisit ? "yes" : dosCall.verdict;
  // Duplicate (2026-11-14, user): Yes and Partial are both a duplicate.
  // 2026-12-21 (user: "Blank Junk pages dont consider for duplicate ... in calculation"; "both sides agree"): a page both sides call
  // Blank / Junk is not scored for Duplicate -- both sides ("I mean both sides agree ones").
  const dupTruth = blankOrJunk && pipelineBlankJunk ? null : gtDuplicate(page.groundTruth?.isDuplicate);
  const dupAlgo = algoDuplicate(page);
  // DOS Stats (2026-11-14, user): each labelled field (From / To) as Match (the Final or the
  // Extracted date equals it), No Match (another date), Not Found (no date); and per page with
  // both labelled, how many of the two match.
  // Not Found = Not Found is a match, as for Member (2026-11-14, user): a field with no label
  // and no pipeline date matches. A field with no label but a pipeline date is left out when
  // the other field is labelled (a From-only label does not make a To wrong); on a page with no
  // label at all it is No Match.
  const dosCells: string[] = [];
  if (!dosSkipped && page.groundTruth) {
    const fields = [
      ["from", bits.dosFrom, finalBits.dosFrom, finalFrom, pipelineDate(page.dosFrom)],
      ["to", bits.dosTo, finalBits.dosTo, finalTo, pipelineDate(page.dosTo)],
    ] as const;
    let counted = 0;
    let matches = 0;
    for (const [field, own, fin, finalDate, ownDate] of fields) {
      const found = finalOnly ? Boolean(finalDate) : extractedOnly ? Boolean(ownDate) : Boolean(finalDate || ownDate);
      const labelled = labeled(own) || labeled(fin);
      let cell: string | null;
      if (labelled) {
        const matched = !extractedOnly && labeled(fin) && grade(fin) === "yes"
          ? true
          : !finalOnly && labeled(own) && grade(own) === "yes";
        cell = matched ? "match" : "no_match";
      } else if (!found) {
        cell = "match";
      } else {
        cell = gtDated ? null : "no_match";
      }
      if (cell == null) continue;
      counted += 1;
      if (cell === "match") matches += 1;
      dosCells.push(`${field}|${cell}`);
    }
    if (counted === 2) dosCells.push(`both|${matches}`);
    // The page as a whole for the Yes view (2026-11-14, user): Yes = a date on at least one
    // side; both Not Found is left out. Counted once per page (a wrong date is not FP + FN).
    const gtHas = dosCall.expected;
    const pipeHas = dosCall.predicted;
    dosCells.push(`page|${gtHas && pipeHas ? (dosCall.verdict === "yes" ? "match" : "wrong") : gtHas ? "gt_only" : pipeHas ? "pipe_only" : "none"}`);
  }

  // 2026-12-30 (user: "Something is off with DOS accuracy in the confidence report"): DOS From / To / Year by the
  // DOS metric's own rule -- a side the ground truth left empty is not graded, the Final / Extracted view is
  // honoured -- so neither side nor the year can score below DOS itself.
  const dosSides = ((): DosSides | null => {
    if (dosSkipped || dos == null) return null;
    if (gtNonVisit || !gtDated) return { from: dos, to: dos, year: dos };
    const side = (own: GtBit[], fin: GtBit[]): Verdict => {
      if (!labeled(own) && !labeled(fin)) return "yes";
      const finalYes = labeled(fin) && grade(fin) === "yes";
      const ownYes = labeled(own) && grade(own) === "yes";
      return (extractedOnly ? ownYes : finalOnly ? finalYes : finalYes || ownYes) ? "yes" : "no";
    };
    const yearIn = (value: string | null | undefined) => /\b((?:19|20)\d{2})\b/.exec(text(value))?.[1] ?? "";
    const gtYear = [...bits.dosFrom, ...bits.dosTo].map((b) => yearIn(b.label)).find(Boolean) ?? "";
    const ownDates = [pipelineDate(page.dosFrom), pipelineDate(page.dosTo)];
    const algoDates = extractedOnly ? ownDates : finalOnly ? [finalFrom, finalTo] : [finalFrom, finalTo, ...ownDates];
    const year: Verdict = !gtYear ? dos : algoDates.some((d) => yearIn(d) === gtYear) ? "yes" : "no";
    return { from: side(bits.dosFrom, finalBits.dosFrom), to: side(bits.dosTo, finalBits.dosTo), year };
  })();

  const single = (field: GtBit[]): Verdict | null => (labeled(field) ? grade(field) : null);

  // Page type on every labelled page. Blank / junk is a type of its own (Blank/Junk) on
  // both sides.
  const pageTypeLabelled = labeled(bits.pageType) || labeled(finalBits.pageType);
  const typeOut = pageTypeOut(page);

  // Codability on every labelled page. A page the pipeline called blank / junk carries no
  // codability: it is Non-Codable.
  // 2026-11-14 (user): a Blank / Junk page is Non-Codable on either side -- the pipeline's
  // whatever value it carries, the ground truth's when its Codable label is empty -- so a page
  // both call Blank / Junk matches; one only one side calls Blank / Junk is compared as usual.
  // 2026-12-02 (user): Blank / Junk on one side only: both sides' own values are compared; the
  // Non-Codable default applies to a side with no value of its own.
  const gtForCodable =
    page.groundTruth && blankOrJunk && noValue(page.groundTruth.codeable)
      ? { ...page.groundTruth, codeable: "Non-Codable" }
      : page.groundTruth;
  // 2026-11-30 (user): plainly -- pipeline Codable vs ground truth Codable = Match; pipeline Discharge
  // vs ground truth Codable = Match; pipeline Non-Codable vs ground truth Non-Codable = Match;
  // anything else = No Match (a ground-truth Discharge too). An unlabelled page is not scored; the
  // better of Final and Extracted counts (Final only when the view scores Final only).
  const codableSide = (value: string | null | undefined): string => {
    const t = text(value).toLowerCase();
    if (!t) return "none";
    if (/discharge/.test(t)) return "discharge";
    return /non|not/.test(t) ? "non_codable" : /cod/.test(t) ? "codable" : "none";
  };
  const gtCodable = codableSide(gtForCodable?.codeable);
  const pipeSide = (value: string | null | undefined): string => {
    const own = codableSide(value);
    return pipelineBlankJunk && (own === "none" || blankOrJunk) ? "non_codable" : own;
  };
  const finalSide = pipeSide(text(page.finalCodeable) || page.isCodeable);
  const ownSide = pipeSide(page.isCodeable);
  const codableVerdict = (side: string): Verdict | null => {
    if (side === "none" && !(input.codeableKnown || pipelineBlankJunk)) return null;
    const right = (gtCodable === "codable" && (side === "codable" || side === "discharge"))
      || (gtCodable === "non_codable" && side === "non_codable");
    return right ? "yes" : "no";
  };
  const codeable = gtCodable === "none" ? null : finalOrExtractedMatch(codableVerdict(finalSide), codableVerdict(ownSide));
  // Codability Stats (2026-11-14, user): ground truth x pipeline. The pipeline's side is the value
  // that matched (Final or Extracted), else the Final; a Blank / Junk page is Non-Codable.
  const pipeCodable = codableVerdict(finalSide) !== "yes" && codableVerdict(ownSide) === "yes" ? ownSide : finalSide;
  // No "None" column (2026-11-14, user): a page the pipeline gave no codability is left out.
  const codableCell = gtCodable !== "none" && pipeCodable !== "none" ? `cod|${gtCodable}|${pipeCodable}` : null;

  // 2026-11-06 (user): a page the pipeline calls blank / junk is not scored for Provider
  // Signature: its provider may still be extracted, but it is not shown or matched.
  // 2026-11-14 (user): Provider Signature and Credentials as Member: not scored on a page both
  // call Blank / Junk, or a duplicate.
  const signatureCalled = notScoredForPeople(page) ? null : signatureCall(page);

  return {
    scores: {
      member,
      dos,
      blankJunk: blankJunkCalls
        ? blankJunkCalls.expected === blankJunkCalls.predicted ? "yes" : "no"
        : null,
      // Blank / Junk or Duplicate = Yes makes the page type Not Found on that side
      // (pageTypeOut): both Not Found is a Match, one side only a No Match.
      pageType: typeOut.gt
        ? typeOut.pipeline ? "yes" : "no"
        : !pageTypeLabelled
          ? null
          : typeOut.pipeline
            ? "no"
            : finalOrExtracted(single(finalBits.pageType), single(bits.pageType)),
      codeable,
      signature: signatureCalled ? (signatureCalled.expected === signatureCalled.predicted ? "yes" : "no") : null,
      // Every page: a ground truth of NA (or none) is upright (0°), as is a page the rotation
      // stage left alone. Equal angles = Match, else No Match.
      orientation: orientationTurns(page).expected === orientationTurns(page).actual ? "yes" : "no",
    },
    invoiceCall: page.groundTruth && !pageBothBlankJunk(page) ? { expected: gtInvoice(page), predicted: algoInvoice(page) } : null,
    // 2026-12-19 (user: "Duplicates: logic and LLM calls"): Yes / No only -- "Copy of N" scores as No, and a
    // ground-truth Partial is not scored (left out, not counted as No); the Duplicate Stats matrix is 2 x 2.
    // 2026-12-21 (user): a ground-truth Partial matches Yes, No or Partial -- scored as the pipeline's own side.
    dupCell: dupTruth ? `dup|${dupTruth === "partial" ? (dupAlgo === "yes" ? "yes" : "no") : dupTruth}|${dupAlgo === "yes" ? "yes" : "no"}` : null,
    dupCall: dupTruth ? { expected: dupTruth === "partial" ? dupAlgo === "yes" : dupTruth === "yes", predicted: dupAlgo === "yes" } : null,
    blankJunk: blankJunkCalls,
    rotation: bits.rotation,
    applicable: OVERALL_METRICS,
    member: memberCalls,
    dos: dosSkipped ? null : dosCall,
    dosCells,
    dosSides,
    codableCell,
    signature: signatureCalled,
    extractedOnly: extractedOnlyMatches(),
  };

  function extractedOnlyMatches(): string[] {
    if (!page.groundTruth || scoreFinalOnly()) return [];
    const better = (own: Verdict | null, fin: Verdict | null) =>
      (own === "yes" && fin !== "yes") || (own === "maybe" && fin !== "yes" && fin !== "maybe");
    const out: string[] = [];
    if (pageTypeLabelled && !typeOut.gt && !typeOut.pipeline
        && better(single(bits.pageType), single(finalBits.pageType))) out.push("page_type");
    if (gtCodable !== "none" && codableVerdict(ownSide) === "yes" && codableVerdict(finalSide) !== "yes") {
      out.push("codability");
    }
    if (!dosSkipped && dosVerdict(bits) === "yes" && dosVerdict(finalBits) !== "yes") out.push("dos");
    return out;
  }
}

/** Every section on: the confidence side is decided on whatever the page carries. */
const ALL_SECTIONS: ImagingSectionsProcessed = {
  member: true, dos: true, hw: true, quality: true, rotation: true, junk: true,
  codeable: true, encounter: true, sequencing: true, verification: true,
};
const NO_KEYS: ReadonlySet<string> = new Set();
const extractedOnlyCache = new WeakMap<ImagingPageResult, { gt: unknown; mode: string; keys: ReadonlySet<string> }>();

// 2026-12-03 (user): where only the Extracted value matches the ground truth, the metric's
// confidence is the Extracted value's (confidenceLevel.ts asks through this).
setExtractedMatches((page) => {
  // Final only (the client's copy): always the Final value's confidence.
  if (!page.groundTruth || scoreFinalOnly()) return NO_KEYS;
  const mode = scoreExtractedOnly() ? "extracted" : "both";
  const hit = extractedOnlyCache.get(page);
  if (hit && hit.gt === page.groundTruth && hit.mode === mode) return hit.keys;
  const keys: ReadonlySet<string> = new Set(pageScores(page, ALL_SECTIONS).extractedOnly);
  extractedOnlyCache.set(page, { gt: page.groundTruth, mode, keys });
  return keys;
});

/** A page's overall match over the seven streams: ``matches`` = how many match (0..7).
 * A Page Type Partial counts as a match here (2026-12-03, user: the Page Type metric scores it
 * 0.5, the complete Match / No Match takes it as full); a stream with no ground truth is not a miss.
 * All seven = Match, none = No Match, anything between = Partial. */
function overallVerdict(
  scores: Record<MetricId, Verdict | null>,
  applicable: typeof METRICS = OVERALL_METRICS,
): { verdict: Verdict; matches: number } | null {
  if (!applicable.some((metric) => scores[metric.id] != null)) return null;
  const misses = applicable.filter((metric) => scores[metric.id] === "no").length;
  const matches = applicable.length - misses;
  const verdict: Verdict = misses === 0 ? "yes" : matches === 0 ? "no" : "maybe";
  return { verdict, matches };
}

/** 2026-12-17 (user: "why no match for the blank junk detected correctly"; "the others should be skipped / not
 * scored"): a page both sides call Blank / Junk is scored on Blank / Junk and Orientation only; the other streams
 * are not scored, so its Overall is 7/7 when those two match. */
function bothBlankJunk(call: { expected: boolean; predicted: boolean } | null | undefined): boolean {
  return !!call && call.expected && call.predicted;
}

const BLANK_JUNK_SCORED: ReadonlySet<MetricId> = new Set<MetricId>(["blankJunk", "orientation"]);
const INVOICE_SCORED: ReadonlySet<MetricId> = new Set<MetricId>(["pageType", "dos", "orientation"]);

/** The algorithm tagged the page Invoice (its Final page type), not Blank / Junk or a duplicate (2026-12-24). */
export function algoInvoicePage(page: ImagingPageResult): boolean {
  return algoInvoice(page) && page.isDuplicate !== true && !(page.blankOrJunk ?? "").trim().toLowerCase().startsWith("yes");
}

function emptyOverall(): Tally {
  return { ...emptyTally(), matched: [], fullOnly: true };
}

/** "M.D., Ph.D." -> {"MD", "PHD"}. */
function credentialTokens(value: string | null | undefined): Set<string> {
  return new Set(
    (value ?? "")
      .toUpperCase()
      .replace(/\./g, "")
      .split(/[^A-Z0-9]+/)
      .filter((token) => token.length > 0),
  );
}

/** Same credentials = Yes; some shared = May be; none shared or none extracted = No.
 * A label that is only Yes / No (an old signature label) or NA is not scored. */
/** A ground-truth value that says "nothing here": blank, NA, Not Available, None. */
const NO_VALUE = new Set(["", "na", "n/a", "not available", "not applicable", "not found", "none"]);

export function noValue(value: string | null | undefined): boolean {
  return NO_VALUE.has((value ?? "").trim().toLowerCase());
}

/** A field compared on every page: whether the ground truth and the pipeline
 * have a value, and the verdict. */
type PresenceCall = { expected: boolean; predicted: boolean; verdict: Verdict };

/** Class 1 = the ground truth has a value. Right = TP; none found = FN; a wrong
 * value = FP + FN (as a wrong angle is for Orientation); one where the ground
 * truth has none = FP; neither = TN. */
function addPresenceRates(rates: ClassRates, call: PresenceCall | null): void {
  if (!call) return;
  if (call.expected && call.verdict === "yes") rates.tp += 1;
  else if (call.expected && !call.predicted) rates.fn += 1;
  else if (call.expected) {
    rates.fp += 1;
    rates.fn += 1;
  } else if (call.predicted) rates.fp += 1;
  else rates.tn += 1;
}

/** Provider Signature on every labelled page: the ground truth's Yes is Yes (credentials
 * in the label mean Yes), anything else (No, NA, blank) is No; the pipeline's is whether
 * it found a signature. ``credCase`` = the ground truth gives credentials; ``credMatch`` =
 * the credentials extracted share one with them. */
type SignatureCall = { expected: boolean; predicted: boolean; credCase: boolean; credMatch: boolean };

function signatureCall(page: ImagingPageResult): SignatureCall {
  // Cred. M (2026-11-14, user): only pages whose ground truth has credentials; a match is
  // any one credential shared. A ground truth of Not Found is not a Cred. M case.
  // 2026-12-10 (user): and only where the ground truth's Provider Signature is Yes -- credentials
  // on a page the reviewer marked unsigned are no recall case.
  const verdict = credentialsVerdict(gtCredentials(page.groundTruth), page.providerCredentials);
  const expected = gtSignature(page.groundTruth) === "Yes";
  // 2026-12-10 (user: "provider signature = Yes and matching across both"): both the ground truth
  // and the pipeline found the signature; of those pages, how many credentials match.
  const signedInGt = yesNo(page.groundTruth?.providerSignature) === "yes";
  const predicted = yesNo(page.providerSignature) === "yes";
  const credCase = signedInGt && predicted && verdict != null;
  return {
    expected,
    predicted,
    credCase,
    credMatch: credCase && (verdict === "yes" || verdict === "maybe"),
  };
}

export function credentialsVerdict(
  expected: string | null | undefined,
  actual: string | null | undefined,
): Verdict | null {
  const folded = (expected ?? "").trim().toLowerCase();
  if (!folded || yesNo(folded) != null || noValue(folded)) {
    return null;
  }
  const want = credentialTokens(expected);
  if (want.size === 0) return null;
  const got = credentialTokens(actual);
  if (got.size === 0) return "no";
  const shared = [...want].filter((token) => got.has(token)).length;
  if (shared === want.size && shared === got.size) return "yes";
  return shared > 0 ? "maybe" : "no";
}

function yesNo(value: string | null | undefined): "yes" | "no" | null {
  const folded = (value ?? "").trim().toLowerCase();
  if (folded === "yes" || folded === "y" || folded === "true") return "yes";
  if (folded === "no" || folded === "n" || folded === "false") return "no";
  return null;
}

/** Member accuracy counts a name or DOB as found only when it is the manifest member's
 * (2026-10-27, user): ground truth Yes against the member found is a match, No / Not Found
 * against none (or someone else) too. Without a manifest the values count as read. */
/** 2026-12-02 (user): the page's name is the manifest member's (found by the manifest search) but
 * the model chose another person, kept beside it (memberOtherNames; a member page lists no other
 * names otherwise): both are shown, the member (Yes) and that name (No), and the name is scored
 * as No. The other name, else null. */
export function memberNameConflict(page: ImagingPageResult, manifest: ImagingManifestDetails | null | undefined): string | null {
  // 2026-12-13 (user: "Check for all the metrics"): Final (LLM)'s No (a second patient on the page) is a
  // conflict too, in the page view and the summary alike.
  // 2026-12-14 (user: "If it gives another patient without name - dont accept"): only a named other patient.
  // 2027-01-02 (user: "llm screweup", the member's own name shown as Yes and again as No): an other name that is the
  // manifest member is not a second patient.
  const other = (page.memberOtherNames ?? []).map((n) => n.trim())
    .find((n) => Boolean(n) && !(manifest?.member && nameMatchesManifest(n, manifest.member)));
  if (page.finalMemberMatch === "No" && manifest?.member && nameMatchesManifest(page.memberName, manifest.member)) {
    return other ?? null;
  }
  if (!other || !manifest?.member || !nameMatchesManifest(page.memberName, manifest.member)) return null;
  return other;
}

/** The member as the downloads write it (2026-12-14, user: "check approach when multiple members are there. The
 * review ui and download results CSV is not correct"): Final (LLM)'s name and DOB (Final's, else Extracted's
 * where it has none), whether it is the manifest member -- "No (Multiple Patients)" when the page names the
 * member and another patient, as Page Details and the Accuracy tab score it -- and the other names. */
export function memberForDownload(page: ImagingPageResult, manifest: ImagingManifestDetails | null | undefined): {
  name: string | null; dob: string | null; match: string; others: string;
} {
  const view = withManifestName(finalLlmView(page), manifest);
  const name = (view.memberName ?? "").trim() || null;
  const others = (view.memberOtherNames ?? []).map((n) => n.trim()).filter(Boolean)
    .filter((n) => !manifest?.member || !nameMatchesManifest(n, manifest.member));
  if (/^yes/i.test(lastBlankOrJunk(page).trim())) return { name, dob: view.memberDob ?? null, match: "Skipped", others: "" };
  // 2026-12-27 (user, member spec): two DOBs read "No (Multiple Patients)" too.
  const match = memberNameConflict(view, manifest) || twoDobs(view.memberDob) ? "No (Multiple Patients)"
    : !name ? "Not Found"
    : manifest?.member ? (nameMatchesManifest(name, manifest.member) ? "Yes" : "No")
    : view.finalMemberMatch ?? "";
  return { name, dob: view.memberDob ?? null, match, others: others.join("; ") };
}

/** 2026-12-14 (user: "if the member name given is similar to the manifest - convert to the manifest name and
 * show"): the page's member name as the manifest spells it, when it is the member's. */
export function withManifestName(page: ImagingPageResult, manifest: ImagingManifestDetails | null | undefined): ImagingPageResult {
  const member = manifest?.member?.trim();
  if (!member || !page.memberName || !nameMatchesManifest(page.memberName, member)) return page;
  return { ...page, memberName: member };
}

export function asManifestMember(page: ImagingPageResult, manifest: ImagingManifestDetails | null | undefined): ImagingPageResult {
  if (!manifest?.member && !manifest?.dob) return page;
  return {
    ...page,
    memberName: manifest.member && (!nameMatchesManifest(page.memberName, manifest.member) || memberNameConflict(page, manifest))
      ? null : page.memberName,
    memberDob: manifest.dob && !dobMatchesManifest(page.memberDob, manifest.dob) ? null : page.memberDob,
  };
}

export function scoreChart(
  chartId: string,
  chartName: string,
  doc: ImagingDocumentResponse,
  /** 2026-12-10 (user): the chart's pages with no ground truth -- its confidence counts every page,
   * as the chart view's bar does; accuracy stays on the scored pages. */
  confidencePages: ImagingPageResult[] = [],
): ChartAccuracy {
  const sequencing = chartSequencing(doc.pages ?? []);
  // 2026-12-09 (user: "the final UI should just show db values"): member, encounter type and
  // provider are scored on the page's imaging_final values (finalView), never the extraction's.
  doc = { ...doc, pages: doc.pages.map(finalView) };
  const sections = doc.sectionsProcessed ?? EMPTY_SECTIONS;
  const metrics = Object.fromEntries(METRICS.map((metric) => [metric.id, emptyTally()])) as Record<
    MetricId,
    Tally
  >;
  const blankJunkRates = emptyRates();
  const orientationRates = emptyRates();
  const readabilityRates = emptyRates();
  const memberRates = emptyRates();
  const memberMatrix: MemberMatrix = { cells: {}, excluded: 0 };
  const dosMatrix: MemberMatrix = { cells: {}, excluded: 0 };
  const codableMatrix: MemberMatrix = { cells: {}, excluded: 0 };
  const invoiceRates = emptyRates();
  const duplicateRates = emptyRates();
  const dupMatrix: MemberMatrix = { cells: {}, excluded: 0 };
  const signatureRates: ClassRates = { ...emptyRates(), credCases: 0, credMatch: 0 };
  const dosRates = emptyRates();
  const overall = emptyOverall();
  const extra = emptyExtra();
  const pages: PageAccuracy[] = [];
  const seqMarks = pageSequenceMarks(doc.pages);
  const calls = (raw: ImagingPageResult, dupCall: { expected: boolean; predicted: boolean } | null) => {
    const mark = seqMarks.get(raw.pageNumber);
    return {
      invoiceCall: pageBothBlankJunk(raw) ? null
        : { expected: gtInvoice(raw), predicted: algoInvoice(raw), confidence: featureConfidences(raw).page_type ?? null },
      duplicateCall: dupCall ? { ...dupCall, confidence: raw.duplicateConfidence ?? null } : null,
      sequenceCall: mark ? { ...mark, confidence: mark.algoJunk ? null : raw.sequenceConfidence ?? null } : null,
    };
  };
  const serviceWindow = doc.manifest?.serviceFrom && doc.manifest?.serviceTo
    ? serviceCalls(doc.pages, doc.manifest.serviceFrom, doc.manifest.serviceTo) : null;
  for (const raw of doc.pages) {
    if (!hasGroundTruth(raw.groundTruth)) continue;
    const page = asManifestMember(raw, doc.manifest);
    const scored = pageScores(page, sections, doc.manifest, raw);
    if (bothDuplicate(raw)) {
      // Duplicate on both sides: counted for the Duplicate metric only, every other metric not scored.
      if (scored.dupCall) addRates(duplicateRates, scored.dupCall.expected, scored.dupCall.predicted);
      if (scored.dupCell) dupMatrix.cells[scored.dupCell] = (dupMatrix.cells[scored.dupCell] ?? 0) + 1;
      memberMatrix.excluded += 1;
      dosMatrix.excluded += 1;
      codableMatrix.excluded += 1;
      pages.push({
        pageNumber: raw.pageNumber,
        fileName: raw.fileName,
        scores: Object.fromEntries(METRICS.map((metric) => [metric.id, null])) as Record<MetricId, Verdict | null>,
        overall: null,
        matches: null,
        values: pageValues(raw, doc.manifest),
        confidence: pageConfidence(raw),
        features: featureConfidences(raw),
        tier: raw.classificationTier ?? null,
        critical: isCriticalPageType(raw.finalPageType),
        junk: isJunkPage(raw),
        blankJunkCall: null,
        ...calls(raw, scored.dupCall),
      });
      continue;
    }
    // 2026-12-17 (user: "the others should be skipped/not scored and only the orientation and blank junk should be
    // compared on pages that agree"): a page both sides call Blank / Junk is scored on Blank / Junk and Orientation
    // only -- every other metric, its matrix and its precision / recall leave it out.
    const agreedBlankJunk = bothBlankJunk(scored.blankJunk);
    if (agreedBlankJunk) {
      for (const metric of METRICS) if (!BLANK_JUNK_SCORED.has(metric.id)) scored.scores[metric.id] = null;
      scored.codableCell = null;
      scored.dosCells = [];
      scored.signature = null;
      scored.dos = null;
      scored.invoiceCall = null;
      scored.member = { ...scored.member, verdict: null };
    } else if (algoInvoicePage(raw)) {
      // 2026-12-24 (user: "Invoice pages only Page type, DOS and Orientation to be compared"; yes to the Accuracy view
      // and Excel compare): a page the algorithm tagged Invoice is scored on Page Type -- Invoice, a match when the
      // ground truth calls it an Invoice -- DOS and Orientation; the other metrics leave it out (its Overall counts
      // them as met, as on an agreed Blank / Junk page).
      for (const metric of METRICS) if (!INVOICE_SCORED.has(metric.id)) scored.scores[metric.id] = null;
      if (raw.groundTruth) scored.scores.pageType = gtInvoice(raw) ? "yes" : "no";
      scored.codableCell = null;
      scored.signature = null;
      scored.member = { ...scored.member, verdict: null, cells: [], excluded: true };
    }
    for (const metric of METRICS) add(metrics[metric.id], scored.scores[metric.id]);
    if (scored.signature) {
      addRates(signatureRates, scored.signature.expected, scored.signature.predicted);
      if (scored.signature.credCase) signatureRates.credCases = (signatureRates.credCases ?? 0) + 1;
      if (scored.signature.credMatch) signatureRates.credMatch = (signatureRates.credMatch ?? 0) + 1;
    }
    addPresenceRates(dosRates, scored.dos);
    for (const cell of scored.dosCells) dosMatrix.cells[cell] = (dosMatrix.cells[cell] ?? 0) + 1;
    if (scored.codableCell) codableMatrix.cells[scored.codableCell] = (codableMatrix.cells[scored.codableCell] ?? 0) + 1;
    if (scored.invoiceCall) addRates(invoiceRates, scored.invoiceCall.expected, scored.invoiceCall.predicted);
    if (scored.dupCall) addRates(duplicateRates, scored.dupCall.expected, scored.dupCall.predicted);
    if (scored.dupCell) dupMatrix.cells[scored.dupCell] = (dupMatrix.cells[scored.dupCell] ?? 0) + 1;

    const pageOverall = overallVerdict(scored.scores, scored.applicable);
    pages.push({
      pageNumber: raw.pageNumber,
      fileName: raw.fileName,
      scores: scored.scores,
      overall: pageOverall ? (pageOverall.verdict === "yes" ? "yes" : "no") : null,
      matches: pageOverall ? pageOverall.matches : null,
      values: pageValues(raw, doc.manifest),
      dosSides: agreedBlankJunk ? null : scored.dosSides,
      confidence: pageConfidence(raw),
      features: featureConfidences(raw),
      tier: raw.classificationTier ?? null,
      critical: isCriticalPageType(raw.finalPageType),
      junk: isJunkPage(raw),
      blankJunkCall: scored.blankJunk ?? null,
      ...calls(raw, scored.dupCall),
      service: serviceWindow?.get(raw.pageNumber),
    });
    if (pageOverall) {
      add(overall, pageOverall.verdict);
      overall.matched![pageOverall.matches] = (overall.matched![pageOverall.matches] ?? 0) + 1;
    }
    if (scored.blankJunk) {
      addRates(blankJunkRates, scored.blankJunk.expected, scored.blankJunk.predicted);
    }
    addOrientationRates(orientationRates, page);
    addReadabilityRates(readabilityRates, page);
    addExtra(extra, raw);
    // Class 1: both Name and DOB on the page (by the ground truth or the pipeline). A page
    // that is not scored for Member (both call it Blank / Junk, or nothing labelled) is left out.
    if (scored.member.verdict != null) {
      addRates(
        memberRates,
        scored.member.expected.every(Boolean),
        scored.member.predicted.every(Boolean),
      );
    }
    if (scored.member.excluded) memberMatrix.excluded += 1;
    for (const cell of scored.member.cells) memberMatrix.cells[cell] = (memberMatrix.cells[cell] ?? 0) + 1;
  }
  return {
    chartId,
    chartName,
    metrics,
    overall,
    blankJunkRates,
    orientationRates,
    readabilityRates,
    memberRates,
    memberMatrix,
    dosMatrix,
    codableMatrix,
    invoiceRates,
    duplicateRates,
    dupMatrix,
    signatureRates,
    dosRates,
    pages,
    extra,
    sequencing,
    confidence: chartConfidence([...(doc.pages ?? []), ...confidencePages].sort((a, b) => a.pageNumber - b.pageNumber)),
  };
}

const VERDICT_TEXT: Record<Verdict, string> = { yes: "Match", maybe: "Partial", no: "No Match" };

function csvCell(value: string | number | null | undefined): string {
  const text = value == null ? "" : String(value);
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** The page-level accuracy CSV (2026-11-08, client): one row per scored page of ``charts``,
 * each metric Match / No Match (Page Type may be Partial), Not Scored where the metric does
 * not apply, and the overall (Match = all seven streams match). */
export type Table = { header: string[]; rows: (string | number)[][] };

/** One row per scored page (2026-11-19, user: no chart-level columns here; the chart sheet has
 * them): its verdicts, its confidence level and each metric's confidence, then the values. */
export function pageAccuracyTable(charts: ChartAccuracy[], withValues = false): Table {
  const live = METRICS.filter((metric) => !metric.comingSoon);
  // With values (2026-11-16, user; off by default): after the verdicts, each metric's ground
  // truth (GT_) and pipeline (Algo_) values.
  const values = withValues ? valueHeaders() : [];
  const header = ["Chart Name", "Page Number", "File Name",
    ...live.map((metric) => metric.label), "Overall", "Streams Matched",
    // Confidence (2026-11-19, user): the page's level and %, then each metric's.
    "Page Confidence", "Page Confidence %",
    ...CONFIDENCE_FIELDS.map(([, label]) => `Conf ${label}`), ...values];
  const rows: (string | number)[][] = [];
  for (const chart of charts) {
    for (const page of [...chart.pages].sort((a, b) => a.pageNumber - b.pageNumber)) {
      rows.push([
        chart.chartName,
        page.pageNumber,
        page.fileName,
        ...live.map((metric) => {
          const verdict = page.scores[metric.id];
          return verdict ? VERDICT_TEXT[verdict] : "Not Scored";
        }),
        page.overall ? VERDICT_TEXT[page.overall] : "Not Scored",
        // "6 of 7", not "6/7": Excel reads that as a date (2026-11-09, user).
        page.matches == null ? "" : `${page.matches} of ${OVERALL_STREAMS}`,
        page.confidence ? pageLevelLabel(page.confidence) : "",
        // 2026-11-30 (user): the average of the page's metric confidences (the Page Score column is
        // gone: it is this number).
        pct1(page.confidence?.value),
        // 2026-11-23 (user: the download must match the Confidence Analysis): each metric's
        // confidence as the analysis reads it (page.features, on every scored page, Blank / Junk
        // pages included), to one decimal so a page sits in the same band (94.6% is 90-95%).
        ...CONFIDENCE_FIELDS.map(([key]) => pct1(page.features?.[key])),
        ...values.map((column) => page.values?.[column] ?? ""),
      ]);
    }
  }
  return { header, rows };
}

/** One row per chart (2026-11-19, user): its run / batch / cluster, each metric's accuracy, the
 * overall, and its confidence (level, %, pages High / Medium / Low). */
export function chartAccuracyTable(charts: ChartAccuracy[]): Table {
  const live = METRICS.filter((metric) => !metric.comingSoon);
  const header = ["Chart Name", "Run", "Batch", "Cluster", "Pages Scored",
    ...live.map((metric) => `${metric.label} Accuracy`), "Overall Accuracy",
    "Chart Confidence", "Chart Confidence %", "Pages Very High", "Pages High", "Pages Medium", "Pages Low"];
  const rows = charts.map((chart) => {
    const pct = (value: number | null) => (value == null ? "" : `${Math.round(value)}%`);
    const cc = chart.confidence;
    return [
      chart.chartName, chart.runId ?? "", chart.batchId ?? "", chart.chartCluster ?? "", chart.pages.length,
      ...live.map((metric) => pct(accuracyPercent(chart.metrics[metric.id]))),
      pct(accuracyPercent(chart.overall)),
      cc ? levelLabel(cc.level) : "", pct1(cc?.value),
      cc ? cc.veryHigh ?? 0 : "", cc ? cc.counts.high - (cc.veryHigh ?? 0) : "", cc ? cc.counts.medium : "", cc ? cc.counts.low : "",
    ];
  });
  return { header, rows };
}

/** A 0-1 confidence as a % with one decimal ("94.6%"), "" when none: the Confidence Analysis
 * bands it unrounded, so the download must not round it into the next band. */
function pct1(value: number | null | undefined): string {
  // The value banded (4 decimals, round4), then cut, not rounded, to one decimal: 94.96% stays
  // 94.9%, never 95.0%, so the % never reads a band the level does not.
  if (value == null || !Number.isFinite(value)) return "";
  return `${(Math.floor(Math.round(value * 10000) / 10 + 1e-6) / 10).toFixed(1)}%`;
}

export function pageAccuracyCsv(charts: ChartAccuracy[], withValues = false): string {
  return tableCsv(pageAccuracyTable(charts, withValues));
}

export function tableCsv({ header, rows }: Table): string {
  return [header, ...rows].map((row) => row.map(csvCell).join(",")).join("\r\n");
}

/** pageAccuracyTable built a batch of charts at a time (about ``batchPages`` pages each),
 * yielding to the browser between batches so the tab stays responsive and the dialog can show
 * how many pages are done (2026-11-29, user). Throws "AbortError" when ``signal`` aborts. */
export async function pageAccuracyTableInBatches(
  charts: ChartAccuracy[],
  withValues: boolean,
  onPages: (done: number, total: number) => void,
  signal?: AbortSignal,
  batchPages = 200,
): Promise<Table> {
  const total = charts.reduce((sum, chart) => sum + chart.pages.length, 0);
  const out: Table = { header: pageAccuracyTable([], withValues).header, rows: [] };
  let done = 0;
  onPages(0, total);
  for (let start = 0; start < charts.length; ) {
    if (signal?.aborted) throw new DOMException("Download cancelled", "AbortError");
    let end = start;
    let pages = 0;
    while (end < charts.length && (end === start || pages + charts[end].pages.length <= batchPages)) {
      pages += charts[end].pages.length;
      end += 1;
    }
    out.rows.push(...pageAccuracyTable(charts.slice(start, end), withValues).rows);
    done += pages;
    onPages(done, total);
    start = end;
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  return out;
}

export function sumRates(rows: ClassRates[]): ClassRates {
  const total = emptyRates();
  for (const row of rows) {
    total.tp += row.tp;
    total.fp += row.fp;
    total.fn += row.fn;
    total.tn += row.tn;
    if (row.credCases != null) total.credCases = (total.credCases ?? 0) + row.credCases;
    if (row.credMatch != null) total.credMatch = (total.credMatch ?? 0) + row.credMatch;
  }
  return total;
}

function ratePercent(hits: number, total: number): string {
  if (total === 0) return "—";
  return `${Math.round((100 * hits) / total)}%`;
}

export function formatPrecision(rates: ClassRates): string {
  return ratePercent(rates.tp, rates.tp + rates.fp);
}

export function formatRecall(rates: ClassRates): string {
  return ratePercent(rates.tp, rates.tp + rates.fn);
}

/** F1 = 2 × Precision × Recall / (Precision + Recall) = 2TP / (2TP + FP + FN). */
export function formatF1(rates: ClassRates): string {
  return ratePercent(2 * rates.tp, 2 * rates.tp + rates.fp + rates.fn);
}

/** Cred. Match = Recall on credentials: of the pages the ground truth gives credentials
 * for, the share whose extracted credentials match. */
export function formatCredMatch(rates: ClassRates): string {
  return ratePercent(rates.credMatch ?? 0, rates.credCases ?? 0);
}

export function credMatchPercent(rates: ClassRates): number | null {
  const total = rates.credCases ?? 0;
  return rates.credMatch == null || total === 0 ? null : Math.round((100 * rates.credMatch) / total);
}

/** Precision as a whole percent; null when the pipeline called no page Yes. */
export function precisionPercent(rates: ClassRates): number | null {
  const total = rates.tp + rates.fp;
  return total === 0 ? null : Math.round((100 * rates.tp) / total);
}

/** Recall as a whole percent; null when the ground truth has no Yes page. */
export function recallPercent(rates: ClassRates): number | null {
  const total = rates.tp + rates.fn;
  return total === 0 ? null : Math.round((100 * rates.tp) / total);
}

/** F1 as a whole percent; null when there is nothing to score. */
export function f1Percent(rates: ClassRates): number | null {
  const total = 2 * rates.tp + rates.fp + rates.fn;
  return total === 0 ? null : Math.round((200 * rates.tp) / total);
}

export function sumTallies(rows: Tally[]): Tally {
  const total = emptyTally();
  for (const row of rows) {
    total.yes += row.yes;
    total.no += row.no;
    total.maybe += row.maybe;
    total.scored += row.scored;
    total.na += row.na;
    if (row.fullOnly) total.fullOnly = true;
    row.matched?.forEach((count, k) => {
      if (!count) return;
      total.matched ??= [];
      total.matched[k] = (total.matched[k] ?? 0) + count;
    });
  }
  return total;
}

/** Overall: pages by how many of the seven streams match, [[k, pages]] for k = 7..0. */
export function matchCounts(tally: Tally): [number, number][] {
  const matched = tally.matched ?? [];
  return Array.from({ length: OVERALL_STREAMS + 1 }, (_, i) => {
    const k = OVERALL_STREAMS - i;
    return [k, matched[k] ?? 0] as [number, number];
  });
}

/** Good = 5..7 streams matching, Fair = 3..4, Bad = 0..2. */
export const MATCH_BANDS: { id: "good" | "fair" | "bad"; label: string; min: number; max: number }[] = [
  { id: "good", label: "Good", min: 5, max: 7 },
  { id: "fair", label: "Fair", min: 3, max: 4 },
  { id: "bad", label: "Bad", min: 0, max: 2 },
];

export function matchBand(k: number): "good" | "fair" | "bad" {
  return (MATCH_BANDS.find((band) => k >= band.min && k <= band.max) ?? MATCH_BANDS[2]).id;
}

/** Overall: pages per band (Good / Fair / Bad). */
export function bandCounts(tally: Tally): Record<"good" | "fair" | "bad", number> {
  const out = { good: 0, fair: 0, bad: 0 };
  (tally.matched ?? []).forEach((pages, k) => {
    if (pages) out[matchBand(k)] += pages;
  });
  return out;
}

export function formatDistribution(tally: Tally, binary = false): string {
  const na = tally.na > 0 ? ` · Not Available ${tally.na}` : "";
  if (tally.scored === 0) return na ? na.slice(3) : "—";
  if (tally.fullOnly && tally.matched) {
    const bands = bandCounts(tally);
    return MATCH_BANDS.map((band) => `${band.label} ${bands[band.id]}`).join(" · ") + na;
  }
  if (binary) return `Match ${tally.yes} · No Match ${tally.no}${na}`;
  return `Match ${tally.yes} · Partial ${tally.maybe} · No Match ${tally.no}${na}`;
}
