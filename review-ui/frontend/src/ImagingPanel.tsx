import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MutableRefObject, type ReactNode } from "react";
import { frozenNote, useChartFrozen } from "./chartFrozen";
import GroundTruthBanner, { GT_SAVING, pageUpdate } from "./GroundTruthBanner";
import { readSession } from "./session";
import { CalendarDays, Check, ChevronLeft, ChevronRight, CircleMinus, Pencil, Plus, Save, X } from "lucide-react";
import { FINAL_LLM_ROWS, LLM_ASKED_ROWS, finalLlmAnswered, finalLlmSent, finalLlmView, finalView, lastBlankOrJunk, llmUsed } from "./finalView";
import {
  getChartGroundTruth,
  getFolderQaGroundTruth,
  saveQaGroundTruth,
  saveChartGroundTruth,
  savePageGroundTruth,
  type ChartGroundTruth,
  type ExtractionReviewResponse,
  type ImagingDocumentResponse,
  type ImagingManifestDetails,
  type ImagingPageResult,
  type ImagingSectionsProcessed,
  type ChartSequence,
  type ImagingVerificationDetails,
  type OcrSectionHeader,
  type PageGroundTruth,
  type StagedEncounter,
  savePageSequences,
} from "./api";
import { algoInvoicePage, asManifestMember, withManifestName, credentialsVerdict, memberNameConflict, memberPipeline, memberTruth, noValue, pageTypeOut } from "./accuracy";
import { MEMBER_NOT_FOUND, NOT_FOUND_CONFIDENCE, bandFor, levelLabel, metricScore, pageConfidence, pageLevelLabel } from "./confidenceLevel";
import {
  duplicateDisplayConfidence,
  formatDuplicateLabel,
  pageRowId,
} from "./duplicateLabel";
import {
  displayCodeable,
  displayIsoDates,
  groundTruthBits,
  gtCredentials,
  gtSignature,
  hasGroundTruth,
  pageTypeVerdict,
  spellCodeable,
  type GtBit,
  GT_PAGE_TYPE_LABELS,
  PAGE_L1_CHOICES,
  PAGE_L2_ALL,
  pageL2Choices,
  subtypeFitsType,
  SPECIALTY_CHOICES,
  CREDENTIAL_CHOICES,
  blankJunkTruth,
} from "./groundTruth";
import { PAGE_SUBTYPE_CHOICES, PAGE_TYPE_CHOICES } from "./reviewChoices";
import {
  ENCOUNTER_TYPE_CHOICES,
  EncounterReviewEditor,
  type EncounterSeed,
} from "./ReviewTables";
import { memberDisplayName, properName } from "./properName";
import { chartViewIsClient, ClientViewContext, isScoringAdmin, scoreExtractedOnly, scoreFinalOnly } from "./clientView";
import { QaTruthContext, isQaUser, qaKey, type QaPage } from "./qaColumn";
import { dobMatchesManifest, nameMatchesManifest } from "./memberMatch";
import { SEQUENCE_VALUE, chartSequencing, groundTruthSequences, gtJunkFlag, inJMainForm, isBlankJunkPage, isSkippedBlankPage, isJunkSequencePage, normalizeSequence, sequenceBreaks, sequenceNumber } from "./sequencing";

const DEFAULT_SECTIONS: ImagingSectionsProcessed = {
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

/** The DOS of a page with no date (DOS_DEFAULT_DATE in dos_canon.json). A business rule,
 * not a reading: it carries no confidence. */
export const DEFAULT_DOS = "2222-02-02";
/** The Final DOS of a stand-alone non-visit document (Demographics, Problem List ...):
 * DOS_NON_VISIT_DATE in dos_canon.json (2026-10-27, user). */
export const NON_VISIT_DOS = "2222-02-22";

function text(value: string | null | undefined): string | null {
  return (value ?? "").trim() || null;
}

/** A page's DOS: its own, else the default. Never the DOS of the page before it. */
function withDefaultDos(
  from: string | null,
  to: string | null,
  confidence: number | null,
): { dosFrom: string; dosTo: string; dosConfidence: number | null } {
  if (!from && !to) {
    return { dosFrom: DEFAULT_DOS, dosTo: DEFAULT_DOS, dosConfidence: null };
  }
  const dosFrom = displayIsoDates((from ?? to) as string);
  const dosTo = displayIsoDates((to ?? from) as string);
  return { dosFrom, dosTo, dosConfidence: confidence };
}

/** Doc Summary rows, in page order, each with its own DOS or the default. */
function withPageDos(pages: ImagingPageResult[], dosProcessed: boolean): ImagingPageResult[] {
  const ordered = [...pages].sort((a, b) => a.pageNumber - b.pageNumber);
  if (!dosProcessed) return ordered;
  return ordered.map((page) => ({
    ...page,
    ...withDefaultDos(text(page.dosFrom), text(page.dosTo), page.dosConfidence ?? null),
  }));
}

/** Document-level DOS for download: the document date, else the page's own, else the default. */
export function fillDocDosForDownload(pages: ImagingPageResult[]): ImagingPageResult[] {
  return [...pages]
    .sort((a, b) => a.pageNumber - b.pageNumber)
    .map((page) => {
      const { dosFrom, dosTo, dosConfidence } = withDefaultDos(
        text(page.docDosFrom) ?? text(page.dosFrom),
        text(page.docDosTo) ?? text(page.dosTo),
        page.dosConfidence ?? null,
      );
      return { ...page, docDosFrom: dosFrom, docDosTo: dosTo, dosConfidence };
    });
}

type ImagingTab = "page" | "sequencing" | "encounter" | "doc" | "member" | "additional" | "debug";

type Props = {
  tab: ImagingTab;
  loading: boolean;
  error: string | null;
  document: ImagingDocumentResponse | null;
  /** Manifest from folder shell (SQL) — shown while imaging payload loads. */
  shellManifest?: ImagingManifestDetails | null;
  currentPage: ImagingPageResult | null;
  currentFileName: string | null;
  /** Section headers for the current page (Final2 preferred, else Final1). */
  sectionHeaders?: OcrSectionHeader[];
  /** Which OCR kind supplied ``sectionHeaders``. */
  sectionHeadersSource?: "final1" | "final2" | null;
  /** True when the page is blank/junk — show skip message instead of coords. */
  sectionHeadersSkipped?: boolean;
  sectionHeadersLoading?: boolean;
  /** Natural image size — used to show pixel bboxes like document-processing. */
  imageNaturalSize?: { w: number; h: number } | null;
  /** Staged key/value extraction for the current page. Processed copies extracted. */
  extraction?: ExtractionReviewResponse | null;
  /** "all" draws every Heron header box. A number draws that header only. */
  headerHighlight?: "all" | number | null;
  onHeaderHighlight?: (next: "all" | number | null) => void;
  onGroundTruthSaved?: (
    pageNumber: number,
    fileName: string,
    groundTruth: PageGroundTruth,
  ) => void;
  groundTruthLeave?: MutableRefObject<GroundTruthLeave | null>;
  /** The fullscreen drawer: the manifest and the page table: Field / Extracted /
   * Final / Ground Truth, no Confidence, read-only. */
  compact?: boolean;
  /** Admins: the current page from both X-Extracted modes, for Extracted and Extracted (LLM). */
  extractedPages?: ExtractedPages | null;
  /** The full-screen Results drawer: the same panel as the side one (2026-12-16, user), keys only while full screen. */
  fullView?: boolean;
};

export type GroundTruthLeave = {
  /** This page has ground truth that has not been saved. */
  dirty: boolean;
  accept: () => Promise<boolean>;
  discard: () => void;
  /** Saves the page as shown when the reviewer moves to another page (2026-12-16); unset when they may not save. */
  autoSave?: () => Promise<boolean>;
};

const YET_TO_PROCESS = "Yet to Process";
const NOT_FOUND = "Not Found";
const SKIPPED = "Skipped";

function isContinuation(page: ImagingPageResult): boolean {
  return (
    page.dosMatch === "span" ||
    (page.finalDos || "").trim().toLowerCase() === "continuation"
  );
}

/** The Extracted DOS: the DOS stage's own date for this page (``<chart>_dos.csv``), never
 * the key/value extractor's pick in staging. A legacy span row copied the encounter date in. */
function extractedDos(
  page: ImagingPageResult,
  stored: string | null | undefined,
  processed: boolean,
  skipped: boolean,
): string {
  const trustStored = !isContinuation(page) || Boolean((page.finalDos || "").trim());
  if (!trustStored) return fmt("", processed, { skipped });
  return displayIsoDates(fmt(stored, processed, { skipped }));
}

function spanDate(
  page: ImagingPageResult,
  side: "from" | "to",
  processed: boolean,
  skipped: boolean,
): string {
  const marked = (page.finalDos || "").trim();
  if (marked && marked.toLowerCase() !== "continuation") return displayIsoDates(marked);
  const stored = side === "from" ? page.docDosFrom : page.docDosTo;
  return displayIsoDates(fmt(stored, processed, { skipped }));
}

function finalDosValue(
  page: ImagingPageResult,
  extracted: string,
  side: "from" | "to",
  processed: boolean,
  skipped: boolean,
): string {
  // imaging_final's Final DOS: the document's first dated page's date.
  const carried = side === "from" ? page.finalDosFrom : page.finalDosTo ?? page.finalDosFrom;
  // 2026-12-01 (user): no 2222-02-22 -- a non-visit page (Demographics ...) shows its own date, or
  // Not Found (runs from before still store the placeholder).
  if (carried && carried.trim().startsWith(NON_VISIT_DOS)) return extracted;
  if (carried) return displayIsoDates(carried);
  if (page.documentSeq != null) return extracted;
  if (!isContinuation(page)) return extracted;
  const date = spanDate(page, side, processed, skipped);
  if (date === NOT_FOUND || date === SKIPPED || date === YET_TO_PROCESS) return extracted;
  return date;
}

/** A ground-truth DOS of 2222-02-22 (a non-visit page, as entered before 2026-12-01) matches
 * whatever the page shows, its own date or Not Found (2026-12-01, user). */
function nonVisitTruth(truth: string): boolean {
  return truth.trim().startsWith(NON_VISIT_DOS);
}

/** A value not found (no value, Not Found, Skipped is not one). */
function notFoundValue(value: string): boolean {
  return !valueFound(value) && value !== SKIPPED && value !== YET_TO_PROCESS;
}


/** Member fields on a blank / junk page: the values read are shown (2026-11-04, user); Skipped
 * only when nothing was read. Scored the same way (accuracy.ts). */
function memberSkip(page: ImagingPageResult): { skipped: true } | undefined {
  if (!isSkippedBlankPage(page)) return undefined;
  const read = [page.memberName, page.memberDob, page.memberId].some((v) => (v ?? "").toString().trim() !== "");
  return read ? undefined : { skipped: true };
}

function fmt(
  value: string | number | boolean | null | undefined,
  processed = true,
  opts?: { skipped?: boolean },
): string {
  if (opts?.skipped) return SKIPPED;
  if (!processed) return YET_TO_PROCESS;
  if (value === null || value === undefined || value === "") return NOT_FOUND;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") {
    return Number.isInteger(value) ? String(value) : value.toFixed(2);
  }
  return String(value);
}

function fmtDegrees(
  value: number | null | undefined,
  processed = true,
  opts?: { skipped?: boolean },
): string {
  if (opts?.skipped) return SKIPPED;
  if (!processed) return YET_TO_PROCESS;
  if (value === null || value === undefined) return NOT_FOUND;
  const n = Number.isInteger(value) ? String(value) : value.toFixed(2);
  return `${n}°`;
}

function fmtConfidence(
  value: number | null | undefined,
  processed = true,
  opts?: { skipped?: boolean },
): string {
  if (opts?.skipped || !processed || value === null || value === undefined) return "NA";
  const pct = value <= 1 ? value * 100 : value;
  return `${pct.toFixed(1)}%`;
}

/** The image quality score (2026-11-14, user: a measurement, not a confidence): "Score: 85/100",
 * never in the confidence colours (ConfidenceCell only colours "NN.N%"). */
function fmtMeasurement(
  value: number | null | undefined,
  processed = true,
  opts?: { skipped?: boolean },
): string {
  if (opts?.skipped || !processed || value === null || value === undefined) return "NA";
  const score = value <= 1 ? value * 100 : value;
  return `Score: ${score.toFixed(0)}/100`;
}


/** A Final value's confidence when the run stored one, else the Extracted value's. */
const MEMBER_CONF_KEYS = ["member_name", "member_dob", "member_id"];

/** A member field's confidence (2026-11-23, user: a Not Found DOB showed the page's 55.7%): its own
 * Final confidence; a field not found reads MEMBER_NOT_FOUND (90%); a field read without
 * one shows the page's one member confidence only on rows from before the per-field confidences. */
function memberFieldConfidence(page: ImagingPageResult, key: string, value: string | null | undefined): number | null {
  const found = (value ?? "").trim() !== "" && (value ?? "").trim().toLowerCase() !== "not found";
  // 2027-01-02 (user): the member LLM answered -- its confidence, found or Not Found (finalView.finalLlmView).
  const llm = page.finalConfidences?.member_llm;
  if (typeof llm === "number" && key !== "member_id") return llm;
  const stored = page.finalConfidences?.[key];
  if (found && typeof stored === "number") return stored;
  // 2026-11-23 (user): not found -> 80%; 2026-12-01 (user): 90%. 2027-01-02 (user: "let the algo/rerun handle that"):
  // what the pipeline stored for the Not Found field (0.70 since 2027-01-02), else MEMBER_NOT_FOUND.
  if (!found) return typeof stored === "number" ? stored : MEMBER_NOT_FOUND;
  if (MEMBER_CONF_KEYS.some((k) => typeof page.finalConfidences?.[k] === "number")) return null;
  return page.memberConfidence ?? null;
}

function finalOr(page: ImagingPageResult, key: string, extracted: number | null | undefined): number | null {
  const stored = page.finalConfidences?.[key];
  return typeof stored === "number" ? stored : extracted ?? null;
}

/** The scored metric (confidenceScores.json) a Page Details row's confidence belongs to. */
const ROW_METRIC: Record<string, string> = {
  "Member Name": "member", "Member DOB": "member", "Member ID": "member", "DOS From": "dos", "DOS To": "dos",
  "Is Blank or Junk?": "blank_junk", "Page Type": "page_type", "Is Codable or Not Codable?": "codability",
  "Provider Signature": "provider", "Text Orientation": "orientation",
};

/** A confidence cell coloured by its metric's own score (2026-12-13, user: "I dont want a blanket 80,
 * and 50 ... personalized on metric"): High 5, Medium 4 / 3, Low 2 / 1, with the score in the tooltip.
 * A row that is not one of the seven metrics is not coloured. */
function ConfidenceCell({ text, label }: { text: string; label?: string }) {
  const match = /^(\d+(?:\.\d+)?)%$/.exec(text.trim());
  const metric = label ? ROW_METRIC[label] : undefined;
  if (!match || !metric) return <>{text}</>;
  const value = Number(match[1]) / 100;
  const level = bandFor(metric, value);
  const band = level === "high" ? "good" : level === "medium" ? "passable" : "review";
  return (
    <span className={`conf-band conf-${band}`} title={`Score ${metricScore(metric, value)}/5 (${levelLabel(level)})`}>
      {text}
    </span>
  );
}

/** The stored Blank / Junk verdict. A duplicate is not junk (2026-10-29, user): it
 * reads as sent, "No" unless its original is blank or junk. */
function fmtBlankOrJunk(
  value: string | boolean | null | undefined,
  processed = true,
  _duplicate?: Pick<ImagingPageResult, "isDuplicate" | "pageTypeConfidence">,
): string {
  if (!processed) return YET_TO_PROCESS;
  if (value === null || value === undefined || value === "") return NOT_FOUND;
  if (typeof value === "boolean") return value ? "Yes (Junk)" : "No";
  return String(value);
}

/** A Duplicate label or ground-truth entry as yes / partial / no ("Duplicate of 4" and
 * "Copy of 4" are the labels before 2026-11-13). */
function duplicateSide(value: string | null | undefined): "yes" | "partial" | "no" | null {
  const folded = (value ?? "").trim().toLowerCase();
  if (folded.startsWith("yes") || folded.startsWith("duplicate")) return "yes";
  if (folded.startsWith("partial") || folded.startsWith("copy")) return "partial";
  if (folded.startsWith("no")) return "no";
  return null;
}

function fmtDuplicate(
  isDuplicate: boolean | null | undefined,
  confidence: number | null | undefined,
  processed = true,
  duplicateOf?: string | null,
  isPartial?: boolean | null,
  isContent?: boolean | null,
): string {
  return formatDuplicateLabel(isDuplicate, confidence, processed, {
    yetToProcess: YET_TO_PROCESS,
    notFound: NOT_FOUND,
    duplicateOf,
    isPartial,
    isContent,
  });
}

// The classifier writes lowercase labels ("printed", "handwritten", "mixed").
// They are shown next to title-case values like "Yes"/"No"/"Not Found", so
// rendering them raw made the column look like leaked internals. Display only
// — the stored value and the CSV export stay exactly as the pipeline wrote
// them, because those are a contract with the V1 reference.
function fmtHandwriting(
  value: string | null | undefined,
  processed = true,
): string {
  if (!processed) return YET_TO_PROCESS;
  if (value === null || value === undefined || value === "") return NOT_FOUND;
  const text = String(value).trim();
  // Capitalise whatever comes back rather than mapping known labels, so a new
  // label from a retrained classifier still displays sensibly instead of
  // falling through to "Not Found".
  return text.charAt(0).toUpperCase() + text.slice(1).toLowerCase();
}

// Visibility and handwritten area come only from the page-tag model. With the
// two-class model the page was classified but these were never measured.
const NOT_MEASURED = "Not Available";

/** Is Readable (2026-11-28, user; was Visibility): Yes / No from the is_readable column
 * (core-pipeline modules/ocr/readability.py). A page of an older run has none: its page-tag
 * visibility is shown as Yes / No (2026-11-29, user; was Visible / Not visible). */
/** A page whose Blank / Junk verdict is Blank ("Yes (Blank)"). */
function isBlankPage(page: Pick<ImagingPageResult, "blankOrJunk">): boolean {
  return /\bblank\b/i.test(String(page.blankOrJunk ?? ""));
}

function fmtReadability(
  page: Pick<ImagingPageResult, "isReadable" | "isVisible" | "readabilityRule" | "blankOrJunk">,
  processed = true,
): string {
  if (!processed) return YET_TO_PROCESS;
  // 2026-11-29 (user): a Blank page is Not Applicable, whatever stage 5 measured.
  if (isBlankPage(page)) return "Not Applicable";
  // Readability v2 (2026-11-28): R0 = a blank page, Not Applicable. Plain Yes / No, no review mark
  // (2026-11-29, user).
  if (page.readabilityRule === "R0") return "Not Applicable";
  if (page.isReadable === true || page.isReadable === false) return page.isReadable ? "Yes" : "No";
  if (page.isVisible === null || page.isVisible === undefined) return NOT_MEASURED;
  // 2026-11-29 (user): an older run's visibility reads Yes / No too.
  return page.isVisible ? "Yes" : "No";
}

/** Handwritten share of the page as a band; the model's exact figure is
 * not precise enough to show to a decimal. */
const HW_AREA_BANDS = [
  { below: 5, label: "Negligible (~0%)" },
  { below: 20, label: "Low (<10%)" },
  { below: 50, label: "Medium (~25%)" },
  { below: Infinity, label: "High (50% or higher)" },
] as const;
const HW_AREA_CHOICES = HW_AREA_BANDS.map((band) => band.label);

function fmtHandwrittenArea(value: number | null | undefined, processed = true): string {
  if (!processed) return YET_TO_PROCESS;
  if (value === null || value === undefined || Number.isNaN(value)) return NOT_MEASURED;
  return HW_AREA_BANDS.find((band) => value < band.below)!.label;
}

function fmtQualityTag(value: string | null | undefined, processed = true): string {
  if (!processed) return YET_TO_PROCESS;
  if (value === null || value === undefined || value === "") return NOT_FOUND;
  const text = String(value).trim();
  return text.charAt(0).toUpperCase() + text.slice(1).toLowerCase();
}

/** The L1s that carry a specialty (2026-11-01, user); every other page shows Not
 * Applicable. Mirrors SPECIALTY_FAMILIES in core-pipeline imaging_final. */
const SPECIALTY_FAMILIES = new Set([
  "progress note", "lab report", "discharge summary", "operative note", "procedure note",
]);
const NOT_APPLICABLE = "Not Applicable";

function fmtSpecialty(value: string | null | undefined, family: string | null, processed = true): string {
  if (!processed) return YET_TO_PROCESS;
  if (!family || !SPECIALTY_FAMILIES.has(family.trim().toLowerCase())) return NOT_APPLICABLE;
  return fmt(value, processed);
}

/** ``Family (Page Type)`` from the classifier. No parenthesis means the two names match. */
export function splitPageType(value: string | null | undefined): {
  family: string | null;
  subtype: string | null;
} {
  const raw = value == null ? "" : String(value).trim();
  if (!raw) return { family: null, subtype: null };
  const match = /^(.+?)\s+\((.+)\)\s*$/.exec(raw);
  if (!match) return { family: raw, subtype: raw };
  const family = match[1].trim();
  // "Lab Report (Diagnostic Study) (Others)": the lazy split leaves "Diagnostic Study) (Others";
  // read it back as "Diagnostic Study (Others)" (2026-11-15).
  let subtype = match[2].trim();
  if (subtype.includes(") (")) subtype = `${subtype.replace(/\)\s*\(/g, " (")})`;
  if (!family || !subtype) return { family: raw, subtype: raw };
  return { family, subtype };
}

/** "New (Doc 3)", "Last (Junk J1)" — the label only, no reason; Not Found outside a
 * document. A junk page has a label but no document number. */
function fmtDocument(page: ImagingPageResult): string {
  if (page.documentLabel) return page.documentLabel;
  if (page.documentSeq == null) return NOT_FOUND;
  const position = page.documentPosition ? page.documentPosition[0].toUpperCase() + page.documentPosition.slice(1) : "";
  return page.documentLabel || `${position} (Doc ${page.documentSeq})`;
}

/** The page's place in its encounter (2026-12-11, user): Start / Continue / End, counted over the
 * encounter's own pages -- an Additional page (after the note end) has none, so a note's End is its
 * last main page, not a trailing Additional page. A one-page encounter is "Start and End". */
export function encounterRole(
  page: ImagingPageResult,
  pages: readonly ImagingPageResult[],
): "Start" | "Continue" | "End" | "Start and End" | null {
  if (page.documentSeq == null) return null;
  if ((page.noteSection ?? "").trim().toLowerCase() === "additional") return null;
  const own = pages
    .filter((p) => p.documentSeq === page.documentSeq && (p.noteSection ?? "").trim().toLowerCase() !== "additional")
    .map((p) => p.pageNumber)
    .sort((a, b) => a - b);
  if (own.length === 0) return null;
  const first = own[0] === page.pageNumber;
  const last = own[own.length - 1] === page.pageNumber;
  if (first && last) return "Start and End";
  return first ? "Start" : last ? "End" : "Continue";
}

/** The encounter's one Sign Page (2026-12-11, user: "every encounter should have exactly one sign.
 * End first, first next"): the page whose Final signature survived (imaging_final keeps one per
 * encounter, the end first, else the first page); with none, continuity's note-end page. */
function isSignPage(page: ImagingPageResult, pages: readonly ImagingPageResult[]): boolean {
  if (page.documentSeq == null) return Boolean(page.isNoteEnd);
  const own = pages.filter((p) => p.documentSeq === page.documentSeq && !p.isDuplicate);
  const signed = own.filter((p) => p.finalProviderSignature === "Yes");
  if (signed.length) return signed.some((p) => p.pageNumber === page.pageNumber) && !page.isDuplicate;
  return Boolean(page.isNoteEnd);
}

/** Inside a Progress Note (or Operative Note) encounter: Main Section, Sign Page (the encounter's one
 * signed page, isSignPage) or Additional (2026-12-11, user). Null outside one. The Sign Page wins over
 * Additional: the signature that survives may sit on the encounter's last page. */
export function encounterSection(page: ImagingPageResult, pages: readonly ImagingPageResult[] = []): string | null {
  const section = (page.noteSection ?? "").trim().toLowerCase();
  if (!section) return null;
  if (isSignPage(page, pages.length ? pages : [page])) return "Sign Page";
  return section === "additional" ? "Additional" : "Main Section";
}

/** Additional Details' Continuation (2026-12-11, user): "Encounter #3 – Start · Main Section ·
 * Progress Note (CC/HPI)"; an Additional page reads "Encounter #3 · Additional · ..." with no
 * Start / Continue / End. A junk group keeps its own label ("New (Junk 4)"). */
function fmtContinuation(page: ImagingPageResult, pages: readonly ImagingPageResult[] = []): string {
  const doc = fmtDocument(page);
  if (page.documentSeq == null) return doc;
  if ((page.documentLabel ?? "").includes("(Junk ")) return doc;
  const role = encounterRole(page, pages.length ? pages : [page]);
  const section = encounterSection(page, pages);
  const parts = [role ? `Encounter #${page.documentSeq} – ${role}` : `Encounter #${page.documentSeq}`];
  if (section) parts.push(section);
  const type = (page.finalPageType || page.pageType || "").trim();
  if (type) parts.push(type);
  let text = parts.join(" · ");
  if (page.sharedStart && role) text += " (also ends the previous encounter)";
  return text;
}

/** 2026-12-13 (user): a three-level type shows its L1 / L2 as the Page Type and the part in
 * brackets as the Subtype -- "Lab Report" + "Diagnostic Study (Echocardiogram Report)" reads
 * "Lab Report / Diagnostic Study" + "Echocardiogram Report". Display only: matching reads the stored
 * parts. */
function shownParts(
  family: string | null | undefined,
  subtype: string | null | undefined,
  documentType?: string | null,
): { family: string | null; subtype: string | null } {
  const inner = /^(.+?)\s*\((.+)\)\s*$/.exec((subtype ?? "").trim());
  if (!family || !inner) return { family: family ?? null, subtype: subtype ?? null };
  const leaf = inner[2].trim();
  // 2026-12-20 (user: "Visual EKG Report - Can the frontend show as Graph instead of Report"): a Visual page's
  // Diagnostic Study report shows as its graph. Display only: the stored type and the GT match keep "Report"
  // (a GT "EKG Graph" already matches the EKG Report).
  const graph =
    String(documentType ?? "").trim().toLowerCase() === "visual" && inner[1].trim() === "Diagnostic Study"
      ? leaf.replace(/\bReport$/, "Graph")
      : leaf;
  return { family: `${family} / ${inner[1].trim()}`, subtype: graph };
}

function fmtPageType(value: string | null | undefined, processed = true): string {
  if (!processed) return YET_TO_PROCESS;
  if (value === null || value === undefined || value === "") return NOT_FOUND;
  return spellCodeable(String(value));
}

function fmtCodeable(
  value: string | null | undefined,
  pageType: string | null | undefined,
  processed = true,
): string {
  if (!processed) return YET_TO_PROCESS;
  const label = value != null && String(value).trim() !== "" ? String(value).trim() : "";
  if (label) return displayCodeable(label);
  const pt = pageType != null ? String(pageType).trim() : "";
  if (!pt || pt === "Not Available") return NOT_FOUND;
  return NOT_FOUND;
}

type CompareRow = {
  id: string;
  label: string;
  extracted: string;
  /** Admins (2026-12-09, user): Extracted as each X-Extracted mode returns it, shown as
   * Extracted (raw) and Extracted (LLM). Display only: ``extracted`` stays what the marks read. */
  extractedModes?: { raw: string; llm: string; llmChecked: boolean };
  /** 2026-12-12 (overhaul): Final (LLM) -- the row's value with the LLM's Final answers; ``checked``
   * when the LLM answered this row's question (else the Final value, plain). */
  finalLlm?: { value: string; checked: boolean; sent?: boolean; grey?: boolean; greySent?: boolean };
  /** 2026-12-13 (user: "match and tick on Final (LLM)"): the value the marks score -- the Final (LLM)
   * value where the LLM answered the row, else Final (``processed``). */
  scored?: string;
  processed: string;
  confidence: string;
  /** Ground-truth comparison; omit for fields the client sheet has no column for. */
  truth?: GtBit[];
  /** Closed set. A wrong review picks one of these; other fields take typed text. */
  choices?: readonly string[];
  /** Ground truth is only Yes or No: whether Final has a value. */
  presence?: boolean;
  /** Shown as Not Found. The stored value is kept and used elsewhere. */
  fixedNa?: boolean;
  /** A ground-truth cell that only reads this (no entry yet), e.g. "Not Available". */
  fixedText?: string;
  /** Page Subtype: its options are the L2s of the L1 in this row's ground truth (every L2
   * until one of ours is there). */
  l2Of?: string;
  /** This row has no ground-truth cell. */
  noGroundTruth?: boolean;
  /** Show the value, but not a tick or cross. */
  noMark?: boolean;
  /** No algorithm value is offered in the Ground Truth cell (a Page Subtype that does not fit the Page Type). */
  noOffer?: boolean;
  /** 2026-12-17 (user): the page is a Duplicate (Yes) on both sides -- not scored, every field ticked. */
  bothDuplicate?: boolean;
  /** A required label. Shown solid. Other empty labels stay faint. */
  key?: boolean;
  /** Shown on the right of Extracted and Final. Not part of the compared value. */
  note?: string;
  /** The ground-truth cell spans this many rows (Page Type + Page Subtype share one). */
  gtRowSpan?: number;
  /** The row above's ground-truth cell covers this row. */
  gtHidden?: boolean;
  /** Custom scoring of the ground truth (default: ``enteredMark`` on Extracted / Final). */
  compare?: (truth: string) => "match" | "partial" | "mismatch" | null;
  /** A blank (or NA) label expects no value: no Extracted value is a tick, one is a cross,
   * as in the accuracy report. Set on DOS rows of a page whose ground truth has no date. */
  blankIsNone?: boolean;
  /** Shown in place of the ground truth (Page Type on a Blank / Junk or duplicate page:
   * Not Found). */
  truthShown?: string;
  /** Display only: how a value in this row reads on screen (Extracted, Final and the
   * ground truth). Scoring and saving use the value itself. */
  shown?: (value: string) => string;
};

const BLANK_JUNK_CHOICES = ["Yes (Blank)", "Yes (Junk)", "No"] as const;

/** The pipeline's junk page types (blank_junk SUBTYPE_DB), folded: a Junk pick keeps one. */
const JUNK_PAGE_TYPES = new Set(
  ["Others", "Letter/Fax", "Cover Page", "Invoice", "Instructions", "Record Request/Transmittal"].map((t) => t.toLowerCase()),
);

/** Blank / Junk on the page view: any Yes against any Yes is a tick (Yes (Junk) against Yes
 * (Blank) included), No against No a tick; otherwise a cross. The tick reads the Final value
 * alone (2026-12-09, user: "put a tick basis the final"; was "!" when only Extracted was right). */
function blankJunkCompare(_extracted: string, final: string) {
  const side = (value: string): "yes" | "no" | null => {
    const text = value.trim().toLowerCase();
    if (text.startsWith("yes")) return "yes";
    if (text.startsWith("no")) return "no";
    return null;
  };
  return (truth: string): "match" | "partial" | "mismatch" | null => {
    const expected = side(truth);
    if (!expected) return null;
    const got = side(final);
    return got === expected ? "match" : "mismatch";
  };
}
/** The merged Page Type / Page Subtype ground truth takes either kind of name. */
const PAGE_TYPE_AND_SUBTYPE_CHOICES = [...new Set([...PAGE_TYPE_CHOICES, ...PAGE_SUBTYPE_CHOICES])];
// 2026-12-16 (user): Is Duplicate is Yes / No / Not Found (Partial dropped from the choices; a stored Partial still
// reads as No, and Not Found scores as No, as in the accuracy report).
const DUPLICATE_CHOICES = ["Yes", "No", "Not Found"] as const;
// Codable or Non-Codable only (2026-10-27, user): no Not Sure, no Discharge.
const CODEABLE_CHOICES = ["Codable", "Non-Codable"] as const;
const TYPE_CHOICES = ["Printed", "Handwritten", "Form", "Visual", "Blank"] as const;
/** The page quality grades (ocr_quality_results.quality_tag). */
const QUALITY_CHOICES = ["High", "Medium", "Low"] as const;

/** Page type; a page classified before document type existed shows its old label. Stage 1's
 * Blank on a page the Final verdict does not call Blank reads Printed (2026-11-20, user: the
 * page has text, so it is not blank). */
function pageTypeOf(page: ImagingPageResult): string | null {
  const type = page.documentType || page.handwrittenOrPrinted || null;
  if (type && type.trim().toLowerCase() === "blank" && !/blank/i.test(page.blankOrJunk ?? "")) return "Printed";
  return type;
}
const YES_NO_CHOICES = ["Yes", "No"] as const;
const VISIBILITY_CHOICES = ["Yes", "No"] as const;
// An empty ground-truth cell reads "Not Found"; typing it (or NA) clears the cell.
const CLEARED_ENTRY = new Set(["", "na", "n/a", "not found", "not available"]);
const PLACEHOLDER_ENTRY = new Set(["yet to process"]);
const NOT_AVAILABLE_ENTRY = "Not Available";
const ORIENTATION_CHOICES = ["0°", "90°", "180°", "270°"] as const;
/** Lists shorter than this show every option under the input; longer ones drop down
 * and narrow as you type (2026-10-26, user). */
const INLINE_OPTIONS_BELOW = 10;
/** A ground truth every Page Details cell takes (2026-10-26, user): the pipeline rightly
 * skipped the field on this page (a blank page has no DOS, a junk page no provider). */
const SKIPPED_ENTRY = "Skipped";
/** Labels, not values: an empty one reads Not Available, every other Not Found
 * (2026-10-27, user). */
const NOT_AVAILABLE_FIELDS = new Set(["page_type", "page_subtype", "specialty", "encounter", "quality"]);

/** Yes or No; no signature found is No (2026-10-27, user). */
const SIGNATURE_FIELDS = new Set(["electronic_signature"]);

function emptyLabel(fieldId: string): string {
  if (SIGNATURE_FIELDS.has(fieldId)) return "No";
  return NOT_AVAILABLE_FIELDS.has(fieldId) ? NOT_AVAILABLE_ENTRY : NOT_FOUND;
}

/** "New Type" / "New Subtype" / "New Specialty" for a typed value none of the listed
 * ones match; it is still saved (2026-10-27, user). */
function newEntryWarning(fieldId: string, value: string, options: readonly string[]): string | null {
  const open = ENTRY_RULES[fieldId]?.open;
  const text = value.trim();
  if (!open || !text || CLEARED_ENTRY.has(text.toLowerCase())) return null;
  const known = (part: string) => exactOption(part, options) || exactOption(part, ENTRY_RULES[fieldId]?.choices ?? []);
  // Several credentials: each one is checked.
  const parts = ENTRY_RULES[fieldId]?.multi ? text.split(/[,|]/).map((part) => part.trim()).filter(Boolean) : [text];
  return parts.every((part) => known(part)) ? null : open;
}

function exactOption(value: string, options: readonly string[]): string | null {
  const folded = value.trim().toLowerCase();
  return options.find((option) => option.toLowerCase() === folded) ?? null;
}

function canonicalDate(value: string): string | null {
  const shown = displayIsoDates(value.trim());
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(shown);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const date = new Date(Date.UTC(year, month - 1, day));
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) {
    return null;
  }
  return shown;
}

function canonicalDegrees(value: string): string | null {
  const text = value.trim().replace(/°$/, "").trim();
  if (!/^-?\d+(\.\d+)?$/.test(text)) return null;
  const angle = Number(text);
  if (!Number.isFinite(angle) || angle < -360 || angle > 360) return null;
  return `${text}°`;
}

function canonicalLabel(value: string): string | null {
  const text = value.trim();
  if (PLACEHOLDER_ENTRY.has(text.toLowerCase())) return null;
  return text;
}

type EntryRule = {
  presence?: boolean;
  /** Letters typed before a long list's matches drop down (default 2). */
  minChars?: number;
  /** Several values, comma-separated: the matches are for the one being typed. */
  multi?: boolean;
  choices?: readonly string[];
  /** Any text is taken; one not in ``choices`` shows this warning (2026-10-27, user). */
  open?: string;
  kind?: "date" | "degrees" | "text";
};

const ENTRY_RULES: Record<string, EntryRule> = {
  name: { presence: true },
  dob: { presence: true },
  member_id: { presence: true },
  electronic_signature: { presence: true },
  handwriting: { choices: TYPE_CHOICES },
  mirrored: { choices: YES_NO_CHOICES },
  blank_junk: { choices: BLANK_JUNK_CHOICES },
  duplicate: { choices: DUPLICATE_CHOICES },
  // The menu offers our L1s; a client label or older name saved before still validates.
  page_type: { choices: [...PAGE_L1_CHOICES, ...GT_PAGE_TYPE_LABELS, ...PAGE_TYPE_AND_SUBTYPE_CHOICES], open: "New Type" },
  page_subtype: { choices: PAGE_L2_ALL, open: "New Subtype" },
  specialty: { choices: SPECIALTY_CHOICES, open: "New Specialty" },
  codeable: { choices: CODEABLE_CHOICES },
  encounter: { choices: ENCOUNTER_TYPE_CHOICES },
  quality: { choices: QUALITY_CHOICES },
  visibility: { choices: VISIBILITY_CHOICES },
  dos_from: { kind: "date" },
  dos_to: { kind: "date" },
  orientation: { kind: "degrees" },
  // Any text (2026-10-27, user).
  tilt: { kind: "text" },
  handwritten_area: { choices: HW_AREA_CHOICES },
  provider_name: { kind: "text" },
  // The master list after one letter; several credentials, any text (2026-10-27, user).
  provider_credentials: { kind: "text", choices: CREDENTIAL_CHOICES, open: "New Credential", minChars: 1, multi: true },
};

/** A listed choice, a real date, angle, or percent. Blank clears the cell. */
/** Yes / No / Not Found are three answers here (2026-10-28, user). */
const MEMBER_FIELDS = new Set(["name", "dob", "member_id"]);

function normalizeEntry(id: string, value: string): string | null {
  if (SIGNATURE_FIELDS.has(id) && CLEARED_ENTRY.has(value.trim().toLowerCase())) return "No";
  if (MEMBER_FIELDS.has(id) && value.trim().toLowerCase() === "not found") return NOT_FOUND;
  if (CLEARED_ENTRY.has(value.trim().toLowerCase())) return "";
  if (value.trim().toLowerCase() === "skipped") {
    // No Skipped on the Member / Provider rows: a member field is Not Found, the signature No.
    if (MEMBER_FIELDS.has(id)) return NOT_FOUND;
    if (SIGNATURE_FIELDS.has(id)) return "No";
    // No Skipped anywhere (2026-11-14, user): an empty cell.
    return "";
  }
  const rule = ENTRY_RULES[id];
  if (!rule) return value.trim();
  if (rule.presence) return exactOption(value, YES_NO_CHOICES);
  if (rule.choices) return exactOption(value, rule.choices) ?? (rule.open ? canonicalLabel(value) : null);
  if (rule.kind === "date") return canonicalDate(value);
  if (rule.kind === "degrees") return canonicalDegrees(value);
  return canonicalLabel(value);
}

/** 2026-11-06 (user): no validation in the ground-truth entry -- it blocked reviewers. A value
 * the rules do not recognise is saved as typed; Page Subtype is optional. */

function saveErrorMessage(err: unknown): string {
  const raw = err instanceof Error ? err.message : "";
  try {
    const parsed = JSON.parse(raw) as { detail?: string };
    if (parsed.detail) return parsed.detail;
  } catch {
    /* response was plain text */
  }
  return raw || "Could not save ground truth";
}

/** Ground-truth text that means "nothing here" (as the backend's clean_label). */
const GT_EMPTY = new Set(["", "na", "n/a", "not found", "not available"]);

function cleanGt(value: string | null | undefined): string | null {
  const text = (value ?? "").trim();
  if (GT_EMPTY.has(text.toLowerCase())) return null;
  return text;
}

function yesNo(value: string | null | undefined): "yes" | "no" | null {
  const folded = (value ?? "").trim().toLowerCase();
  if (folded === "yes" || folded === "y" || folded === "true") return "yes";
  if (folded === "no" || folded === "n" || folded === "false") return "no";
  return null;
}

/** page_ground_truth.is_visible holds Yes / No; the cell offers Is Readable Yes / No
 * (2026-11-28, user: was Visible / Not visible). */
function visibilityLabel(value: string | null | undefined): string {
  const side = yesNo(value);
  if (side === "yes") return "Yes";
  if (side === "no") return "No";
  return (value ?? "").trim();
}

function visibilityStored(shown: string): string | null {
  const text = cleanGt(shown);
  if (!text) return null;
  const folded = text.toLowerCase();
  if (folded === "yes" || folded === "high" || folded === "visible" || folded === "good visibility") return "Yes";
  if (folded === "no" || folded === "low" || folded === "not visible" || folded === "bad visibility") return "No";
  return text;
}

function rotationLabel(value: string | null | undefined): string {
  const text = (value ?? "").trim().replace(/°$/, "");
  if (!text) return "";
  return /^-?\d+(\.\d+)?$/.test(text) ? `${text}°` : text;
}

/** The form's Is Blank or Junk: an invoice is a Main page, not Junk (2026-11-14). */
function blankJunkLabel(gt: PageGroundTruth | null | undefined): string {
  return gt ? blankJunkTruth(gt) ?? "" : "";
}

function blankJunkStored(shown: string): Pick<PageGroundTruth, "blankPage" | "junkPage" | "isInvoice"> {
  const text = cleanGt(shown);
  if (!text) return { blankPage: null, junkPage: null, isInvoice: null };
  const folded = text.toLowerCase();
  if (folded.includes("blank")) return { blankPage: "Yes", junkPage: "No", isInvoice: "No" };
  if (folded.includes("junk")) return { blankPage: "No", junkPage: "Yes", isInvoice: "No" };
  if (folded === "no") return { blankPage: "No", junkPage: "No", isInvoice: "No" };
  return { blankPage: text, junkPage: null, isInvoice: null };
}

/** Values already stored for this page. Empty string displays as Not Found. */
function storedGroundTruth(gt: PageGroundTruth | null | undefined): Record<string, string> {
  // The ground-truth page type lives in the Encounter Type column (Page Type: fallback).
  const pageType = cleanGt(gt?.encounterType) ?? cleanGt(gt?.pageType) ?? "";
  const stored: Record<string, string> = {
    name: presenceStored(gt?.memberName),
    dob: presenceStored(gt?.memberDob),
    member_id: presenceStored(gt?.memberId),
    // Several values (stored comma separated) show as "1. A" / "2. B" (2026-11-14, user).
    provider_name: numberedList(gt?.renderingProvider),
    provider_credentials: numberedList(gtCredentials(gt)),
    electronic_signature: gtSignature(gt),
    visibility: visibilityLabel(gt?.isVisible),
    handwritten_area: (gt?.handwrittenPct ?? "").trim(),
    quality: (gt?.quality ?? "").trim(),
    orientation: rotationLabel(gt?.rotation),
    tilt: (gt?.tilt ?? "").trim(),
    encounter: (gt?.encounterLabel ?? "").trim(),
    mirrored: (gt?.mirrored ?? "").trim(),
    handwriting: (gt?.printedOrHandwritten ?? "").trim(),
    duplicate: (gt?.isDuplicate ?? "").trim(),
    note_section: (gt?.noteSection ?? "").trim(),
    dos_from: (gt?.dosFrom ?? "").trim(),
    dos_to: (gt?.dosTo ?? "").trim(),
    blank_junk: blankJunkLabel(gt),
    page_type: spellCodeable(pageType),
    page_subtype: (gt?.pageSubtype ?? "").trim(),
    specialty: (gt?.specialty ?? "").trim(),
    codeable: spellCodeable((gt?.codeable ?? "").trim()),
  };
  // An uploaded NA is an empty cell: it shows as Not Found and is not scored.
  return Object.fromEntries(Object.entries(stored).map(([id, value]) => [id, cleanGt(value) ?? ""]));
}

function groundTruthBody(
  page: ImagingPageResult,
  values: Record<string, string>,
): PageGroundTruth {
  const pageType = cleanGt(values.page_type);
  return {
    pageNumber: page.pageNumber,
    sourcePageId: page.fileName,
    // Skipped and an empty cell are saved as Not Found for the member fields (2026-11-14, user).
    memberName: memberStored(values.name) || null,
    memberDob: memberStored(values.dob) || null,
    memberId: memberStored(values.member_id) || null,
    // Free text, not matched; several signers' "1. Dr A" / "2. Dr B" as "Dr A, Dr B" (2026-11-14).
    renderingProvider: signerList(values.provider_name) || null,
    // Yes / No only (2026-11-14, user): an old Skipped is saved as No.
    providerSignature: presenceStored(values.electronic_signature) === SKIPPED_ENTRY
      ? "No"
      : presenceStored(values.electronic_signature) || null,
    // The credentials, or Not Found (2026-11-14, user); "1. MD" / "2. NP" lines as "MD, NP".
    providerCredentials: credentialList(values.provider_credentials),
    isVisible: visibilityStored(values.visibility ?? ""),
    handwrittenPct: cleanGt(values.handwritten_area),
    quality: cleanGt(values.quality),
    tilt: cleanGt(values.tilt),
    encounterLabel: cleanGt(values.encounter),
    mirrored: cleanGt(values.mirrored),
    printedOrHandwritten: cleanGt(values.handwriting),
    isDuplicate: cleanGt(values.duplicate),
    noteSection: cleanGt(values.note_section),
    rotation: cleanGt((values.orientation ?? "").replace(/°$/, "")),
    // Page type ground truth is stored in Encounter Type (what accuracy reads).
    encounterType: pageType,
    dosFrom: cleanGt(values.dos_from),
    dosTo: cleanGt(values.dos_to),
    ...blankJunkStored(values.blank_junk ?? ""),
    // Page Type Invoice is an invoice (2026-11-14, user).
    ...(/^invoice\b/i.test(pageType ?? "") ? { isInvoice: "Yes" } : {}),
    // The client sheet's Page Type column is Accept / Unaccept, not a page type: kept as
    // loaded. A page with none gets the page type, as before.
    pageType: cleanGt(page.groundTruth?.pageType) ?? pageType,
    codeable: cleanGt(values.codeable),
    pageSubtype: cleanGt(values.page_subtype),
    specialty: cleanGt(values.specialty),
    pageSequence: page.groundTruth?.pageSequence ?? null,
  };
}

/** A page's QA values by Page Details row id (every Ground Truth field), from its QA entry. */
function qaStoredValues(qa: QaPage | null | undefined): Record<string, string> {
  return Object.fromEntries(
    Object.keys(storedGroundTruth(null)).map((id) => [id, String(qa?.[qaKey(id)] ?? "").trim()]),
  );
}

/** 2026-11-25 (user): a page's QA entry as its ground truth, for the Accuracy view's QA
 * scoring -- the same conversion a Ground Truth save makes. A member name / DOB / ID the QA
 * gave as a value (not Yes / No) means "found on the page": Yes. */
export function qaGroundTruth(page: ImagingPageResult, qa: QaPage): PageGroundTruth {
  const values = qaStoredValues(qa);
  for (const id of ["name", "dob", "member_id"]) {
    const value = values[id];
    if (value && !yesNo(value) && !["not found", "skipped"].includes(value.toLowerCase())) values[id] = "Yes";
  }
  return groundTruthBody({ ...page, groundTruth: null }, values);
}

/** Fields the save request actually writes. */
const PERSISTED_GT = new Set([
  "name",
  "dob",
  "member_id",
  "orientation",
  "dos_from",
  "dos_to",
  "blank_junk",
  "page_type",
  "codeable",
  "provider_name",
  "provider_credentials",
  "electronic_signature",
  "page_subtype",
  "specialty",
  "quality",
  "tilt",
  "encounter",
  "mirrored",
  "handwriting",
  "duplicate",
  "visibility",
  "handwritten_area",
  "note_section",
]);

const UNCOMPARED = new Set(["", "na", "n/a", "not found", "not available", "yet to process", "skipped"]);

/** The pipeline's value offered as the ground truth on a page nobody has labelled. */
/** What an unsaved ground-truth cell shows and saves by default: the algorithm's value ("" for its Not Found). */
function defaultTruth(row: CompareRow): string {
  if (row.noOffer) return "";
  // 2026-12-21 (user: "why tick if final no match?"): the value the view scores (Final (LLM) / Client), not Final's.
  const shown = row.scored ?? row.processed;
  const memberSide = /\((yes|no)\)$/i.exec(shown.trim())?.[1];
  const processedSide = memberSide ? yesNo(memberSide) : yesNo(shown);
  // A member field the algorithm found nothing for is Not Found, not No (2026-10-28 rule; 2026-12-16).
  if (row.presence && MEMBER_FIELDS.has(row.id) && !processedSide && !valueFound(shown)) return NOT_FOUND;
  return row.presence
    ? (processedSide ? processedSide === "yes" : valueFound(shown)) ? "Yes" : "No"
    : confirmedValue(shown);
}

function confirmedValue(processed: string): string {
  // "Yes (to page 4)" is offered as the ground-truth choice "Yes".
  // A member value's "(Yes)" / "(No)" (is it the manifest member) is not part of it: the QA
  // column offers "Brown Scott", not "Brown Scott (Yes)" (2026-11-25).
  const text = processed.trim().replace(/\s*\(to page [^)]*\)$/i, "").replace(/\s*\((yes|no)\)$/i, "");
  if (!text || text === YET_TO_PROCESS || text === SKIPPED || text === NOT_FOUND) return "";
  return text;
}

function presenceStored(value: string | null | undefined): string {
  const side = yesNo(value);
  if (side === "yes") return "Yes";
  if (side === "no") return "No";
  // Member Name / DOB / ID: Not Found (none on the page) is its own answer, not No
  // (2026-10-28, user); Skipped is kept too.
  const folded = (value ?? "").trim().toLowerCase();
  if (folded === "not found") return NOT_FOUND;
  if (folded === "skipped") return SKIPPED_ENTRY;
  return "";
}

/** Provider Credentials as stored (2026-11-14, user): several signers' numbered lines
 * ("1. MD", "2. NP") become one list "MD, NP"; none is Not Found. The backend does the same. */
/** "A, B" (as stored) shown as "1. A" / "2. B", one per line; a single value as it is. */
function numberedList(value: string | null | undefined): string {
  const parts = (value ?? "").split(",").map((part) => part.trim()).filter(Boolean);
  return parts.length > 1 ? parts.map((part, i) => `${i + 1}. ${part}`).join("\n") : parts[0] ?? "";
}

function credentialList(value: string | null | undefined): string {
  return signerList(value) || NOT_FOUND;
}

/** "1. Dr A" / "2. Dr B" (several signers, as the pipeline shows them) as "Dr A, Dr B";
 * Not Found / Skipped lines dropped, a repeat kept once; "" when nothing is left. */
function signerList(value: string | null | undefined): string {
  const kept: string[] = [];
  for (const line of (value ?? "").split(/\r?\n/)) {
    for (const raw of line.split(/(?:^|(?<=\s))\d+\.\s+/)) {
      const part = raw.replace(/^[\s,;|]+|[\s,;|]+$/g, "");
      if (part && cleanGt(part) && part.toLowerCase() !== "skipped" && !kept.includes(part)) kept.push(part);
    }
  }
  return kept.join(", ");
}

/** Member Name / DOB / ID: Yes / No / Not Found. Skipped and an empty cell are Not Found
 * (2026-11-14, user). */
function memberStored(value: string | null | undefined): string {
  const stored = presenceStored(value);
  return stored === SKIPPED_ENTRY || !stored ? NOT_FOUND : stored;
}

function valueFound(processed: string): boolean {
  const fold = (raw: string) => displayIsoDates(raw).trim().toLowerCase().replace(/\s+/g, " ");
  return !UNCOMPARED.has(fold(processed));
}

/** Tick when the entered ground truth matches Final.
    ! when Final misses and Extracted matches. X when neither matches.
    Yes/No fields tick when Yes agrees with a found value, or No agrees with none. */
function groundTruthMark(
  processed: string,
  truth: string,
  presence = false,
  member = false,
): "match" | "mismatch" | null {
  const skipped = (raw: string) => raw.trim().toLowerCase() === "skipped";
  if (skipped(truth)) return skipped(processed) ? "match" : "mismatch";
  // 2026-12-16 (user: "For member id it is not changing value of x, tick accordingly.. always showing tick"):
  // Member Name / DOB / ID are Yes (the member's), No (someone else's) or Not Found (none), as the accuracy
  // report scores them (accuracy.ts memberTruth / memberPipeline) -- Not Found was not compared at all.
  if (presence && member) {
    const folded = truth.trim().toLowerCase();
    const truthSide = folded === "not found" ? "not_found" : yesNo(truth);
    if (!truthSide) return null;
    const marks = [...processed.matchAll(/\((yes|no)\)/gi)].map((m) => m[1].toLowerCase());
    const own = yesNo(processed);
    const pipeSide = !valueFound(processed)
      ? "not_found"
      : own ?? (marks.length ? (marks.includes("yes") ? "yes" : "no") : "yes");
    return truthSide === pipeSide ? "match" : "mismatch";
  }
  if (presence) {
    const side = yesNo(truth);
    if (!side) return null;
    const processedSide = yesNo(processed);
    // 2026-12-12 (user): a member value carries its own mark -- "(Yes)" the manifest member's,
    // "(No)" someone else's. Values all marked "(No)" are No, as accuracy.ts scores them
    // (Member ID "Account Number: 1414591 (No) / Payer ID: 95202 (No)" against No is a match).
    const marks = [...processed.matchAll(/\((yes|no)\)/gi)].map((m) => m[1].toLowerCase());
    const found = processedSide
      ? processedSide === "yes"
      : marks.length
        ? marks.includes("yes")
        : valueFound(processed);
    return (side === "yes") === found ? "match" : "mismatch";
  }
  const fold = (raw: string) => displayIsoDates(raw).trim().toLowerCase().replace(/\s+/g, " ");
  const entered = fold(truth);
  if (UNCOMPARED.has(entered)) return null;
  const final = fold(processed);
  if (UNCOMPARED.has(final)) return "mismatch";
  return entered === final ? "match" : "mismatch";
}

/** 2026-11-25 (user): the QA Ground Truth's tick / cross. A QA sheet writes values its own way,
 * so each side is folded first: a member's "(Yes)" / "(No)" dropped, a date as YYYY-MM-DD
 * (9/3/1942 = 1942-09-03), a name as its words in any order, an ID by its letters and digits
 * (35895257 matches "MRN: 35895257"). Final or Extracted matching is a match, as for Ground
 * Truth; a row with its own scoring (Page Type) uses it. Empty QA: no mark. */
function qaMark(row: CompareRow, qa: string): "match" | "partial" | "mismatch" | null {
  const value = qa.trim();
  if (!value || row.noMark || row.noGroundTruth) return null;
  if (row.compare) return row.compare(value);
  if (row.presence && yesNo(value)) return enteredMark(row.extracted, row.scored ?? row.processed, value, true);
  const date = (raw: string): string | null => {
    const iso = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(raw);
    if (iso) return `${iso[1]}-${iso[2].padStart(2, "0")}-${iso[3].padStart(2, "0")}`;
    const us = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(raw);
    return us ? `${us[3]}-${us[1].padStart(2, "0")}-${us[2].padStart(2, "0")}` : null;
  };
  const fold = (raw: string): string => {
    const text = raw.replace(/\s*\((yes|no)\)\s*$/i, "").trim();
    const asDate = date(text);
    if (asDate) return asDate;
    return text.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim().split(" ").sort().join(" ");
  };
  const idCore = (raw: string) => raw.toLowerCase().replace(/[^a-z0-9]/g, "");
  const same = (pipeline: string): boolean => {
    if (!valueFound(pipeline)) return false;
    if (row.id === "member_id") {
      const a = idCore(value);
      return a !== "" && pipeline.split("|").some((part) => {
        const b = idCore(part.replace(/\s*\((yes|no)\)\s*$/i, ""));
        return b !== "" && (b === a || b.endsWith(a) || a.endsWith(b));
      });
    }
    return fold(pipeline) === fold(value);
  };
  const qaNone = !valueFound(value);
  const scored = row.scored ?? row.processed;
  if (qaNone) return !valueFound(scored) ? "match" : "mismatch";
  if (scoreExtractedOnly()) return same(row.extracted) ? "match" : "mismatch";
  if (same(scored) || (!scoreFinalOnly() && same(row.extracted))) return "match";
  return "mismatch";
}

function enteredMark(
  extracted: string,
  final: string,
  truth: string,
  presence: boolean,
  member = false,
): "match" | "partial" | "mismatch" | null {
  // Either the Final or the Extracted value matching is a match (2026-10-26, user); the
  // client's copy scores the Final alone (2026-10-27, user).
  // 2026-11-30 (user): Only E -- the Extracted value alone.
  if (scoreExtractedOnly()) return groundTruthMark(extracted, truth, presence, member);
  const againstFinal = groundTruthMark(final, truth, presence, member);
  if (againstFinal !== "mismatch" || scoreFinalOnly()) return againstFinal;
  return groundTruthMark(extracted, truth, presence, member) === "match" ? "match" : "mismatch";
}

/** Rows still marked on a page both sides call Blank / Junk (2026-11-19, user): the verdict
 * itself and Codability (a Blank / Junk page is Non-Codable). */
// 2026-12-23 (user: "For orientation show a tick even in blank junk pages"; "only Blank junk and orientation. rest
// can be shown in page details"): Blank / Junk and Text Orientation only -- the values still show, unmarked.
const MARKED_ON_BLANK_JUNK = new Set(["blank_junk", "orientation"]);
/** 2026-12-24 (user: "Invoice pages only Page type, DOS and Orientation to be compared"). */
const MARKED_ON_INVOICE = new Set(["page_type", "dos_from", "dos_to", "orientation"]);

/** Text Orientation's mark: the ground truth and the page's angle as quarter turns (0 / 90 / 180 / 270); 90 against
 * 270 is "!" here, a match in accuracy and confidence analysis (2026-12-23, user). A ground truth that is no quarter turn (a typo, a tilt) gets no mark. */
function orientationCompare(angle: number | null | undefined): (truth: string) => "match" | "partial" | "mismatch" | null {
  const turn = (value: number) => ((Math.round(value / 90) * 90 % 360) + 360) % 360;
  return (truth: string) => {
    const text = truth.trim().replace(/°$/, "");
    const folded = text.toLowerCase();
    const expected = !text || folded === "na" || folded === "n/a" || folded === "not found" || folded === "not applicable"
      ? 0 : Number(text);
    if (!Number.isFinite(expected) || Math.round(expected) % 90 !== 0) return null;
    const a = turn(expected);
    const b = turn(angle ?? 0);
    const sideways = (t: number) => t === 90 || t === 270;
    // 2026-12-23 (user: "In page detail 90 and 270 show with ! and not tick"; accuracy still scores them a match).
    return a === b ? "match" : sideways(a) && sideways(b) ? "partial" : "mismatch";
  };
}

function shownOf(row: CompareRow, value: string): string {
  return row.shown ? row.shown(value) : value;
}

function CompareSection({
  title,
  rows,
  editingId,
  focusId = null,
  values,
  onCommit,
  onAccept,
  onCancel,
  onDraft,
  onStartEdit,
  onMove,
  saving,
  verdicts,
  toolbar,
  compact = false,
  withTruth = true,
  readOnly = false,
  offered,
  problems,
  marksOff = false,
  invoiceMarks = false,
  qaMode = false,
  truthValues,
}: {
  title: string;
  rows: CompareRow[];
  /** The testing user (2026-11-25): Ground Truth read only (``truthValues``), and the editable
   * column is QA Ground Truth (``values`` are the page's QA values). */
  qaMode?: boolean;
  truthValues?: Record<string, string>;
  /** The page is Blank / Junk on both sides: no marks but on the Blank / Junk row. */
  marksOff?: boolean;
  /** 2026-12-24 (user): a page the algorithm tagged Invoice is marked on Page Type, DOS and Orientation only. */
  invoiceMarks?: boolean;
  editingId: string | null;
  /** 2026-12-15 (user): the field the keys are on, not open (Tab / arrows move it, Enter opens it). */
  focusId?: string | null;
  values: Record<string, string>;
  onCommit: (id: string, value: string) => void;
  onAccept: (id: string, value: string) => void;
  onCancel: () => void;
  onDraft: (value: string) => void;
  onStartEdit: (id: string) => void;
  /** Tab / Shift+Tab in an editor (2026-12-15, user): keep the change, edit the next / previous field. */
  onMove?: (id: string, value: string | null, dir: 1 | -1, open?: boolean) => void;
  saving: boolean;
  verdicts: Record<string, "accept" | "enter">;
  toolbar?: ReactNode;
  /** The fullscreen pane: Field / Extracted / Final / Ground Truth side by side, no gap.
   * Editable like the side pane (2026-10-28, user). */
  compact?: boolean;
  /** Compact and read only: false drops the Ground Truth column (the page has none). */
  withTruth?: boolean;
  /** The chart is marked Reviewed: the ground truth shows, nothing to edit. */
  readOnly?: boolean;
  /** Filled while rendering: the pipeline value each untouched cell offers (saved on Save). */
  offered?: { current: Record<string, string> };
  /** Field id -> what is inconsistent about the reviewer's entry, shown under it. */
  problems?: Record<string, string>;
}) {
  const truthColumn = !compact || withTruth || !readOnly;
  // 2026-11-25 (user): the testing user's QA Ground Truth, read only, after Ground Truth.
  const qa = useContext(QaTruthContext);
  // The client's copy: no Extracted column, and Final is headed Algorithm.
  const finalOnly = useContext(ClientViewContext);
  const finalHeading = finalOnly ? "Algorithm" : "Final";
  // Admins only (2026-12-09, user): Extracted (raw) and Extracted (LLM) side by side, before
  // Final. The tick reads Final.
  const modes = !finalOnly && rows.some((row) => row.extractedModes);
  // 2026-12-12 (user): Final (LLM) after Final on every page (admins; the client's Final is it).
  const llmFinal = !finalOnly;
  // 2026-12-16 (user): from the Accuracy page's Client view the LLM column is Client (only DOS and Blank / Junk).
  const llmHeading = chartViewIsClient() ? "Client" : "Final (LLM)";
  const extractedHeads = modes ? (
    <>
      <th scope="col">Extracted</th>
      <th scope="col">Extracted (LLM)</th>
    </>
  ) : (
    <th scope="col">Extracted</th>
  );
  const extractedCols = modes ? (
    <>
      <col className="col-extracted" />
      <col className="col-extracted" />
    </>
  ) : (
    <col className="col-extracted" />
  );
  return (
    <section className={`imaging-section${compact ? "" : " is-value-section"}${finalOnly && !compact ? " is-final-only" : ""}`}>
      <div className="imaging-section-head">
        <h3 className="imaging-section-title">{title}</h3>
        {toolbar}
      </div>
      <table
        className={`imaging-detail-table imaging-value-table${compact ? " is-compact" : ""}${finalOnly ? " is-final-only" : ""}${qa ? " has-qa" : ""}${modes ? " has-llm" : ""}`}
      >
        {compact ? (
          <colgroup>
            <col className="col-field" />
            {finalOnly ? null : extractedCols}
            <col className="col-processed" />
            {llmFinal ? <col className="col-processed" /> : null}
            {truthColumn ? <col className="col-gt" /> : null}
            {qa ? <col className="col-qa" /> : null}
          </colgroup>
        ) : (
          <colgroup>
            <col className="col-field" />
            {finalOnly ? null : extractedCols}
            <col className="col-processed" />
            {llmFinal ? <col className="col-processed" /> : null}
            <col className="col-confidence" />
            <col className="col-gap" />
            <col className="col-gt" />
            {qa ? <col className="col-qa" /> : null}
          </colgroup>
        )}
        <thead>
          {compact ? (
            <tr>
              <th scope="col">Field</th>
              {finalOnly ? null : extractedHeads}
              <th scope="col">{finalHeading}</th>
              {llmFinal ? <th scope="col">{llmHeading}</th> : null}
              {truthColumn ? <th scope="col">Ground Truth</th> : null}
              {qa ? <th scope="col" className="qa-shade">QA Ground Truth</th> : null}
            </tr>
          ) : (
            <tr>
              <th scope="col">Field</th>
              {finalOnly ? null : extractedHeads}
              <th scope="col">{finalHeading}</th>
              {llmFinal ? <th scope="col">{llmHeading}</th> : null}
              <th scope="col">Confidence</th>
              <th className="gt-gap" aria-hidden="true" />
              <th scope="col" className="gt-shade">
                Ground Truth
              </th>
              {qa ? <th scope="col" className="qa-shade">QA Ground Truth</th> : null}
            </tr>
          )}
        </thead>
        <tbody>
          {rows.map((each) => ((marksOff && !MARKED_ON_BLANK_JUNK.has(each.id)) || (invoiceMarks && !MARKED_ON_INVOICE.has(each.id))
            ? { ...each, noMark: true } : each)).map((row) => (
            <tr
              key={row.id}
              data-gt-row={row.id}
              className={editingId === row.id ? "is-gt-editing" : focusId === row.id ? "is-gt-focus" : undefined}
            >
              <th scope="row">{row.label}</th>
              {finalOnly ? null : modes ? (
                <>
                  <td>
                    <ValueWithNote value={shownOf(row, row.extractedModes?.raw ?? row.extracted)} note={row.note} />
                  </td>
                  <td
                    // 2026-12-09 (user): the fields sent to the LLM are highlighted, the rest plain white.
                    className={row.extractedModes?.llmChecked ? "llm-checked" : undefined}
                    title={row.extractedModes?.llmChecked ? "Sent to the LLM on this run" : undefined}
                  >
                    <ValueWithNote value={shownOf(row, row.extractedModes?.llm ?? row.extracted)} note={row.note} />
                  </td>
                </>
              ) : (
                <td>
                  <ValueWithNote value={shownOf(row, row.extracted)} note={row.note} />
                </td>
              )}
              <td>
                <ValueWithNote value={row.shown ? row.shown(row.processed) : row.processed} note={row.note} />
              </td>
              {llmFinal ? (
                <td
                  className={row.finalLlm?.grey ? "llm-checked" : row.finalLlm?.greySent ? "llm-sent" : undefined}
                  title={row.finalLlm?.grey ? "Asked of the LLM; its answer is used"
                    : row.finalLlm?.greySent ? "Asked of the LLM; its answer was not used" : undefined}
                >
                  <ValueWithNote
                    value={row.shown ? row.shown(row.finalLlm?.value ?? row.processed) : (row.finalLlm?.value ?? row.processed)}
                    note={row.note}
                  />
                </td>
              ) : null}
              {compact ? null : <td><ConfidenceCell text={row.confidence} label={row.label} /></td>}
              {row.gtHidden || !truthColumn ? null : (
              <>
              {compact ? null : <td className="gt-gap" aria-hidden="true" rowSpan={row.gtRowSpan} />}
              <td
                className={compact ? (row.gtRowSpan ? "gt-merged" : undefined) : `gt-shade${row.gtRowSpan ? " gt-merged" : ""}`}
                rowSpan={row.gtRowSpan}
              >
                {qaMode ? (
                  <GroundTruthCell
                    row={row}
                    readOnly
                    editing={false}
                    value={truthValues?.[row.id] ?? ""}
                    saving={false}
                    onCommit={() => undefined}
                    onAccept={() => undefined}
                    onCancel={() => undefined}
                    onDraft={() => undefined}
                    onStartEdit={() => undefined}
                  />
                ) : (
                <GroundTruthCell
                  row={row.l2Of ? { ...row, choices: pageL2Choices(values[row.l2Of]) } : row}
                  readOnly={readOnly}
                  editing={editingId === row.id}
                  value={values[row.id] ?? ""}
                  saving={saving}
                  verdict={verdicts[row.id]}
                  suggest={!withTruth}
                  offered={offered}
                  onCommit={(next) => onCommit(row.id, next)}
                  onAccept={(next) => onAccept(row.id, next)}
                  onCancel={onCancel}
                  onDraft={onDraft}
                  onStartEdit={() => onStartEdit(row.id)}
                  onMove={onMove ? (next, dir, open) => onMove(row.id, next, dir, open) : undefined}
                />
                )}
                {!qaMode && problems?.[row.id] ? (
                  <p className="imaging-gt-problem" role="alert">
                    {problems[row.id]}
                  </p>
                ) : null}
              </td>
              </>
              )}
              {qa ? (
                <td className="qa-shade">
                  {qaMode && !row.noGroundTruth ? (
                    <GroundTruthCell
                      row={{
                        ...row,
                        // A QA value is the value itself (a name, a date), not Yes / No; one per row.
                        presence: false,
                        gtRowSpan: undefined,
                        gtHidden: undefined,
                        truthShown: undefined,
                        fixedText: undefined,
                        noGroundTruth: false,
                        compare: (truth: string) => qaMark(row, truth),
                        ...(row.l2Of ? { choices: pageL2Choices(values[row.l2Of]) } : {}),
                      }}
                      readOnly={readOnly}
                      editing={editingId === row.id}
                      value={values[row.id] ?? ""}
                      saving={saving}
                      verdict={verdicts[row.id]}
                      suggest={!withTruth}
                      offered={offered}
                      onCommit={(next) => onCommit(row.id, next)}
                      onAccept={(next) => onAccept(row.id, next)}
                      onCancel={onCancel}
                      onDraft={onDraft}
                      onStartEdit={() => onStartEdit(row.id)}
                      onMove={onMove ? (next, dir, open) => onMove(row.id, next, dir, open) : undefined}
                    />
                  ) : null}
                </td>
              ) : null}
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function GroundTruthCell({
  row,
  editing,
  value,
  saving,
  verdict,
  suggest = false,
  onCommit,
  onCancel,
  onDraft,
  onStartEdit,
  onMove,
  readOnly = false,
  offered,
}: {
  onMove?: (value: string | null, dir: 1 | -1, open?: boolean) => void;
  row: CompareRow;
  readOnly?: boolean;
  offered?: { current: Record<string, string> };
  editing: boolean;
  value: string;
  saving: boolean;
  verdict?: "accept" | "enter";
  /** The page has no ground truth yet: offer the pipeline's value with ✓ Accept / ✕ Change. */
  suggest?: boolean;
  onCommit: (value: string) => void;
  onAccept: (value: string) => void;
  onCancel: () => void;
  onDraft: (value: string) => void;
  onStartEdit: () => void;
}) {
  if (row.noGroundTruth) return <span className="imaging-gt-slot" />;
  if (row.fixedNa || row.fixedText) {
    return (
      <span className="imaging-gt-slot">
        <span className="imaging-gt-copied">{row.fixedText ?? NOT_FOUND}</span>
      </span>
    );
  }

  // The column shows only the ground truth: an empty cell (blank, NA, Not Found) reads
  // Not Found and is not compared; nothing is copied in from the pipeline's value.
  const stored = row.presence ? presenceStored(value) : value.trim();
  // 2026-12-16 (user: "by default copy and show tick. on wrong becomes x"): every field with no saved ground truth
  // shows the algorithm's value, ticked -- on any page, not only one nobody has labelled. An algorithm Not Found
  // shows Not Found, ticked.
  const copied = defaultTruth(row);
  const algoNone = !row.presence && ((row.scored ?? row.processed).trim() === "" || (row.scored ?? row.processed).trim() === NOT_FOUND);
  // A blank label on a row that expects none (DOS): no date is a match, a date is wrong.
  // The 2222-02-02 placeholder is not a date.
  const truthBlank = noValue(stored);
  // 2026-11-14 (user): on a labelled page a blank Member Name / DOB / ID is Not Found, and
  // Not Found = Not Found is a match: a tick when the pipeline found none, a cross when it did.
  // Provider Credentials too (2026-11-14, user): blank is Not Found. Provider Name is free
  // text and not matched.
  const memberBlank = (MEMBER_FIELDS.has(row.id) || row.id === "provider_credentials") && noValue(stored) && !suggest && !verdict;
  const blankNone = (truthBlank && Boolean(row.blankIsNone)) || memberBlank;
  // 2026-12-04 (user): Not Found matches Not Found by mode: Only E the Extracted DOS, Final only
  // the Final, both either side (a cross only when both show a date).
  const dated = (value: string) => valueFound(value) && !value.includes("2222");
  const scored = row.scored ?? row.processed;
  const blankCross = blankNone && (memberBlank
    ? valueFound(scored)
    : scoreExtractedOnly()
      ? dated(row.extracted)
      : scoreFinalOnly()
        ? dated(scored)
        : dated(row.extracted) && dated(scored));
  // A blank the ground-truth rules read as Not Found (a labelled page's member fields, a DOS with no labelled date)
  // keeps its own tick / cross; everything else unsaved is the algorithm's value, ticked.
  const offer = !stored && !verdict && !blankNone && !row.noOffer;
  // 2026-11-04 / 11-05 (user): a field with no ground truth and no change takes its Final
  // value when the reviewer saves another field, instead of an empty (Not Found) entry --
  // also on a page that already has ground truth for other fields.
  if (offered) {
    // What Save stores for an untouched field: what the cell shows (a blank the rules read as Not Found stays blank).
    const fallback = defaultTruth(row);
    if (offer && fallback) offered.current[row.id] = fallback;
    else delete offered.current[row.id];
  }
  const fromStore = !verdict && Boolean(stored);
  // 2026-12-15 (user): a page with no ground truth shows the algorithm's values as its ground truth,
  // ticked; the reviewer edits only the ones that differ (an edit that differs turns the tick into a cross).
  const prefilled = offer && (Boolean(copied) || algoNone);
  const effective = verdict ?? (fromStore ? "enter" : prefilled ? "accept" : undefined);
  const compared =
    stored && effective === "enter"
      ? row.compare
        ? row.compare(stored)
        : enteredMark(row.extracted, row.scored ?? row.processed, stored, Boolean(row.presence),
            Boolean(row.presence) && MEMBER_FIELDS.has(row.id))
      : null;
  // The tick / cross against the ground truth: admins only since 2026-11-29; everyone again since 2026-12-16
  // (user: "in non admin on filling and saving tick x not shown"). The Accuracy page and the page-level marks
  // stay admin-only.
  const mark = row.bothDuplicate && (stored || effective === "accept") ? (
    <span className="imaging-gt-mark" aria-label="Not scored: duplicate on both sides" title="Duplicate on both sides: not scored">✓</span>
  ) : blankCross ? (
    <span className="imaging-gt-mark gt-mismatch" aria-label="No">✕</span>
  ) : blankNone ? (
    <span className="imaging-gt-mark" aria-label="Yes">✓</span>
  ) : !stored && effective !== "accept" ? null : effective === "accept" ||
    (effective === "enter" && (compared === "match" || (compared == null && !fromStore))) ? (
      <span className="imaging-gt-mark" aria-label="Yes">✓</span>
    ) : compared === "partial" ? (
      <span className="imaging-gt-mark gt-partial" aria-label="May be">!</span>
    ) : compared === "mismatch" ? (
      <span className="imaging-gt-mark gt-mismatch" aria-label="No">✕</span>
    ) : null;
  if (readOnly) {
    // A chart marked Reviewed: the saved ground truth and its mark, nothing to edit.
    return (
      <span className="imaging-gt-slot">
        <span className="imaging-gt-text" title={stored || undefined}>
          {row.truthShown ?? shownAs(row, stored || (prefilled ? copied : "") || emptyLabel(row.id))}
        </span>
        {/* 2026-12-04 (user): a DOS with no labelled date shows its tick / cross too (Not Found = Not Found). */}
        {(stored || blankCross || blankNone || prefilled) && !row.noMark ? mark : null}
      </span>
    );
  }
  const actions = (
    <button
      type="button"
      className="imaging-gt-pen"
      aria-label={`Edit ${row.label} ground truth`}
      title="Edit"
      disabled={saving}
      onClick={onStartEdit}
    >
      <Pencil size={11} strokeWidth={2.4} aria-hidden="true" />
    </button>
  );
  if (!editing) {
    const raw = row.truthShown ?? shownAs(row, stored || (offer ? copied : "") || emptyLabel(row.id));
    // Provider Name / Credentials: several values show 1. / 2. / 3., also right after an edit.
    const shown = MULTI_ENTRY_FIELDS.has(row.id) ? numberedList(signerList(raw) || raw) : raw;
    // 2026-12-16 (user: "show it in same font - some of it is like lightened"): one style for every value.
    return (
      <span className="imaging-gt-slot">
        <span className="imaging-gt-text" title={shown}>{shown}</span>
        {row.noMark ? null : mark}
        {actions}
      </span>
    );
  }

  // Every cell: its listed values, then the "no value" entry that fits it -- Not Found
  // for a date, a name or a Yes / No, Not Available for a label -- and Skipped
  // (2026-10-26, 2026-10-27, user).
  const kind = ENTRY_RULES[row.id]?.kind;
  const listed = row.presence
    ? ["Yes", "No"]
    : row.choices ?? (kind === "degrees" && row.id === "orientation" ? ORIENTATION_CHOICES : []);
  const yesNoRow = row.presence || listed.every((option) => yesNo(option) != null);
  // Provider Signature: Yes or No; Not Found is No (2026-10-27, user).
  const none = SIGNATURE_FIELDS.has(row.id)
    ? []
    : NOT_AVAILABLE_FIELDS.has(row.id)
      ? [NOT_AVAILABLE_ENTRY]
      : kind === "date" || kind === "text" || (yesNoRow && listed.length > 0)
        ? [NOT_FOUND]
        : [];
  const values = listed.filter((option) => option !== SKIPPED_ENTRY && !none.includes(option));
  // No Skipped choice on any row (2026-11-14, user).
  const extras = [...none];
  // A long list puts them first, so they are not lost under its values.
  const options =
    values.length + extras.length < INLINE_OPTIONS_BELOW ? [...values, ...extras] : [...extras, ...values];
  const known = stored && !options.includes(stored) ? [stored, ...options] : options;
  const draft = row.presence || row.choices ? spellCodeable(stored) : stored || (offer ? copied : "");
  if (MULTI_ENTRY_FIELDS.has(row.id)) {
    // Several providers / credentials: one box each, + for another (2026-11-14, user).
    return (
      <span className="imaging-gt-slot is-editing">
        <MultiEntry
          fieldId={row.id}
          label={row.label}
          value={draft}
          options={row.id === "provider_credentials" ? values : []}
          onMove={onMove}
          onCommit={onCommit}
          onCancel={onCancel}
          onDraft={onDraft}
        />
      </span>
    );
  }
  return (
    <span className="imaging-gt-slot is-editing">
      <ChoiceMenu
        fieldId={row.id}
        label={row.label}
        value={draft}
        options={known}
        onMove={onMove}
        onCommit={onCommit}
        onCancel={onCancel}
        onDraft={onDraft}
      />
    </span>
  );
}

/** Provider Name and Credentials take several values (2026-11-14, user). */
const MULTI_ENTRY_FIELDS = new Set(["provider_name", "provider_credentials"]);

/** One box per value, a + button for another and an x to drop one. The boxes join as
 * "A, B" (stored comma separated, shown 1. / 2.). Enter or Save commits; Esc cancels. */
function MultiEntry({
  fieldId,
  label,
  value,
  options,
  onCommit,
  onCancel,
  onDraft,
  onMove,
}: {
  fieldId: string;
  label: string;
  value: string;
  options: readonly string[];
  onCommit: (value: string) => void;
  onCancel: () => void;
  onDraft: (value: string) => void;
  /** 2026-12-15 (user: "Tab down getting stuck after provider"): leave for the next / previous field. */
  onMove?: (value: string | null, dir: 1 | -1, open?: boolean) => void;
}) {
  const initial = (() => {
    const list = signerList(value);
    return list ? list.split(",").map((part) => part.trim()).filter(Boolean) : [""];
  })();
  const [entries, setEntries] = useState<string[]>(initial);
  // The box being typed in: its matches drop down as in the single-value menu (2026-11-16,
  // user: the same searchable list as Page Type, not the browser's own suggestions).
  const [active, setActive] = useState<number | null>(null);
  const joined = (list: string[]) => list.map((entry) => entry.trim()).filter(Boolean).join(", ");
  const minChars = ENTRY_RULES[fieldId]?.minChars ?? 2;
  const matchesFor = (typed: string): string[] => {
    const folded = typed.trim().toLowerCase();
    if (!options.length || folded.length < minChars) return [];
    return [
      ...options.filter((option) => option.toLowerCase().startsWith(folded)),
      ...options.filter((option) => !option.toLowerCase().startsWith(folded) && option.toLowerCase().includes(folded)),
    ]
      .filter((option) => option.toLowerCase() !== folded)
      .slice(0, 30);
  };
  function update(next: string[]) {
    setEntries(next);
    onDraft(joined(next));
  }
  function commit() {
    onCommit(joined(entries));
  }
  function move(dir: 1 | -1, open = false) {
    onMove?.(joined(entries) !== joined(initial) ? joined(entries) : null, dir, open);
  }
  function onKeyDown(event: KeyboardEvent) {
    const box = Number((event.target as HTMLElement).dataset?.box ?? -1);
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onCancel();
    } else if (event.key === "Enter") {
      event.preventDefault();
      commit();
    } else if (onMove && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      // Up / Down leave the field; Tab walks its boxes and leaves after the last (Shift+Tab before the first).
      event.preventDefault();
      move(event.key === "ArrowDown" ? 1 : -1);
    } else if (onMove && event.key === "Tab" && box >= 0
               && ((!event.shiftKey && box === entries.length - 1) || (event.shiftKey && box === 0))) {
      event.preventDefault();
      move(event.shiftKey ? -1 : 1);
    }
  }
  const changed = joined(entries) !== joined(initial);
  return (
    <div className="imaging-gt-picker imaging-gt-multi" onKeyDown={onKeyDown}>
      {entries.map((entry, index) => (
        <span key={index} className="imaging-gt-entry">
          <span className="imaging-gt-multi-no">{index + 1}.</span>
          <input
            aria-label={`${label} ${index + 1} ground truth`}
            type="text"
            data-box={index}
            value={entry}
            placeholder={index === 0 ? emptyLabel(fieldId) : "Another"}
            autoFocus={index === entries.length - 1}
            onChange={(event) => {
              setActive(index);
              update(entries.map((old, i) => (i === index ? event.target.value : old)));
            }}
          />
          {entries.length > 1 ? (
            <button
              type="button"
              className="imaging-gt-icon imaging-gt-cancel"
              aria-label={`Remove ${label} ${index + 1}`}
              title="Remove"
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => update(entries.filter((_, i) => i !== index))}
            >
              <X size={12} strokeWidth={2.4} aria-hidden="true" />
            </button>
          ) : null}
        </span>
      ))}
      {active != null && matchesFor(entries[active] ?? "").length > 0 ? (
        <ul className="imaging-gt-menu" role="listbox" aria-label={label}>
          {matchesFor(entries[active] ?? "").map((option) => (
            <li key={option}>
              <button
                type="button"
                role="option"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => {
                  update(entries.map((old, i) => (i === active ? option : old)));
                  setActive(null);
                }}
              >
                {option}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      <span className="imaging-gt-multi-actions">
        <button
          type="button"
          className="imaging-gt-icon imaging-gt-multi-add"
          aria-label={`Add another ${label}`}
          title="Add another"
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => update([...entries, ""])}
        >
          <Plus size={12} strokeWidth={2.6} aria-hidden="true" />
        </button>
        {changed ? <CellSaveButton label={label} onSave={commit} /> : null}
      </span>
    </div>
  );
}

function ChoiceMenu({
  fieldId,
  label,
  value,
  options,
  onCommit,
  onCancel,
  onDraft,
  onMove,
}: {
  onMove?: (value: string | null, dir: 1 | -1, open?: boolean) => void;
  fieldId: string;
  label: string;
  value: string;
  options: readonly string[];
  onCommit: (value: string) => void;
  onCancel: () => void;
  onDraft: (value: string) => void;
}) {
  const isDate = ENTRY_RULES[fieldId]?.kind === "date";
  // A date cell holds YYYY-MM-DD, typed or picked; a "no value" entry stays as typed.
  const initial = isDate ? (canonicalDate(value) ?? (options.includes(value) ? value : value.trim())) : value;
  const [calendar, setCalendar] = useState(false);
  const [text, setText] = useState(initial);
  const [typed, setTyped] = useState(false);
  const [invalid, setInvalid] = useState<string | null>(null);
  const rule = ENTRY_RULES[fieldId];
  // Several values (credentials): match the one being typed, after the last comma.
  const cut = rule?.multi ? Math.max(text.lastIndexOf(","), text.lastIndexOf("|")) + 1 : 0;
  const head = text.slice(0, cut);
  const folded = text.slice(cut).trim().toLowerCase();
  // A short list shows every option under the input; a long one is searched: its matches
  // drop down once two letters are typed (one for credentials, 2026-10-27, user), those
  // that start with them first.
  const inline = isDate || options.length < INLINE_OPTIONS_BELOW;
  const recos = inline
    ? options
    : typed && folded.length >= (rule?.minChars ?? 2)
      ? [
          ...options.filter((option) => option.toLowerCase().startsWith(folded)),
          ...options.filter((option) => !option.toLowerCase().startsWith(folded) && option.toLowerCase().includes(folded)),
        ].slice(0, 30)
      : [];
  // 2026-12-15 (user): the arrow keys walk the options; the one they are on is outlined and
  // scrolled into view, Enter takes it.
  const [cursor, setCursor] = useState(-1);
  const listRef = useRef<HTMLElement | null>(null);
  useEffect(() => setCursor(-1), [recos.length, folded]);
  useEffect(() => {
    if (cursor < 0) return;
    listRef.current?.querySelectorAll<HTMLElement>("[role=option]")[cursor]?.scrollIntoView({ block: "nearest" });
  }, [cursor]);
  const pick = (picked: string) => {
    const option = cut ? `${head.trimEnd()} ${picked}` : picked;
    setText(option);
    setTyped(false);
    setInvalid(null);
    onDraft(option);
  };
  function commit() {
    onCommit(normalizeEntry(fieldId, text) ?? text.trim());
  }
  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onCancel();
      return;
    }
    // 2026-12-15 (user: "up down should show the options too"): Up / Down walk the field's options; with none to
    // walk they go to the previous / next field.
    if ((event.key === "ArrowDown" || event.key === "ArrowUp") && onMove && recos.length === 0) {
      event.preventDefault();
      const chosen = cursor >= 0 && recos[cursor] != null ? (cut ? `${head.trimEnd()} ${recos[cursor]}` : recos[cursor]) : text;
      onMove(chosen !== initial ? (normalizeEntry(fieldId, chosen) ?? chosen.trim()) : null, event.key === "ArrowUp" ? -1 : 1);
      return;
    }
    if ((event.key === "ArrowDown" || event.key === "ArrowUp") && recos.length > 0) {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      setCursor((at) => (at < 0 ? (step > 0 ? 0 : recos.length - 1) : (at + step + recos.length) % recos.length));
      return;
    }
    if (event.key === "Tab" && onMove) {
      // Keep a change, then highlight the next (Shift: previous) field (2026-12-15, user: "tab should move it
      // down"); an unchanged cell stays as it was.
      event.preventDefault();
      const chosen = cursor >= 0 && recos[cursor] != null ? (cut ? `${head.trimEnd()} ${recos[cursor]}` : recos[cursor]) : text;
      onMove(chosen !== initial ? (normalizeEntry(fieldId, chosen) ?? chosen.trim()) : null, event.shiftKey ? -1 : 1);
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      if (cursor >= 0 && recos[cursor] != null) {
        const option = cut ? `${head.trimEnd()} ${recos[cursor]}` : recos[cursor];
        onCommit(normalizeEntry(fieldId, option) ?? option.trim());
        return;
      }
      commit();
    }
  }
  return (
    <div className="imaging-gt-picker" onKeyDown={onKeyDown}>
      <span className="imaging-gt-entry">
        <input
          aria-label={`${label} ground truth`}
          aria-invalid={invalid ? true : undefined}
          type="text"
          inputMode={isDate ? "numeric" : undefined}
          value={text}
          placeholder={isDate ? "YYYY-MM-DD" : emptyLabel(fieldId)}
          autoFocus
          onChange={(event) => {
            setText(event.target.value);
            setTyped(true);
            setInvalid(null);
            onDraft(event.target.value);
          }}
        />
        {isDate ? (
          <button
            type="button"
            className="imaging-gt-icon"
            aria-label={`Choose ${label} on a calendar`}
            aria-expanded={calendar}
            title="Calendar"
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => setCalendar((open) => !open)}
          >
            <CalendarDays size={12} strokeWidth={2.4} aria-hidden="true" />
          </button>
        ) : null}
        {text !== initial ? <CellSaveButton label={label} onSave={commit} /> : null}
      </span>
      {isDate && calendar ? (
        <DateCalendar
          value={canonicalDate(text)}
          onPick={(date) => {
            pick(date);
            setCalendar(false);
          }}
          onClose={() => setCalendar(false)}
        />
      ) : null}
      {recos.length > 0 && inline ? (
        <div className="imaging-gt-options" role="listbox" aria-label={label} ref={(el) => { listRef.current = el; }}>
          {recos.map((option, index) => (
            <button
              key={option}
              type="button"
              role="option"
              tabIndex={-1}
              aria-selected={option === text}
              className={[option === text ? "is-active" : "", index === cursor ? "is-key" : ""].join(" ").trim() || undefined}
              onClick={() => pick(option)}
            >
              {option}
            </button>
          ))}
        </div>
      ) : recos.length > 0 ? (
        <ul className="imaging-gt-menu" role="listbox" aria-label={label} ref={(el) => { listRef.current = el; }}>
          {recos.map((option, index) => (
            <li key={option}>
              <button type="button" role="option" tabIndex={-1} className={index === cursor ? "is-key" : undefined}
                onClick={() => pick(option)}>
                {option}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {invalid ? <span className="imaging-gt-hint">{invalid}</span> : null}
      {!invalid && newEntryWarning(fieldId, text, options) ? (
        <span className="imaging-gt-hint is-warning">{newEntryWarning(fieldId, text, options)}: not in the list</span>
      ) : null}
    </div>
  );
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function isoDay(year: number, month: number, day: number): string {
  return `${year}-${String(month + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

/** A month calendar for a DOS cell, fixed to the window and kept inside it: below the
 * cell, or above it when there is no room (2026-10-27, user). Picks YYYY-MM-DD. */
function DateCalendar({
  value,
  onPick,
  onClose,
}: {
  value: string | null;
  onPick: (date: string) => void;
  onClose: () => void;
}) {
  const start = value ? new Date(`${value}T00:00:00`) : new Date();
  const [month, setMonth] = useState({ year: start.getFullYear(), month: start.getMonth() });
  const [anchor, setAnchor] = useState<HTMLDivElement | null>(null);
  const [place, setPlace] = useState<{ top: number; left: number } | null>(null);
  useLayoutEffect(() => {
    const cell = anchor?.parentElement;
    if (!anchor || !cell) return;
    const margin = 8;
    const box = cell.getBoundingClientRect();
    const width = anchor.offsetWidth;
    const height = anchor.offsetHeight;
    const below = box.bottom + 4;
    const top = below + height + margin <= window.innerHeight ? below : Math.max(margin, box.top - height - 4);
    const left = Math.min(Math.max(margin, box.left), window.innerWidth - width - margin);
    setPlace({ top, left });
  }, [anchor, month]);
  useEffect(() => {
    const close = (event: Event) => {
      if (anchor && event.target instanceof Node && anchor.parentElement?.contains(event.target)) return;
      onClose();
    };
    // Fixed to the window, so a scroll or resize would leave it behind its cell: close it.
    document.addEventListener("mousedown", close);
    window.addEventListener("resize", onClose);
    window.addEventListener("scroll", onClose, true);
    return () => {
      document.removeEventListener("mousedown", close);
      window.removeEventListener("resize", onClose);
      window.removeEventListener("scroll", onClose, true);
    };
  }, [anchor, onClose]);
  const step = (months: number) =>
    setMonth(({ year, month: m }) => {
      const next = new Date(year, m + months, 1);
      return { year: next.getFullYear(), month: next.getMonth() };
    });
  const firstWeekday = new Date(month.year, month.month, 1).getDay();
  const days = new Date(month.year, month.month + 1, 0).getDate();
  const today = new Date();
  const todayIso = isoDay(today.getFullYear(), today.getMonth(), today.getDate());
  return (
    <div
      ref={setAnchor}
      className="imaging-gt-calendar"
      role="dialog"
      aria-label="Choose a date"
      style={place ? { top: place.top, left: place.left } : { visibility: "hidden" }}
      onMouseDown={(event) => event.preventDefault()}
    >
      <div className="imaging-gt-calendar-head">
        <button type="button" aria-label="Previous year" onClick={() => step(-12)}>«</button>
        <button type="button" aria-label="Previous month" onClick={() => step(-1)}>
          <ChevronLeft size={12} aria-hidden="true" />
        </button>
        <span>
          {MONTHS[month.month]} {month.year}
        </span>
        <button type="button" aria-label="Next month" onClick={() => step(1)}>
          <ChevronRight size={12} aria-hidden="true" />
        </button>
        <button type="button" aria-label="Next year" onClick={() => step(12)}>»</button>
      </div>
      <div className="imaging-gt-calendar-grid">
        {["S", "M", "T", "W", "T", "F", "S"].map((day, index) => (
          <span key={`h${index}`} className="imaging-gt-calendar-weekday">{day}</span>
        ))}
        {Array.from({ length: firstWeekday }, (_, index) => (
          <span key={`e${index}`} />
        ))}
        {Array.from({ length: days }, (_, index) => {
          const iso = isoDay(month.year, month.month, index + 1);
          const classes = [iso === value ? "is-active" : "", iso === todayIso ? "is-today" : ""].filter(Boolean).join(" ");
          return (
            <button key={iso} type="button" className={classes || undefined} onClick={() => onPick(iso)}>
              {index + 1}
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** Saves this one cell, as Enter does; shown once the value differs from the stored one.
 * ``onMouseDown`` keeps the focus (and the typed text) in the input. */
function CellSaveButton({ label, onSave }: { label: string; onSave: () => void }) {
  return (
    <button
      type="button"
      className="imaging-gt-icon imaging-gt-cell-save"
      aria-label={`Save ${label} ground truth`}
      title="Save (Enter)"
      onMouseDown={(event) => event.preventDefault()}
      onClick={onSave}
    >
      <Save size={12} strokeWidth={2.4} aria-hidden="true" />
    </button>
  );
}

function ManifestDetails({ manifest }: { manifest: ImagingManifestDetails }) {
  // The client's copy: the bar is as wide as its narrower Page Details table.
  const finalOnly = useContext(ClientViewContext);
  return (
    <div className={`imaging-manifest-stack${finalOnly ? " is-final-only" : ""}`}>
      <div className="imaging-manifest-row" role="group" aria-label="Manifest details">
        <span>
          <strong>Member Name:</strong> {fmt(manifest.member && memberDisplayName(manifest.member))}
        </span>
        <span>
          <strong>DOB:</strong> {fmt(manifest.dob)}
        </span>
        <span>
          <strong>Member ID:</strong> {fmt(manifest.memberId)}
        </span>
      </div>
    </div>
  );
}

function markGlyph(mark: GtBit["mark"]): string {
  if (mark === "match") return "✓";
  if (mark === "partial") return "!";
  if (mark === "mismatch") return "✕";
  return "";
}

function markTitle(mark: GtBit["mark"]): string {
  if (mark === "match") return "Matches ground truth";
  if (mark === "partial") return "Partial match";
  if (mark === "mismatch") return "Does not match ground truth";
  return "Ground truth not compared yet";
}

function GtMarks({ bits }: { bits: GtBit[] }) {
  // 2026-11-29 (user): page-level accuracy marks are for admins only.
  if (bits.length === 0 || !isScoringAdmin()) return null;
  return (
    <span className="gt-marks">
      {bits.map((bit) => {
        const glyph = markGlyph(bit.mark);
        return (
          <span
            key={`${bit.label}-${bit.mark}`}
            className={`gt-mark gt-${bit.mark}`}
            title={markTitle(bit.mark)}
          >
            {glyph ? `${bit.label} ${glyph}` : bit.label}
          </span>
        );
      })}
    </span>
  );
}

/** A score under its value in Doc Summary; nothing when there is none. */
function ConfLine({ value, label = "Conf" }: { value: string; label?: string }) {
  if (value === "NA") return null;
  return <span className="imaging-conf-line">{label}: {value}</span>;
}

function GtCell({ text, bits }: { text: string; bits: GtBit[] }) {
  return (
    <span className="gt-cell">
      <span>{text}</span>
      <GtMarks bits={bits} />
    </span>
  );
}

/** Ground-truth marks for a page. 2026-12-12 (user: "match and tick on Final (LLM) by default"):
 * every scored field is marked against Final (LLM) -- the LLM's answer where it gave one, else
 * Final (Final (LLM) is a copy of Final there), else the Extracted value. Extracted on the Accuracy
 * page's switch marks the Extracted values. */
function pageBits(page: ImagingPageResult, sections: ImagingSectionsProcessed) {
  const bits = extractedBits(page, sections);
  if (scoreExtractedOnly()) return bits;
  const llm = page.finalLlm ?? {};
  const has = (key: keyof NonNullable<ImagingPageResult["finalLlm"]>) => Object.prototype.hasOwnProperty.call(llm, key);
  const typeParts = splitPageType(
    has("pageType") ? llm.pageType : page.finalPageType || page.pageType,
  );
  const finalDosFrom = has("dosFrom") ? llm.dosFrom : page.finalDosFrom || page.dosFrom;
  const finalDosTo = has("dosTo") ? llm.dosTo : page.finalDosTo || page.finalDosFrom || page.dosTo;
  const finalBits = groundTruthBits({
    ...extractedInput(page, sections),
    memberName: has("memberName") ? llm.memberName : page.finalMemberName ?? page.memberName,
    memberDob: has("memberDob") ? llm.memberDob : page.finalMemberDob ?? page.memberDob,
    dosFrom: finalDosFrom,
    dosTo: finalDosTo,
    blankOrJunk: has("blankOrJunk") ? llm.blankOrJunk : page.finalBlankOrJunk || page.blankOrJunk,
    pageType: typeParts.family,
    pageSubtype: typeParts.subtype,
    isCodeable: has("codeable") ? llm.codeable : page.finalCodeable || page.isCodeable,
  });
  return {
    ...bits,
    memberName: finalBits.memberName,
    memberDob: finalBits.memberDob,
    dosFrom: finalBits.dosFrom,
    dosTo: finalBits.dosTo,
    blankJunk: finalBits.blankJunk,
    pageType: finalBits.pageType,
    codeable: finalBits.codeable,
  };
}

function extractedBits(page: ImagingPageResult, sections: ImagingSectionsProcessed) {
  return groundTruthBits(extractedInput(page, sections));
}

function extractedInput(page: ImagingPageResult, sections: ImagingSectionsProcessed) {
  return {
    gt: page.groundTruth,
    memberName: page.memberName,
    memberDob: page.memberDob,
    memberKnown: sections.member,
    orientationAngle: page.orientationAngle,
    rotationKnown: sections.rotation,
    dosFrom: page.dosFrom,
    dosTo: page.dosTo,
    dosKnown: sections.dos,
    blankOrJunk: page.blankOrJunk,
    isDuplicate: page.isDuplicate,
    junkKnown: sections.junk,
    pageType: splitPageType(page.pageType).family,
    pageSubtype: splitPageType(page.pageType).subtype,
    pageTypeKnown: Boolean(sections.junk || sections.codeable),
    isCodeable: page.isCodeable,
    codeableKnown:
      Boolean(sections.codeable) ||
      (page.isCodeable != null && String(page.isCodeable).trim() !== ""),
    actualSequence: page.actualSequence,
    sequenceKnown: Boolean(sections.sequencing),
  };
}

/** "Yes (to page 12)" / "Partial (to page 12)" with 12 linking to page 12's row (2026-11-13, user). */
function DuplicateLink({ label }: { label: string }) {
  const match = /^(Yes|Partial) \(to page (.+)\)$/.exec(label);
  if (!match) return <>{label}</>;
  const id = `imaging-page-${match[2]}`;
  return (
    <span>
      {match[1]} (to page{" "}
      <a
        href={`#${id}`}
        onClick={(event) => {
          const row = document.getElementById(id);
          if (row) {
            event.preventDefault();
            row.scrollIntoView({ behavior: "smooth", block: "center" });
          }
        }}
      >
        {match[2]}
      </a>
      )
    </span>
  );
}

function ValueWithNote({ value, note }: { value: string; note?: string }) {
  if (!note) return value;
  return (
    <span className="value-with-note">
      <span>{value}</span>
      <span className="value-note">{note}</span>
    </span>
  );
}

function shownAs(row: CompareRow, value: string): string {
  return row.shown ? row.shown(value) : value;
}

/** 2026-11-16 (user): a Duplicate No reads Not Found on screen, on both sides; it is still
 * stored and scored as No. */
function duplicateShown(value: string): string {
  return duplicateSide(value) === "no" ? NOT_FOUND : value;
}

/** Progress Note section choices (2026-12-06, Overview step 11): Signature = the note-end page. */
const NOTE_SECTION_CHOICES = ["Main Note", "Signature", "Additional"];

/** The page's Progress Note section tag: Note / Additional, Signature for the note-end page; Not
 * Applicable outside a Progress Note document. */
export function noteSectionLabel(page: Pick<ImagingPageResult, "noteSection" | "isNoteEnd">): string {
  const section = (page.noteSection ?? "").trim().toLowerCase();
  if (!section) return "Not Applicable";
  if (page.isNoteEnd) return "Signature";
  return section === "additional" ? "Additional" : "Main Note";
}

/** A Note Section answer folded for comparing: "Note" (before 2026-12-13) is "Main Note". */
const foldNoteSection = (v: string) => { const t = v.trim().toLowerCase(); return t === "note" ? "main note" : t; };

function sameValue(
  value: string,
  confidence: string,
  extra: Pick<CompareRow, "id" | "label"> & Partial<CompareRow>,
): CompareRow {
  return {
    truth: extra.truth,
    choices: extra.choices,
    presence: extra.presence,
    fixedNa: extra.fixedNa,
    fixedText: extra.fixedText,
    noGroundTruth: extra.noGroundTruth,
    noMark: extra.noMark,
    key: extra.key,
    note: extra.note,
    compare: extra.compare,
    shown: extra.shown,
    id: extra.id,
    label: extra.label,
    extracted: value,
    processed: value,
    confidence,
  };
}

function dosCompareRow(
  page: ImagingPageResult,
  side: "from" | "to",
  processed: boolean,
  skipped: boolean,
  truth: GtBit[] | undefined,
): CompareRow {
  const stored = side === "from" ? page.dosFrom : page.dosTo;
  const extracted = extractedDos(page, stored, processed, skipped);
  const final =
    extracted === SKIPPED || extracted === YET_TO_PROCESS
      ? extracted
      : finalDosValue(page, extracted, side, processed, skipped);
  // 2026-12-01 (user): Not Found reads NOT_FOUND_CONFIDENCE (90%).
  const confidence = fmtConfidence(
    // A Not Found reads the confidence imaging_final stored for it, else 90%.
    notFoundValue(final) ? finalOr(page, "dos", NOT_FOUND_CONFIDENCE) : finalOr(page, "dos", page.dosConfidence),
    processed,
    skipped ? { skipped: true } : undefined,
  );
  return {
    id: side === "from" ? "dos_from" : "dos_to",
    label: side === "from" ? "DOS From" : "DOS To",
    extracted,
    // 2026-11-14 (user): the Final date only, no "(E: date)" beside it.
    processed: final,
    confidence,
    truth,
    key: true,
    compare: (stored: string) =>
      nonVisitTruth(stored) ? "match" : enteredMark(extracted, final, stored, false),
    // Only when the ground truth gives the page no date at all (From and To blank or NA):
    // a label with only From does not make a To a cross.
    blankIsNone:
      hasGroundTruth(page.groundTruth) &&
      noValue(page.groundTruth?.dosFrom) &&
      noValue(page.groundTruth?.dosTo),
    // A blank / junk page (by the ground truth or the pipeline) has no DOS to score, as in
    // the accuracy report: no tick or cross, even when the ground truth gives a date.
    // A duplicate is scored on its original's DOS.
    noMark:
      (page.isDuplicate !== true && lastBlankOrJunk(page).trim().toLowerCase().startsWith("yes")) ||
      (page.groundTruth ? (blankJunkTruth(page.groundTruth) ?? "").toLowerCase().startsWith("yes") : false),
  };
}

/** The comparable form of an ID: letters and digits only, lower case, leading zeros
 * dropped ("000-12345" and "12345" are one ID). */
function idKey(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9]/g, "").replace(/^0+(?=.)/, "");
}

/** Two ID keys are one ID when equal, or when one is the other plus a "00" suffix
 * (2026-11-10, user: 968645600-00 = 968645600 = 96864560000). */
function sameIdKey(a: string, b: string): boolean {
  if (!a || !b) return false;
  if (a === b) return true;
  const [short, long] = a.length < b.length ? [a, b] : [b, a];
  return short.length >= 6 && long === `${short}00`;
}

/** The staged Member ID list ("Key: Value" per line) against the manifest's Member ID
 * (2026-11-01, user): the matching IDs first with "(Yes)", the rest after with "(No)".
 * When no listed ID matches but the member stage found the manifest's ID on the page
 * (``found``, read from any sentence), that ID leads with "(Yes)". Without a manifest
 * Member ID the list is shown as it is. */
export function memberIdList(
  list: string,
  manifestId: string | null | undefined,
  found?: string | null,
): string {
  const value = (line: string) => {
    const at = line.lastIndexOf(": ");
    return at >= 0 ? line.slice(at + 2) : line;
  };
  // One line per ID (2026-11-03, user): two keys that read the same ID ("Account Number" and
  // "ACCOUNT NO.") show once, and a key's own colon is not doubled ("Account Number::").
  const seen: string[] = [];
  const lines = list
    .split("\n")
    .map((line) => line.trim().replace(/:{2,}\s*/, ": "))
    .filter(Boolean)
    .filter((line) => {
      const key = idKey(value(line)) || line;
      if (seen.some((k) => k === key || sameIdKey(k, key))) return false;
      seen.push(key);
      return true;
    });
  const want = idKey(manifestId ?? "");
  if (!want) return lines.join("\n");
  const matches = (line: string) => sameIdKey(idKey(value(line)), want);
  // A matching ID with no key of its own reads "Member ID: ..." (2026-11-10, user).
  const labelled = (line: string) => (line.includes(": ") ? line : `Member ID: ${line}`);
  const yes = lines.filter(matches).map(labelled);
  if (!yes.length && found && sameIdKey(idKey(found), want)) yes.push(labelled(found.trim()));
  const no = lines.filter((line) => !matches(line));
  return [...yes.map((line) => `${line} (Yes)`), ...no.map((line) => `${line} (No)`)].join("\n");
}

function stagedField(
  extraction: ExtractionReviewResponse | null | undefined,
  id: string,
): { value: string; confidence: number | null } | null {
  if (!extraction?.available) return null;
  const row = extraction.fields.find((field) => field.id === id);
  if (!row?.extracted.trim()) return null;
  return { value: row.extracted, confidence: row.confidence };
}

/** One page as each X-Extracted mode returns it (admins only; FolderViewer fetches the other mode). */
export type ExtractedPages = { raw: ImagingPageResult; llm: ImagingPageResult };

type PageRows = ReturnType<typeof pageCompareRows>;

/** The LLM assist question behind each Page Details row; a row with none is never checked by the LLM. */
const LLM_MODULE_OF_ROW: Record<string, string> = {
  name: "member", dob: "member",
  dos_from: "dos", dos_to: "dos",
  blank_junk: "blank_junk",
  page_type: "page_type", page_subtype: "page_type", codeable: "page_type",
  electronic_signature: "provider", provider_name: "provider", provider_credentials: "provider",
  visibility: "readability",
  // 2026-12-14 (user: "add grey for rotation"): Text Orientation follows the rotation LLM.
  orientation: "rotation",
};

/** The rows whose Final (and its confidence) is imaging_final's own value (finalView); the others
 * read their final* fields in pageCompareRows. */
const FINAL_FROM_DB = new Set([
  "name", "dob", "member_id", "encounter",
  "provider_name", "provider_credentials", "electronic_signature",
]);

/** 2026-12-09 (user: "the final UI should just show db values"): the Final and Confidence cells of
 * the member, encounter type and provider rows are the rows built from the page's Final values
 * (``finalRows``, from ``finalView``); Extracted stays the page's own. */
function withFinalFromDb(rows: PageRows, finalRows: PageRows): PageRows {
  const out = { ...rows };
  for (const key of Object.keys(rows) as (keyof PageRows)[]) {
    out[key] = rows[key].map((row) => {
      if (!FINAL_FROM_DB.has(row.id)) return row;
      const final = finalRows[key].find((each) => each.id === row.id);
      return final ? { ...row, processed: final.extracted, confidence: final.confidence } : row;
    });
  }
  return out;
}

/** The Final (LLM) value of each row a Blank / Junk answer clears. */
const JUNK_CLEARED: Record<string, string> = {
  // 2026-12-13 (user: "make it others"): the type of a junk page is Others / Others, as Final's own.
  page_type: "Others", page_subtype: "Others", note_section: NOT_APPLICABLE, specialty: NOT_APPLICABLE,
  encounter: NOT_APPLICABLE, dos_from: NOT_FOUND, dos_to: NOT_FOUND, codeable: "Non-Codable",
};

/** 2026-12-12 (overhaul): each row's Final (LLM) value -- the row built from the page's Final (LLM)
 * view (finalLlmView), so review-ui adds no rule of its own. */
function withFinalLlm(
  rows: PageRows,
  page: ImagingPageResult,
  sections: ImagingSectionsProcessed,
  manifest: ImagingManifestDetails | null | undefined,
  extraction: ExtractionReviewResponse | null,
): PageRows {
  const answered = finalLlmAnswered(page);
  const sent = finalLlmSent(page);
  // 2026-12-20 (user): grey = the questions the LLM answered and Final (LLM) used; Client: only those it takes.
  const client = chartViewIsClient();
  const used = llmUsed(page, client);
  const grey = (id: string) => Boolean(LLM_ASKED_ROWS[id] && used.has(LLM_ASKED_ROWS[id]));
  const greySent = (id: string) => !client && !grey(id) && Boolean(LLM_ASKED_ROWS[id] && sent.has(LLM_ASKED_ROWS[id]));
  if (!page.finalLlm) return rows;
  const llmRows = pageCompareRows(withManifestName(finalLlmView(page), manifest), sections, manifest, extraction);
  // 2026-12-13 (user: "in Final LLM should clear others"): a page the LLM calls Blank or Junk shows no
  // page type, sub-type, note section, specialty, encounter type or DOS in Final (LLM), and is
  // Non-Codable -- as Final shows its own Blank / Junk pages (the pipeline writes them so).
  const llmJunk = answered.has("blank_junk") && /^\s*yes/i.test(String(page.finalLlm?.blankOrJunk ?? ""))
    && !/^\s*yes/i.test(String(page.finalBlankOrJunk ?? page.blankOrJunk ?? ""));
  const out = { ...rows };
  for (const key of Object.keys(rows) as (keyof PageRows)[]) {
    out[key] = rows[key].map((row) => {
      const llmRow = llmRows[key].find((each) => each.id === row.id);
      if (llmJunk && JUNK_CLEARED[row.id] !== undefined) {
        // 2026-12-13 (user: "Non Codable not match"): the codability row scores Final (LLM)'s Non-Codable, not
        // Final's value.
        const scoredJunk = !scoreExtractedOnly()
          ? { scored: JUNK_CLEARED[row.id], compare: llmRow?.compare ?? row.compare } : {};
        return { ...row, finalLlm: { value: JUNK_CLEARED[row.id], checked: true, grey: grey(row.id) }, ...scoredJunk };
      }
      const kind = FINAL_LLM_ROWS[row.id];
      const checked = Boolean(kind && answered.has(kind));
      // As withFinalFromDb: provider / member rows read the view's own values, the rest its final* fields.
      const value = (FINAL_FROM_DB.has(row.id) ? llmRow?.extracted : llmRow?.processed) ?? row.processed;
      // 2026-12-13 (user): no "(LLM: member match ...)" after the member rows' value.
      const scored = value;
      return { ...row, finalLlm: { value: checked ? value : llmRow?.processed ?? row.processed, checked,
                                   sent: !checked && Boolean(kind && sent.has(kind)),
                                   grey: grey(row.id), greySent: greySent(row.id) },
               // The marks score Final (LLM): its value, and its own comparison (page type, DOS).
               // 2026-12-13 (user: "Yes Junk is not matching with Yes Blank"): Blank / Junk scores the
               // Final (LLM) verdict itself (any Yes against any Yes), not the stored one its row was built on.
               // 2026-12-13 (user: "Anyone else compares final?"): every row scores Final (LLM) -- also a value
               // Final (LLM) changed without an LLM answer (Progress Note codability, a type's specialty); a
               // field it left alone is Final's there, so its mark is unchanged.
               ...(llmRow && !scoreExtractedOnly()
                 ? { scored: checked ? scored : llmRow.processed ?? row.processed,
                     compare: row.id === "blank_junk" && checked ? blankJunkCompare(scored, scored) : llmRow.compare ?? row.compare }
                 : {}) };
    });
  }
  return out;
}

/** Admins (2026-12-09, user): Extracted, Extracted (LLM) and Final. Each Extracted is the row
 * built from that mode's copy of the page, so review-ui adds no rule of its own; Final,
 * Confidence and the marks stay the shown page's. */
function withExtractedModes(
  rows: PageRows,
  sections: ImagingSectionsProcessed,
  manifest: ImagingManifestDetails | null | undefined,
  extraction: ExtractionReviewResponse | null,
  pages: ExtractedPages | null | undefined,
): PageRows {
  if (!pages) return rows;
  const raw = pageCompareRows(pages.raw, sections, manifest, extraction);
  const llm = pageCompareRows(pages.llm, sections, manifest, extraction);
  const out = { ...rows };
  for (const key of Object.keys(rows) as (keyof PageRows)[]) {
    out[key] = rows[key].map((row) => ({
      ...row,
      extractedModes: {
        raw: raw[key].find((each) => each.id === row.id)?.extracted ?? row.extracted,
        llm: llm[key].find((each) => each.id === row.id)?.extracted ?? row.extracted,
        // 2026-12-09 (user): a value the LLM did not check shows light gray.
        llmChecked: Boolean(LLM_MODULE_OF_ROW[row.id] && (pages.llm.llmChecked ?? []).includes(LLM_MODULE_OF_ROW[row.id])),
      },
    }));
  }
  return out;
}

/** The Page Details rows of one page as the imaging endpoint returned it. Called again on the
 * other X-Extracted mode's copy of the page for the admin's Extracted / Extracted (LLM) columns. */
function pageCompareRows(
  page: ImagingPageResult,
  sections: ImagingSectionsProcessed,
  manifest: ImagingManifestDetails | null | undefined,
  extraction: ExtractionReviewResponse | null,
): Record<"member" | "quality" | "encounter" | "classification" | "provider", CompareRow[]> {
  // 2026-12-19 (user: "Dont skip anything except for Blank"): a junk page shows its values.
  const skipped = isSkippedBlankPage(page);
  const skip = skipped ? { skipped: true } : undefined;
  const memberShownSkip = memberSkip(page);
  // 2026-11-14 (user): name, DOB and member ID each carry their own confidence (Final);
  // rows written before that show the page's one member confidence on all three.
  const memberConfOf = (key: string) =>
    fmtConfidence(memberFieldConfidence(page, key,
      key === "member_name" ? page.memberName : key === "member_dob" ? page.memberDob : page.memberId),
    sections.member, memberShownSkip);
  // Scored against the manifest: a name or DOB that is not the member's counts as none
  // (2026-10-27, user). The values shown stay as read.
  const scoredPage = asManifestMember(page, manifest);
  // 2026-12-02 (user): the member and the model's other person, both shown; scored as No.
  const nameConflict = memberShownSkip ? null : memberNameConflict(page, manifest);
  const bits = pageBits(scoredPage, sections);
  // A value read is followed by whether it is the manifest member's: "Carl Rogers (Yes)",
  // "Trelegy Ellipta (No)" (2026-10-27, user). Nothing is added to Not Found / Skipped.
  const withMemberMatch = (shown: string, read: string | null | undefined, member: string | null | undefined) =>
    (read ?? "").trim() && (manifest?.member || manifest?.dob) && valueFound(shown)
      ? `${shown} (${(member ?? "").trim() ? "Yes" : "No"})`
      : shown;
  // Yes / No / Not Found against the page as read (2026-10-28, user).
  const memberMark = (member: string | null | undefined, read: string | null | undefined) =>
    (truth: string): "match" | "mismatch" | null => {
      const side = memberTruth(truth);
      if (!side) return null;
      return side === memberPipeline(read, Boolean((member ?? "").trim()), Boolean(memberShownSkip)) ? "match" : "mismatch";
    };
  const encounterKnown =
    Boolean(sections.encounter) ||
    (page.encounterType != null && String(page.encounterType).trim() !== "");
  const pageTypeKnown = Boolean(sections.junk || sections.codeable);
  const pageParts = splitPageType(page.pageType);
  const typeOut = pageTypeOut(page);
  // 2026-11-29 (user): a duplicate shows its original page's Page Type and Subtype (Extracted and
  // Final; the backend copies them) -- no longer Not Found.
  const pipelineDup = false;
  // Final: the document's first-page type; a page outside any document keeps its own.
  const finalParts = splitPageType(page.finalPageType || page.pageType);
  const codeableKnown =
    Boolean(sections.codeable) ||
    (page.isCodeable != null && String(page.isCodeable).trim() !== "");
  const qualityKnown = sections.quality ?? sections.hw;
  const stagedMemberIds = stagedField(extraction, "member_id")?.value;
  // No staged list: the member stage's own ID, still marked against the manifest's
  // (2026-11-19, user: a matching Member ID showed no "(Yes)").
  const memberIdShown = stagedMemberIds
    ? memberIdList(stagedMemberIds, manifest?.memberId, page.memberId)
    : text(page.memberId) && idKey(manifest?.memberId ?? "")
      ? `${text(page.memberId)} (${sameIdKey(idKey(text(page.memberId) ?? ""), idKey(manifest?.memberId ?? "")) ? "Yes" : "No"})`
      : page.memberId;
  // Member and provider rows show the stages' own results (member_extraction_results /
  // the member CSV; imaging_final / provider_signature.csv), never the key/value
  // extractor's raw pick in staging — that stays in the extraction pane.
  const providerCredentials = text(page.providerCredentials) || "";
  // Several signers: one per line, "1. Name" / "2. Name", credentials in the same order;
  // one signer: as before.
  const signers = (page.providerSigners ?? []).filter((signer) => text(signer.name));
  const numbered = (values: string[]) => values.map((value, index) => `${index + 1}. ${value}`).join("\n");
  const providerNameShown =
    signers.length > 1
      ? numbered(signers.map((signer) => properName(signer.name || "")))
      : properName(page.providerName || "") || NOT_FOUND;
  const credentialsShown =
    signers.length > 1
      ? numbered(signers.map((signer) => text(signer.credentials) || NOT_FOUND))
      : providerCredentials || NOT_FOUND;
  return {
    member: [
        sameValue(nameConflict
          ? `${memberDisplayName(page.memberName ?? "")} (Yes)\n${memberDisplayName(nameConflict)} (No)`
          : withMemberMatch(fmt(page.memberName && memberDisplayName(page.memberName), sections.member, memberShownSkip), page.memberName, scoredPage.memberName), memberConfOf("member_name"), {
          id: "name",
          label: "Member Name",
          truth: bits.memberName,
          presence: true,
          key: true,
          compare: memberMark(scoredPage.memberName, page.memberName),
        }),
        sameValue(withMemberMatch(displayIsoDates(fmt(page.memberDob, sections.member, memberShownSkip)), page.memberDob, scoredPage.memberDob), memberConfOf("member_dob"), {
          id: "dob",
          label: "Member DOB",
          truth: bits.memberDob,
          presence: true,
          key: true,
          compare: memberMark(scoredPage.memberDob, page.memberDob),
        }),
        // 2026-11-01 (user): every accepted, selected Member ID scored above 0.9 in
        // extraction.json, "Key: Value" one per line; else the member stage's own.
        sameValue(fmt(memberIdShown, sections.member, memberShownSkip), memberConfOf("member_id"), {
          id: "member_id",
          label: "Member ID",
          presence: true,
        }),
    ],
    quality: [
        sameValue(fmtHandwriting(pageTypeOf(page), sections.hw), fmtConfidence(page.handwrittenOrPrintedConfidence ?? null, sections.hw), {
          id: "handwriting",
          label: "Type (Printed/HW)",
          choices: TYPE_CHOICES,
        }),
        sameValue(fmtHandwrittenArea(page.handwrittenAreaPct, sections.hw), fmtConfidence(page.measuredConfidences?.handwritten_area, sections.hw), {
          id: "handwritten_area",
          label: "Handwritten %",
          choices: HW_AREA_CHOICES,
        }),
        // The confidence beside Is Readable is the readability confidence (v2), else the visibility model's.
        {
          ...sameValue(fmtReadability(page, sections.hw), fmtConfidence(
            page.readabilityConfidence ?? page.measuredConfidences?.visibility, sections.hw), {
            id: "visibility",
            label: "Is Readable?",
            choices: VISIBILITY_CHOICES,
          }),
          // 2026-12-10 (user): Final is imaging_final's, else the page's own (LLM, else Extracted).
          ...(page.finalReadable === true || page.finalReadable === false
            ? { processed: fmtReadability({ ...page, isReadable: page.finalReadable,
                                            readabilityRule: page.finalReadabilityRule ?? page.readabilityRule }, sections.hw) }
            : {}),
        },
        sameValue(fmtQualityTag(page.pageQualityTag, qualityKnown), fmtMeasurement(page.pageQualityConfidence, qualityKnown), {
          id: "quality",
          label: "Page Quality",
          choices: QUALITY_CHOICES,
          // A placeholder grade today (CLAUDE.md section 3): labelled, not scored.
          noMark: true,
        }),
        sameValue(fmtDegrees(page.orientationAngle, sections.rotation), fmtConfidence(page.measuredConfidences?.orientation, sections.rotation), {
          id: "orientation",
          label: "Text Orientation",
          truth: bits.rotation,
          // 2026-12-23 (user): compared as quarter turns -- 90 against 270 shows "!" (a match in accuracy); an empty /
          // NA ground truth is upright (0°), as accuracy scores it.
          compare: sections.rotation ? orientationCompare(page.orientationAngle) : undefined,
          // Shown solid like DOS / Member Name (2026-11-16, user).
          key: true,
        }),
        sameValue(fmtDegrees(page.tiltAngle, sections.rotation), fmtConfidence(page.measuredConfidences?.tilt, sections.rotation), {
          id: "tilt",
          label: "Tilt (Text)",
          noMark: true,
        }),
        sameValue(fmt(page.mirrored, sections.rotation), fmtConfidence(page.measuredConfidences?.mirrored, sections.rotation), {
          id: "mirrored",
          label: "Mirrored (Text)",
          choices: YES_NO_CHOICES,
        }),
    ],
    encounter: [
        sameValue(fmt(page.encounterType, encounterKnown, skip), fmtConfidence(
          // 2026-12-01 (user): Not Found reads 90%.
          notFoundValue(fmt(page.encounterType, encounterKnown, skip)) ? NOT_FOUND_CONFIDENCE
            : finalOr(page, "encounter_type", page.encounterConfidence),
          Boolean(sections.encounter), skip), {
          id: "encounter",
          label: "Encounter Type",
          choices: ENCOUNTER_TYPE_CHOICES,
        }),
        dosCompareRow(page, "from", sections.dos, skipped, bits.dosFrom),
        dosCompareRow(page, "to", sections.dos, skipped, bits.dosTo),
    ],
    classification: [
        (() => {
          const stored = fmtBlankOrJunk(page.blankOrJunk, sections.junk);
          const row = sameValue(fmtBlankOrJunk(page.blankOrJunk, sections.junk, page), fmtConfidence(finalOr(page, "blank_junk", page.blankJunkConfidence), sections.junk), {
            id: "blank_junk",
            label: "Is Blank or Junk?",
            truth: bits.blankJunk,
            choices: BLANK_JUNK_CHOICES,
            key: true,
          });
          // Scored on the stored verdict, as the accuracy report does. A duplicate is not part of
          // Blank / Junk (2026-11-15, user): it is scored on the Is Duplicate row only.
          // 2026-12-10 (user): Final is imaging_final's, else the page's own (LLM, else Extracted).
          const final = page.finalBlankOrJunk ? fmtBlankOrJunk(page.finalBlankOrJunk, sections.junk) : row.processed;
          // 2026-12-21 (user: "Why no match?"; Final / Client Junk, ground truth Junk, ticked against Extracted's
          // No): the tick is against the value the view shows (Final, Final (LLM) or Client), as the accuracy report
          // scores it.
          return { ...row, processed: final, compare: blankJunkCompare(stored, final) };
        })(),
        sameValue(fmtDuplicate(page.isDuplicate, page.pageTypeConfidence, sections.junk, page.duplicateOf, page.isPartialDuplicate, page.isDuplicateContent), fmtConfidence(duplicateDisplayConfidence(page.isDuplicate, page.pageTypeConfidence, page.isPartialDuplicate, page.duplicateConfidence, page.isDuplicateContent), sections.junk), {
          id: "duplicate",
          label: "Is Duplicate",
          choices: DUPLICATE_CHOICES,
          shown: duplicateShown,
          // 2026-11-16 (user): only Yes is a duplicate, as in the accuracy report; Partial
          // counts as No on both sides.
          compare: (truth: string) => {
            const expected = duplicateSide(truth);
            const actual = duplicateSide(fmtDuplicate(page.isDuplicate, page.pageTypeConfidence, sections.junk, page.duplicateOf, page.isPartialDuplicate, page.isDuplicateContent));
            if (!expected || !actual) return null;
            // 2026-12-21 (user): a ground-truth Partial matches Yes, No or Partial.
            if (expected === "partial") return "match";
            return (expected === "yes") === (actual === "yes") ? "match" : "mismatch";
          },
        }),
        {
          ...sameValue(pipelineDup ? NOT_FOUND : fmtPageType(shownParts(pageParts.family, pageParts.subtype, page.documentType).family, pageTypeKnown), fmtConfidence(finalOr(page, "page_type", page.pageTypeConfidence), pageTypeKnown), {
            id: "page_type",
            label: "Page Type",
            truth: bits.pageType,
            choices: PAGE_L1_CHOICES,
            key: true,
          }),
          processed: pipelineDup ? NOT_FOUND : fmtPageType(shownParts(finalParts.family, finalParts.subtype, page.documentType).family, pageTypeKnown),
          // A page Blank / Junk or Duplicate (Yes) on both sides is a Match whatever its type;
          // on one side only, the types are compared (2026-12-02, user; pageTypeOut).
          // Not Found only while empty: the reviewer can still type a type over it.
          // Page Type / Subtype offer the Final value like every other row (2026-11-16, user);
          // a duplicate (Yes) reads Not Found while empty.
          // Our L1 (an older client label still scores, gtPageTypeCanon.json), with
          // the accuracy report's rules: the better of Final and Extracted. Page
          // Subtype lists the L2s of the L1 picked, not saved yet; Specialty has no
          // entry yet (2026-10-26, user).
          compare: (truth: string) => {
            // 2026-12-02 (user): both sides out = Match; one side only: compared as any page.
            if (typeOut.gt && typeOut.pipeline && pageTypeKnown) return "match";
            if (!truth.trim() || !pageTypeKnown) return null;
            const final = pageTypeVerdict(truth, finalParts.family, finalParts.subtype, page.pageTypeSemantic, page.finalSpecialty ?? page.specialty);
            if (scoreFinalOnly()) return final === "match" || final === "partial" || final === "mismatch" ? final : null;
            const own = pageTypeVerdict(truth, pageParts.family, pageParts.subtype, page.pageTypeSemantic, page.specialty);
            if (scoreExtractedOnly()) return own === "match" || own === "partial" || own === "mismatch" ? own : null;
            if (final === "match" || own === "match") return "match";
            if (final === "partial" || own === "partial") return "partial";
            return final === "mismatch" || own === "mismatch" ? "mismatch" : null;
          },
        },
        {
          ...sameValue(pipelineDup ? NOT_FOUND : fmtPageType(shownParts(pageParts.family, pageParts.subtype, page.documentType).subtype, pageTypeKnown), fmtConfidence(page.subtypeConfidence, pageTypeKnown), {
            id: "page_subtype",
            label: "Page Subtype",
            choices: PAGE_L2_ALL,
            noMark: true,
          }),
          processed: pipelineDup ? NOT_FOUND : fmtPageType(shownParts(finalParts.family, finalParts.subtype, page.documentType).subtype, pageTypeKnown),
          l2Of: "page_type",
        },
        {
          ...sameValue(fmtSpecialty(page.specialty, pageParts.family, pageTypeKnown), fmtConfidence(finalOr(page, "specialty", page.specialtyConfidence), pageTypeKnown && SPECIALTY_FAMILIES.has((finalParts.family ?? "").trim().toLowerCase())), {
            id: "specialty",
            label: "Specialty",
            choices: SPECIALTY_CHOICES,
            noMark: true,
          }),
          processed: fmtSpecialty(page.finalSpecialty ?? page.specialty, finalParts.family, pageTypeKnown),
        },
        {
          ...sameValue(fmtCodeable(page.isCodeable, page.pageType, codeableKnown), fmtConfidence(finalOr(page, "codability", page.codabilityConfidence ?? finalOr(page, "page_type", page.pageTypeConfidence)), codeableKnown), {
            id: "codeable",
            label: "Is Codable or Not Codable?",
            truth: bits.codeable,
            choices: CODEABLE_CHOICES,
            key: true,
          }),
          ...(page.finalCodeable ? { processed: displayCodeable(page.finalCodeable) } : {}),
        },
        ...(isScoringAdmin() ? [
        // 2026-12-13 (user): below Codability, Main Note / Signature / Additional, admins only.
        // 2026-12-06 (Overview step 11): Note / Additional / Signature (the note-end page) in a
        // Progress Note document; the reviewer's answer is the note-end ground truth.
        sameValue(noteSectionLabel(page), page.isNoteEnd ? fmtConfidence(page.noteEndConfidence, true) : "", {
          id: "note_section",
          label: "Note Section",
          choices: NOTE_SECTION_CHOICES,
          compare: (truth: string) => {
            const expected = truth.trim().toLowerCase();
            if (!expected || !page.noteSection) return null;
            return foldNoteSection(expected) === foldNoteSection(noteSectionLabel(page)) ? "match" : "mismatch";
          },
        }),
        ] : []),
    ],
    provider: [
        sameValue(
          providerNameShown,
          fmtConfidence(page.providerSignatureConfidence, Boolean(page.providerName)),
          { id: "provider_name", label: "Provider Name" },
        ),
        {
          // The credentials on the provider the signature rows name.
          ...sameValue(
            credentialsShown,
            fmtConfidence(page.providerSignatureConfidence, Boolean(providerCredentials)),
            { id: "provider_credentials", label: "Provider Credentials", key: true, choices: CREDENTIAL_CHOICES },
          ),
          // Scored as the accuracy report scores it: any one credential shared
          // ('MD | NP' against 'MD, PhD') is a match.
          compare: (truth: string) => {
            // The ground truth may show as "1. MD" / "2. NP": compared as "MD, NP".
            const verdict = credentialsVerdict(signerList(truth) || truth, providerCredentials || undefined);
            return verdict == null ? null : verdict === "no" ? "mismatch" : "match";
          },
        },
        sameValue(
          yesNo(page.providerSignature) === "yes" ? "Yes" : yesNo(page.providerSignature) === "no" ? "No" : NOT_FOUND,
          fmtConfidence(page.providerSignatureConfidence, yesNo(page.providerSignature) != null),
          {
            id: "electronic_signature",
            label: "Provider Signature",
            presence: true,
            key: true,
          },
        ),
    ],
  };
}

function PageDetails({
  folderId,
  page,
  sections,
  onSaved,
  groundTruthLeave,
  compact = false,
  manifest,
  extraction = null,
  extractedPages = null,
  fullView = false,
}: {
  /** The full-screen Results drawer's copy (the keys go to the pane in view). */
  fullView?: boolean;
  folderId: string;
  page: ImagingPageResult;
  /** Admins: the page from both X-Extracted modes (Extracted and Extracted (LLM) columns). */
  extractedPages?: ExtractedPages | null;
  manifest?: ImagingManifestDetails | null;
  /** Staged key/value extraction: the Member ID list (2026-11-01, user). */
  extraction?: ExtractionReviewResponse | null;
  sections: ImagingSectionsProcessed;
  onSaved: (groundTruth: PageGroundTruth) => void;
  compact?: boolean;
  groundTruthLeave?: MutableRefObject<GroundTruthLeave | null>;
}) {
  const frozen = useChartFrozen();
  // 2026-11-25 (user): the testing user sees the chart's QA ground truth beside Ground Truth
  // (a column only when the chart has any).
  const [qaPages, keepQaPage] = useQaPages(folderId);
  const qaPage: QaPage | null = qaPages ? (qaPages[String(page.pageNumber)] ?? {}) : null;
  // The testing user edits QA ground truth here; Ground Truth is read only for them.
  const qaMode = qaPage !== null;
  const [editingId, setEditingId] = useState<string | null>(null);
  const [focusId, setFocusId] = useState<string | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [verdicts, setVerdicts] = useState<Record<string, "accept" | "enter">>({});
  useEffect(() => {
    setEditingId(null);
    setDraft(null);
    setSaving(false);
    setSaveError(null);
    setEdits({});
    setVerdicts({});
    setFocusId(null);
  }, [page.pageNumber, page.fileName]);

  const rawRows = withFinalLlm(
    withFinalFromDb(
      withExtractedModes(pageCompareRows(page, sections, manifest, extraction), sections, manifest, extraction, extractedPages),
      pageCompareRows(finalView(page), sections, manifest, extraction),
    ),
    page, sections, manifest, extraction,
  );
  const truthStored = storedGroundTruth(page.groundTruth);
  const stored: Record<string, string> = qaMode ? qaStoredValues(qaPage) : truthStored;
  // Pipeline values the untouched cells offer (filled as the cells render).
  const offered = useRef<Record<string, string>>({});
  const values = { ...stored, ...edits };
  const dupBoth = page.isDuplicate === true && /^(yes|y|1|true)\b/i.test((values.duplicate ?? "").trim());
  const rows = Object.fromEntries(Object.entries(rawRows).map(([section, list]) => [section, list.map((row) => {
    // 2026-12-20 (user: "In the GT clear the speciality and Subtype. Give them option to enter. But copy the L1 and
    // keep"): Page Subtype and Specialty are never prefilled from the algorithm -- the reviewer enters them; Page Type
    // (L1) is still copied.
    // 2026-12-20 (user: "In GT dont show the Subtype and Specialty for existing if it agrees"): a saved value that only
    // repeats the algorithm's (the old default copy) is not shown, nor marked.
    const fold = (value: string) => value.trim().toLowerCase();
    const repeats = (row.id === "specialty" || row.id === "page_subtype") && !edits[row.id]
      && Boolean((stored[row.id] ?? "").trim()) && fold(stored[row.id] ?? "") === fold(confirmedValue(row.scored ?? row.processed));
    const fitted = row.id === "specialty" || row.id === "page_subtype"
      ? { ...row, noOffer: true, ...(repeats ? { truthShown: "", noMark: true } : {}) } : row;
    return dupBoth && row.id !== "duplicate" ? { ...fitted, bothDuplicate: true } : fitted;
  })])) as typeof rawRows;
  // 2026-11-06 (user): nothing is checked across fields; Save never waits.
  const problems: Record<string, string> = {};
  // 2026-12-16 (user: "save button only when something changed"): a change is against what the cell shows -- its
  // saved value, else the algorithm's value it was prefilled with (Not Found = empty) -- so opening a cell or tabbing
  // through one without changing it shows no Save.
  const defaults = Object.fromEntries(Object.values(rows).flat().map((row) => [row.id, defaultTruth(row)]));
  const shownBefore = (id: string) => stored[id] || defaults[id] || "";
  const same = (a: string, b: string) =>
    a.trim() === b.trim() || ([a, b].every((v) => v.trim() === "" || v.trim() === NOT_FOUND));
  const dirty =
    Object.entries(edits).some(([id, value]) => !same(value, shownBefore(id))) ||
    (editingId != null && draft != null && !same(draft, edits[editingId] ?? shownBefore(editingId)));

  function finishReview() {
    setEditingId(null);
    setDraft(null);
  }

  function discardReview() {
    setEdits({});
    setVerdicts({});
    setSaveError(null);
    finishReview();
  }

  async function acceptAll(force = false): Promise<boolean> {
    if (qaMode) return saveQa();

    // Every field with no ground truth that the reviewer did not touch takes its Final value
    // (2026-11-04 / 11-05, user), as if each had been accepted.
    // (storedGroundTruth lists every field, "" when empty: an empty one must not hide the
    // Final value, so the Final values fill in after the merge, not under it.)
    const merged = { ...stored, ...edits };
    // Every untouched field with nothing saved stores what its cell shows -- the algorithm's value -- on any page
    // (2026-12-16, user: default copy with a tick; was the page's first save only, 2026-11-05).
    for (const [id, value] of Object.entries(offered.current)) {
      if (edits[id] === undefined && !(merged[id] ?? "").trim()) merged[id] = value;
    }
    if (editingId && draft != null) {
      merged[editingId] = normalizeEntry(editingId, draft) ?? draft.trim();
    }
    // 2026-11-06 (user): a Page Subtype that does not belong to the Page Type is cleared.
    if (!subtypeFitsType(merged.page_type, merged.page_subtype)) merged.page_subtype = "";
    const persistedChanged = [...PERSISTED_GT].some(
      (id) => (merged[id] ?? "") !== (stored[id] ?? ""),
    );
    // force (moving to another page, 2026-12-16): saved even unchanged, so Last Updated shows who went through it.
    if (!persistedChanged && !force) {
      if (editingId && draft != null && !PERSISTED_GT.has(editingId)) {
        setEdits((current) => ({ ...current, [editingId]: draft }));
      }
      finishReview();
      return true;
    }
    setSaving(true);
    setSaveError(null);
    // The page shows "Saving ground truth…" for every save, side pane or full screen (2026-12-16).
    window.dispatchEvent(new CustomEvent(GT_SAVING, { detail: true }));
    try {
      const saved = await savePageGroundTruth(folderId, groundTruthBody(page, merged));
      onSaved(saved);
      setEdits((current) => {
        const next = { ...current };
        if (editingId && draft != null) next[editingId] = draft;
        for (const id of PERSISTED_GT) delete next[id];
        return next;
      });
      finishReview();
      return true;
    } catch (err) {
      setSaveError(saveErrorMessage(err));
      return false;
    } finally {
      window.dispatchEvent(new CustomEvent(GT_SAVING, { detail: false }));
      setSaving(false);
    }
  }

  // 2026-12-16 (user): moving to another page saves this one as it stands -- every field as shown (the algorithm's
  // value, else the reviewer's entry) -- under the signed-in user's name. Not for a viewer, a signed-out user,
  // a chart marked Reviewed, or the testing user's QA mode.
  const sessionUser = readSession()?.user;
  // 2026-12-16 (user): reviewers only -- an admin moves between pages without saving.
  const canAutoSave = (sessionUser?.role === "reviewer" || sessionUser?.role === "lead") && !frozen && !qaMode;

  if (groundTruthLeave) {
    groundTruthLeave.current = {
      dirty,
      accept: acceptAll,
      discard: discardReview,
      autoSave: canAutoSave ? () => acceptAll(true) : undefined,
    };
  }
  useEffect(() => {
    return () => {
      if (groundTruthLeave) groundTruthLeave.current = null;
    };
  }, [groundTruthLeave]);

  // A page nobody has labelled offers the pipeline's values; read only (a chart marked
  // Reviewed), the compact pane shows Field / Final only.
  const gtWithTruth = Object.entries(page.groundTruth ?? {}).some(
    ([key, value]) =>
      key !== "pageNumber" &&
      key !== "sourcePageId" &&
      key !== "reviewedBy" &&
      key !== "reviewedAt" &&
      value != null &&
      String(value).trim() !== "",
  );
  // QA mode: "labelled" means the page has any QA value (else the pipeline's values are offered).
  const withTruth = qaMode ? Object.values(stored).some((value) => value.trim() !== "") : gtWithTruth;

  /** QA mode's Save (2026-11-25, user): the QA fields changed -- and, on a page with no QA yet,
   * the untouched ones' offered pipeline values, as Ground Truth's first save does -- to
   * qa_ground_truth. */
  async function saveQa(): Promise<boolean> {
    const merged: Record<string, string> = { ...stored, ...edits };
    if (!withTruth) {
      for (const [id, value] of Object.entries(offered.current)) {
        if (edits[id] === undefined && !(merged[id] ?? "").trim()) merged[id] = value;
      }
    }
    if (editingId && draft != null) merged[editingId] = normalizeEntry(editingId, draft) ?? draft.trim();
    if (!subtypeFitsType(merged.page_type, merged.page_subtype)) merged.page_subtype = "";
    const changed: Record<string, string> = {};
    for (const id of new Set([...Object.keys(stored), ...Object.keys(merged)])) {
      if ((merged[id] ?? "") !== (stored[id] ?? "")) changed[qaKey(id)] = merged[id] ?? "";
    }
    if (!Object.keys(changed).length) {
      finishReview();
      return true;
    }
    setSaving(true);
    setSaveError(null);
    try {
      const saved = await saveQaGroundTruth(folderId, page.pageNumber, changed);
      keepQaPage(String(page.pageNumber), saved.page ?? {});
      setEdits({});
      setVerdicts({});
      finishReview();
      return true;
    } catch (err) {
      setSaveError(saveErrorMessage(err));
      return false;
    } finally {
      setSaving(false);
    }
  }
  /** Set a field. 2026-11-06 (user): a Page Type change clears the Page Subtype, and the
   * reviewer is not asked for one. The cleared subtype is marked entered: an empty cell with no
   * mark would offer the Final subtype again (and take it on Save). */
  function setField(id: string, next: string, how: "accept" | "enter") {
    const clearSubtype = id === "page_type" && next !== shownPageType();
    const typed = typeFor(id, next);
    setVerdicts((current) => ({
      ...current,
      [id]: how,
      ...(clearSubtype || typed ? { page_subtype: "enter" as const } : {}),
      ...(typed ? { page_type: "enter" as const } : {}),
    }));
    setEdits((current) => ({
      ...current,
      [id]: next,
      ...(clearSubtype ? { page_subtype: "" } : {}),
      ...(typed ? { page_type: typed.type, page_subtype: typed.subtype } : {}),
    }));
  }
  /** 2026-11-16 (user): picking Blank / Junk or Duplicate sets the Page Type and Subtype to
   * match, still editable: Yes (Blank) -> Blank, Yes (Junk) -> Others (the pipeline's junk
   * default; change it to Letter/Fax, Cover Page ...). Duplicate Yes leaves them alone (2026-12-02,
   * user; was none). Back to No clears a type that was set this way. null: leave them alone. */
  function typeFor(id: string, next: string): { type: string; subtype: string } | null {
    const value = next.trim().toLowerCase();
    const current = shownPageType().trim().toLowerCase();
    if (id === "blank_junk") {
      if (value.startsWith("yes (blank")) return { type: "Blank", subtype: "" };
      // A junk type already there (Letter/Fax, Cover Page ...) is kept.
      if (value.startsWith("yes (junk")) return JUNK_PAGE_TYPES.has(current) ? null : { type: "Others", subtype: "" };
      if (value === "no" && (current === "blank" || current === "others")) return { type: "", subtype: "" };
      return null;
    }
    // 2026-12-02 (user): marking Duplicate Yes no longer clears the other metrics (Page Type /
    // Subtype stay as entered or offered).
    return null;
  }
  // The Page Type the reviewer sees: the ground truth, else the Final value offered.
  const shownPageType = () => (values.page_type ?? "").trim() || (offered.current.page_type ?? "");
  // 2026-11-19 (user): a page both the ground truth and the pipeline call Blank / Junk is not
  // compared: no tick or cross on any row but Is Blank or Junk and Codability.
  const bothBlankJunk =
    page.isDuplicate !== true &&
    // 2026-12-02 (user): an Invoice page is compared as any other page. 2026-12-23 (user: "shouldn't show as x
    // against invoice since it is junk"): not when both sides call it Blank / Junk (a real invoice is Main).
    lastBlankOrJunk(page).trim().toLowerCase().startsWith("yes") &&
    (page.groundTruth ? (blankJunkTruth(page.groundTruth) ?? "").toLowerCase().startsWith("yes") : false);
  // 2026-12-15 (user: "tab should focus the first cell of the member name and unedit it.. then down down should
  // work"): with no field open, Tab (or Down) puts the keys on the first ground-truth field without opening it,
  // Shift+Tab / Up on the last; then Tab / Down and Shift+Tab / Up move it, Enter opens it, Esc lets go. The pane
  // in view: the full-screen drawer while full screen, else the side pane.
  useEffect(() => {
    function onKey(event: globalThis.KeyboardEvent) {
      const key = event.key;
      if (key !== "ArrowDown" && key !== "ArrowUp" && key !== "Tab" && key !== "Enter" && key !== "Escape") return;
      // 2026-12-16 (user): Escape while a field is being edited closes that edit only; the next Escape leaves the
      // full view. (The field's own box may already have taken it.)
      const inBox = event.target instanceof HTMLElement
        && (event.target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName));
      if (key === "Escape" && editingId != null && !inBox && !event.defaultPrevented
        && Boolean(document.documentElement.dataset.fullView) === fullView) {
        event.preventDefault();
        setEditingId(null);
        setDraft(null);
        return;
      }
      if (editingId != null || frozen || event.altKey || event.ctrlKey || event.metaKey) return;
      if (Boolean(document.documentElement.dataset.fullView) !== fullView) return;
      const target = event.target as HTMLElement | null;
      if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
      const order = editableOrder();
      if (!order.length) return;
      const at = focusId != null ? order.indexOf(focusId) : -1;
      // Tab / arrows move the highlight, Enter opens it (2026-12-15, user: "tab should move it down").
      const opens = key === "Enter";
      if (opens || key === "Escape") {
        if (at < 0) return;
        // In the full view Escape lets go of the highlight and leaves the view in one press (2026-12-16).
        if (!(key === "Escape" && fullView)) event.preventDefault();
        if (key === "Escape") {
          setFocusId(null);
        } else {
          setEditingId(order[at]);
          setDraft(values[order[at]] ?? "");
        }
        return;
      }
      event.preventDefault();
      const back = key === "ArrowUp" || (key === "Tab" && event.shiftKey);
      const next = at < 0 ? (back ? order.length - 1 : 0) : Math.min(order.length - 1, Math.max(0, at + (back ? -1 : 1)));
      setFocusId(order[next]);
    }
    // Capture: a highlighted field takes Escape before the full view would close (2026-12-16).
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  });
  // The field the keys are on stays in view.
  useEffect(() => {
    const id = editingId ?? focusId;
    if (!id) return;
    const panes = Array.from(document.querySelectorAll<HTMLElement>(`[data-gt-row="${id}"]`));
    const row = panes.find((el) => Boolean(el.closest(".fullscreen-results-body")) === fullView) ?? panes[0];
    row?.scrollIntoView({ block: "nearest" });
  }, [focusId, editingId, fullView]);
  /** The fields Tab walks through, in the order the tables show them. */
  function editableOrder(): string[] {
    const list = [rows.member, rows.quality, rows.encounter, rows.classification, rows.provider].flat();
    return list
      .filter((row) => !row.noGroundTruth && !row.gtHidden && !row.fixedNa && !row.fixedText)
      .map((row) => row.id);
  }
  const sectionProps = {
    marksOff: bothBlankJunk,
    invoiceMarks: !bothBlankJunk && algoInvoicePage(page),
    compact,
    withTruth,
    offered,
    problems,
    // QA mode: QA stays editable on a Reviewed chart (the freeze is the client's ground truth).
    readOnly: qaMode ? false : Boolean(frozen),
    qaMode,
    truthValues: truthStored,
    values,
    editingId,
    focusId,
    saving,
    verdicts,
    onAccept: (id: string, next: string) => {
      setEditingId(null);
      setDraft(null);
      setSaveError(null);
      setField(id, next, "accept");
    },
    onCommit: (id: string, next: string) => {
      // Saved: the highlight goes on to the next field (2026-12-15, user: "Enter should also move to the next field").
      const order = editableOrder();
      setEditingId(null);
      setFocusId(order[order.indexOf(id) + 1] ?? id);
      setDraft(null);
      setSaveError(null);
      setField(id, next, "enter");
    },
    onCancel: () => {
      if (editingId) setFocusId(editingId);
      setEditingId(null);
      setDraft(null);
      setSaveError(null);
    },
    onDraft: (value: string) => {
      setDraft(value);
      setSaveError(null);
    },
    onStartEdit: (id: string) => {
      setFocusId(id);
      setEditingId(id);
      setDraft(values[id] ?? "");
    },
    onMove: (id: string, next: string | null, dir: 1 | -1, open = false) => {
      if (next != null) setField(id, next, "enter");
      setSaveError(null);
      // Keep the change and put the keys on the next / previous field: Down / Up only highlight it, Tab opens it
      // as before (2026-12-15, user: "Tab should still work").
      const order = editableOrder();
      const to = order[order.indexOf(id) + dir];
      setFocusId(to ?? id);
      setEditingId(open && to ? to : null);
      setDraft(open && to ? (values[to] ?? "") : null);
    },
  };
  // Save / Discard show once something was changed; saving then stores the untouched fields'
  // offered Final values too (2026-11-04, user). (An always-shown Save was dropped 2026-11-05.)
  const saveBar = dirty ? (
    <span className="imaging-gt-savebar">
      <button
        type="button"
        className="imaging-gt-save"
        aria-label="Save"
        title="Save"
        disabled={saving}
        onClick={() => void acceptAll()}
      >
        <Save size={15} aria-hidden="true" />
        Save
      </button>
      <button
        type="button"
        className="imaging-gt-discard"
        aria-label="Discard"
        title="Discard"
        disabled={saving}
        onClick={discardReview}
      >
        <CircleMinus size={15} aria-hidden="true" />
        Discard
      </button>
    </span>
  ) : null;

  return (
    <QaTruthContext.Provider value={qaPage}>
    <div className="imaging-page-details">
      {saveError ? <p className="imaging-gt-error">{saveError}</p> : null}
      <CompareSection
        {...sectionProps}
        title="Member Extraction"
        toolbar={saveBar}
        rows={rows.member}
      />
      <CompareSection
        {...sectionProps}
        title="Page Quality & Orientation"
        rows={rows.quality}
      />
      <CompareSection
        {...sectionProps}
        title="Encounter Info"
        rows={rows.encounter}
      />
      <CompareSection
        {...sectionProps}
        title="Page Classification"
        rows={rows.classification}
      />
      {/* On every page (2026-11-13, user; was hidden on blank / junk pages since 2026-11-06):
          a page the pipeline calls junk can still carry a provider the reviewer labels. */}
      {<CompareSection
        {...sectionProps}
        title="Provider Extraction"
        rows={rows.provider}
      />}
    </div>
    </QaTruthContext.Provider>
  );
}

/** Page numbers as "1, 2, 5-7". */
function pageList(numbers: number[]): string {
  const sorted = [...new Set(numbers)].sort((x, y) => x - y);
  const parts: string[] = [];
  for (let i = 0; i < sorted.length; i += 1) {
    let j = i;
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j += 1;
    parts.push(j > i + 1 ? `${sorted[i]}-${sorted[j]}` : j === i + 1 ? `${sorted[i]}, ${sorted[j]}` : `${sorted[i]}`);
    i = j;
  }
  return parts.join(", ");
}

/** Member verification as the rejection rule reads it (2026-10-27, user): the manifest
 * member -- the pages its name was found on and the pages that verified (name with DOB or
 * Member ID) -- then every other name the pages carry, and the chart's verdict (2026-11-29, the
 * client's workbook): 5 wrong-member pages allowed at 50+ pages, else 10% rounded up; more
 * rejects, or splits when they are all in the first / last 5 pages. */
/** Member Verification (its own tab, 2026-10-27, user), with the manifest matching of the
 * accuracy and Page Details' (Yes) / (No) (memberMatch.ts) on the values the member stage
 * extracted: one row per name -- the manifest member, then every other name -- with its
 * pages, the pages whose name, DOB and Member ID match the manifest, and the pages that
 * match overall (the member's name with the DOB or the Member ID). Then the decision:
 * 5 pages naming someone else allowed at 50+ pages, else 10% rounded up; more rejects or splits. */
/** The reviewer's Accept / Reject for the member, saved as chart ground truth
 * (chart_ground_truth, 2026-10-28, user). Like the other ground-truth cells: pick Accept or
 * Reject, it reads "Accept ✓", then Save (floppy) or Discard; a tick when the saved answer
 * agrees with the decision. Once saved it is read only until the pen opens it again. */
function MemberDecisionGroundTruth({ folderId, decision }: { folderId: string; decision: string }) {
  const frozen = useChartFrozen();
  const [saved, setSaved] = useState<ChartGroundTruth | null>(null);
  const [draft, setDraft] = useState<"accept" | "reject" | null | undefined>(undefined);
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    getChartGroundTruth(folderId)
      .then((gt) => !cancelled && setSaved(gt))
      .catch(() => !cancelled && setSaved({}));
    return () => {
      cancelled = true;
    };
  }, [folderId]);
  const stored = saved?.memberDecision ?? null;
  const shown = draft === undefined ? stored : draft;
  const dirty = draft !== undefined && draft !== stored;
  // A saved answer shows alone, with the pen; none saved yet: both choices.
  const choosing = !stored || editing;
  async function save() {
    if (!dirty) return;
    setSaving(true);
    setError(null);
    try {
      setSaved(await saveChartGroundTruth(folderId, { memberDecision: draft ?? null }));
      setDraft(undefined);
      setEditing(false);
    } catch (err) {
      setError(saveErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }
  const agrees = stored && !dirty ? (stored === "accept") === (decision === "Accept") : null;
  const label = (value: "accept" | "reject") => (value === "accept" ? "Accept" : "Reject");
  return (
    <div className="member-decision-gt">
      <span className="member-decision-label">Ground truth:</span>
      {choosing ? null : (
        <>
          <span className={`imaging-gt-discard member-decision-btn is-${stored} is-active is-static`}>
            {label(stored as "accept" | "reject")}
            <Check size={13} strokeWidth={2.6} aria-hidden="true" />
          </span>
          <button
            type="button"
            className="imaging-gt-pen"
            aria-label="Edit the member decision"
            title={frozen ? frozenNote(frozen) : "Edit"}
            disabled={Boolean(frozen)}
            onClick={() => setEditing(true)}
          >
            <Pencil size={11} strokeWidth={2.4} aria-hidden="true" />
          </button>
        </>
      )}
      {!choosing ? null : (["accept", "reject"] as const).map((option) => (
        <button
          key={option}
          type="button"
          className={`imaging-gt-discard member-decision-btn is-${option}${shown === option ? " is-active" : ""}`}
          aria-pressed={shown === option}
          disabled={saving || saved == null || Boolean(frozen)}
          onClick={() => setDraft(shown === option ? null : option)}
          title={frozen ? frozenNote(frozen) : shown === option ? "Click again to clear" : `Mark the member ${label(option)}`}
        >
          {label(option)}
          {shown === option ? <Check size={13} strokeWidth={2.6} aria-hidden="true" /> : null}
        </button>
      ))}
      {dirty ? (
        <span className="imaging-gt-savebar">
          <button type="button" className="imaging-gt-save" aria-label="Save" title="Save" disabled={saving} onClick={() => void save()}>
            <Save size={15} aria-hidden="true" />
            {saving ? "Saving…" : "Save"}
          </button>
          <button
            type="button"
            className="imaging-gt-discard"
            aria-label="Discard"
            title="Discard"
            disabled={saving}
            onClick={() => {
              setDraft(undefined);
              setEditing(false);
              setError(null);
            }}
          >
            <CircleMinus size={15} aria-hidden="true" />
            Discard
          </button>
        </span>
      ) : editing ? (
        <button
          type="button"
          className="imaging-gt-discard"
          onClick={() => {
            setEditing(false);
            setError(null);
          }}
        >
          <X size={14} aria-hidden="true" />
          Cancel
        </button>
      ) : null}
      {agrees == null ? null : (
        <span className={agrees ? "cmp-match" : "cmp-mismatch"}>
          {agrees ? "✓ matches the decision" : "✕ differs from the decision"}
        </span>
      )}
      {error ? <span className="imaging-gt-hint">{error}</span> : null}
    </div>
  );
}

type RejectionTab = "member" | "quality" | "service" | "duplicate";

/** Rejection Rules (2026-11-01, user): Member Verification, Image Quality, Service Date,
 * Duplicates (2026-12-05, user). */
function RejectionRules({
  member,
  pages,
  manifest,
  sections,
}: {
  member: ReactNode;
  pages: ImagingPageResult[];
  manifest?: ImagingManifestDetails | null;
  sections: ImagingSectionsProcessed;
}) {
  const [tab, setTab] = useState<RejectionTab>("member");
  const quality = imageQualityRows(pages);
  const service = serviceDateReview(pages, manifest);
  const duplicates = duplicateRows(pages);
  const tabs: [RejectionTab, string][] = [
    ["member", "Member Verification"],
    ["quality", `Image Quality (${quality.length})`],
    ["service", `Service Window${service.verdict === "in" || service.verdict === "no_window" ? "" : " ⚠"}`],
    ["duplicate", `Duplicates (${duplicates.filter((r) => r.kind === "duplicate").length})`],
  ];
  return (
    <div className="rejection-rules">
      <div className="rejection-subtabs" role="tablist">
        {tabs.map(([id, label]) => (
          <button key={id} type="button" role="tab" aria-selected={tab === id}
            className={tab === id ? "active" : ""} onClick={() => setTab(id)}>
            {label}
          </button>
        ))}
      </div>
      {tab === "member" ? member : null}
      {tab === "quality" ? <ImageQualityTable rows={quality} processed={Boolean(sections.quality ?? sections.hw)} /> : null}
      {tab === "service" ? <ServiceDateTable review={service} processed={Boolean(sections.dos)} /> : null}
      {tab === "duplicate" ? <DuplicateTable rows={duplicates} processed={Boolean(sections.junk)} /> : null}
    </div>
  );
}

/** The quality grade the algorithm measured (score >= 0.70 High, >= 0.40 Medium, else
 * Low), before any downgrade (handwritten High -> Medium, OCR overlap). */
export function algorithmQuality(score: number | null | undefined): string | null {
  if (score == null || Number.isNaN(score)) return null;
  const s = score > 1 ? score / 100 : score;
  return s >= 0.7 ? "High" : s >= 0.4 ? "Medium" : "Low";
}

type QualityRow = { page: ImagingPageResult; quality: string | null; reasons: string[] };

/** Why a page is Not readable, by its rule, in a few words (2026-11-29, user). */
function notReadableReason(page: ImagingPageResult): string {
  const rate = page.ocrMatchRate;
  switch ((page.readabilityRule ?? "").toUpperCase()) {
    case "R1":
      return `Text match ${rate == null ? "under 25%" : `${Math.round(rate * 100)}%`} across OCR (< 25%)`;
    case "R3":
      return "Not visible (page-tag model), little text";
    case "R4":
      return "Text is gibberish (over 60%)";
    case "R5":
      return "Blurred / faint image";
    case "E1":
      return "Text cut at the page edge";
    default:
      return "Not readable";
  }
}

/** Page Quality scores under this (0-1) are listed in Image Quality (2026-11-29, user: 40/100). */
export const IMAGE_QUALITY_SCORE_BELOW = 0.4;

/** Image Quality in Rejection Rules (2026-11-29, user): a page that is not Blank and either Is
 * Readable? No (an older run: its visibility No), or its Page Quality score under 40/100. */
export function imageQualityRows(pages: ImagingPageResult[]): QualityRow[] {
  const out: QualityRow[] = [];
  for (const page of pages) {
    if (isBlankPage(page)) continue;
    const quality = algorithmQuality(page.pageQualityConfidence);
    const reasons: string[] = [];
    // Sharp reasons (2026-11-29, user): what made the page unreadable, in a few words.
    if (page.isReadable === false) reasons.push(notReadableReason(page));
    else if (page.isReadable == null && page.isVisible === false) reasons.push("Not visible (page-tag model)");
    const raw = page.pageQualityConfidence;
    const score = raw == null || Number.isNaN(raw) ? null : raw > 1 ? raw / 100 : raw;
    if (score != null && score < IMAGE_QUALITY_SCORE_BELOW) reasons.push(`Page Quality ${Math.round(score * 100)}/100 (< 40)`);
    if (reasons.length) out.push({ page, quality, reasons });
  }
  return out;
}

function ImageQualityTable({ rows, processed }: { rows: QualityRow[]; processed: boolean }) {
  if (!processed) return <div className="ocr-empty">{YET_TO_PROCESS}</div>;
  if (rows.length === 0) {
    return <div className="ocr-empty">No page is unreadable or low quality.</div>;
  }
  return (
    <div className="member-rejection">
      <p className="rejection-note">
        Pages (not blank) that are not readable, or whose Page Quality score is under 40/100:{" "}
        <strong>{rows.length}</strong> ({pageList(rows.map((r) => r.page.pageNumber))}).
      </p>
      <table className="imaging-summary-table imaging-rejection-table image-quality-table">
        <thead>
          <tr>
            <th scope="col">Page</th>
            <th scope="col">Printed / HW</th>
            <th scope="col">Page Quality</th>
            <th scope="col">Is Readable?</th>
            <th scope="col">Text Match Rate (across OCR)</th>
            <th scope="col">Why</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ page, quality, reasons }) => (
            <tr key={`${page.pageNumber}-${page.fileName}`}>
              <td>{page.pageNumber}</td>
              <td>{pageTypeOf(page) || NOT_FOUND}</td>
              {/* The Final Quality (after routing), the algorithm's score beside it. */}
              <td>{(() => {
                const tag = (page.pageQualityTag ?? "").trim();
                const shown = tag ? tag.charAt(0).toUpperCase() + tag.slice(1).toLowerCase() : quality;
                return shown ? `${shown} (${fmtMeasurement(page.pageQualityConfidence)})` : NOT_FOUND;
              })()}</td>
              <td>{fmtReadability(page)}</td>
              <td>{page.ocrMatchRate == null ? NOT_FOUND : `${Math.round(page.ocrMatchRate * 100)}%`}</td>
              <td>{reasons.join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

type DuplicateRow = {
  page: ImagingPageResult;
  original: ImagingPageResult | null;
  originalName: string;
  /** duplicate: the blank / junk stage marked it a duplicate (Blank / Junk "No", values from the
   * original); copy: a 100% text match a hard block kept as its own Main page ("Copy of N"). */
  kind: "duplicate" | "copy";
};

/** Duplicates in Rejection Rules (2026-12-05, user: "show pages and which it is duplicate of"):
 * every page the blank / junk stage marked a duplicate, with its original, then the "Copy of N"
 * pages (same text, kept by a hard block). Display only: the verdicts are the pipeline's
 * (modules/blank_junk/dup_rules.py). */
export function duplicateRows(pages: ImagingPageResult[]): DuplicateRow[] {
  const byName = new Map(pages.map((page) => [page.fileName.trim().toLowerCase(), page]));
  const rows: DuplicateRow[] = [];
  for (const page of [...pages].sort((a, b) => a.pageNumber - b.pageNumber)) {
    const kind = page.isDuplicate === true ? "duplicate" : page.isDuplicateContent === true ? "copy" : null;
    if (!kind) continue;
    const originalName = (page.duplicateOf ?? "").trim();
    rows.push({ page, original: byName.get(originalName.toLowerCase()) ?? null, originalName, kind });
  }
  return rows.sort((a, b) => (a.kind === b.kind ? a.page.pageNumber - b.page.pageNumber : a.kind === "duplicate" ? -1 : 1));
}

function DuplicateTable({ rows, processed }: { rows: DuplicateRow[]; processed: boolean }) {
  if (!processed) return <div className="ocr-empty">{YET_TO_PROCESS}</div>;
  if (rows.length === 0) return <div className="ocr-empty">No page is a duplicate of another.</div>;
  const dups = rows.filter((r) => r.kind === "duplicate");
  const copies = rows.filter((r) => r.kind === "copy");
  return (
    <div className="member-rejection">
      <p className="rejection-note">
        Duplicate pages: <strong>{dups.length}</strong>
        {dups.length ? ` (${pageList(dups.map((r) => r.page.pageNumber))})` : ""}
        {copies.length ? (
          <>; same text kept as its own page (Copy of): <strong>{copies.length}</strong> ({pageList(copies.map((r) => r.page.pageNumber))})</>
        ) : null}
        .
      </p>
      <table className="imaging-summary-table imaging-rejection-table">
        <thead>
          <tr>
            <th scope="col">Page</th>
            <th scope="col">Duplicate of</th>
            <th scope="col">Text match</th>
            <th scope="col">Verdict</th>
            <th scope="col">Page type (original)</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ page, original, originalName, kind }) => (
            <tr key={`${page.pageNumber}-${page.fileName}`}>
              <td>{page.pageNumber}</td>
              <td>
                {original ? `Page ${original.pageNumber}` : originalName || NOT_FOUND}
                {original ? <span className="member-rejection-role"> ({original.fileName})</span> : null}
              </td>
              <td>{page.duplicateConfidence == null ? NOT_FOUND : `${Math.round(page.duplicateConfidence * 100)}%`}</td>
              <td>{kind === "duplicate" ? "Duplicate (values from the original)" : "Copy of: kept as its own page (a hard block)"}</td>
              <td>{(original && (original.finalPageType || original.pageType)) || NOT_FOUND}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** A pipeline date as YYYY-MM-DD ("" for none or a 2222 placeholder). */
function isoOf(value: string | null | undefined): string {
  const t = String(value ?? "").trim();
  let m = /^(\d{4})-(\d{2})-(\d{2})/.exec(t);
  const iso = m ? `${m[1]}-${m[2]}-${m[3]}` : (m = /^(\d{1,2})[/-](\d{1,2})[/-](\d{4})/.exec(t))
    ? `${m[3]}-${m[1].padStart(2, "0")}-${m[2].padStart(2, "0")}` : "";
  return iso.startsWith("2222") ? "" : iso;
}

/** One encounter (continuity document) of Main pages: its pages and its date of service. */
type ServiceEncounter = {
  encounter: number | null;
  startPage: number;
  endPage: number;
  from: string;
  to: string;
  status: "in" | "out" | "none";
};
type ServiceReview = {
  from: string | null;
  to: string | null;
  words: string | null;
  measure: string | null;
  rows: ServiceEncounter[];
  verdict: "in" | "out_of_time_frame" | "requested_dos_missing" | "no_window";
};

/** Service Date (2026-11-01, user; per encounter 2026-11-03): each encounter of Main pages
 * (its continuity document; a Main page in none stands alone) against the requested window
 * the service note gives. The encounter's DOS is its Final DOS, else its first dated page's
 * (Final, then Extracted). Out of Time Frame: encounters are dated but none is inside;
 * Requested DOS Missing: no encounter has a date; no window: Not Available, every encounter
 * passes. */
export function serviceDateReview(pages: ImagingPageResult[], manifest?: ImagingManifestDetails | null): ServiceReview {
  const from = manifest?.serviceFrom ?? null;
  const to = manifest?.serviceTo ?? null;
  const groups: { encounter: number | null; pages: ImagingPageResult[] }[] = [];
  const byDocument = new Map<number, ImagingPageResult[]>();
  for (const page of [...pages].sort((a, b) => a.pageNumber - b.pageNumber)) {
    if (isBlankJunkPage(page) || page.isDuplicate === true) continue;
    if (page.documentSeq == null) {
      groups.push({ encounter: null, pages: [page] });
      continue;
    }
    let members = byDocument.get(page.documentSeq);
    if (!members) {
      members = [];
      byDocument.set(page.documentSeq, members);
      groups.push({ encounter: page.documentSeq, pages: members });
    }
    members.push(page);
  }
  const rows: ServiceEncounter[] = groups.map(({ encounter, pages: members }) => {
    const dated = members.find((page) => isoOf(page.finalDosFrom) || isoOf(page.dosFrom));
    const start = dated ? isoOf(dated.finalDosFrom) || isoOf(dated.dosFrom) : "";
    const end = dated ? isoOf(dated.finalDosTo) || isoOf(dated.dosTo) || start : "";
    const startPage = members[0].pageNumber;
    const endPage = members[members.length - 1].pageNumber;
    if (!start) return { encounter, startPage, endPage, from: "", to: "", status: "none" };
    // No requested window (2026-11-01, user): Not Available, every encounter passes.
    const inside = !from || !to || (end >= from && start <= to);
    return { encounter, startPage, endPage, from: start, to: end, status: inside ? "in" : "out" };
  });
  const dated = rows.filter((r) => r.status !== "none");
  const verdict: ServiceReview["verdict"] = !from || !to ? "no_window"
    : dated.length === 0 ? "requested_dos_missing"
    : dated.some((r) => r.status === "in") ? "in" : "out_of_time_frame";
  return { from, to, words: manifest?.serviceWindowText ?? null, measure: manifest?.measure ?? null, rows, verdict };
}

const SERVICE_VERDICT: Record<ServiceReview["verdict"], string> = {
  in: "In time frame",
  out_of_time_frame: "Reject: Missing Service Note/DOS — Out of Time Frame",
  requested_dos_missing: "Reject: Missing Service Note/DOS — Requested DOS Missing",
  no_window: "Service date range: Not Available — every encounter passes",
};

function ServiceDateTable({ review, processed }: { review: ServiceReview; processed: boolean }) {
  if (!processed) return <div className="ocr-empty">{YET_TO_PROCESS}</div>;
  const outside = review.rows.filter((r) => r.status === "out");
  const inside = review.rows.filter((r) => r.status === "in");
  return (
    <div className="member-rejection">
      <p className="rejection-note">
        Requested DOS{review.measure ? ` (${review.measure})` : ""}:{" "}
        <strong>{review.from && review.to ? `${displayIsoDates(review.from)} – ${displayIsoDates(review.to)}` : "Not Available"}</strong>
        {review.words ? <span className="member-rejection-role"> from “{review.words}”</span> : null}
      </p>
      <p className={`member-rejection-verdict${review.verdict === "in" || review.verdict === "no_window" ? "" : " reject"}`}>
        <strong>{SERVICE_VERDICT[review.verdict]}</strong>
        {review.verdict !== "no_window" ? ` — ${inside.length} encounter(s) inside, ${outside.length} outside, ${review.rows.length - inside.length - outside.length} without a date.` : ""}
      </p>
      <table className="imaging-summary-table imaging-rejection-table">
        <thead>
          <tr>
            <th scope="col">Encounter</th>
            <th scope="col">Page start</th>
            <th scope="col">Page end</th>
            <th scope="col">DOS from</th>
            <th scope="col">DOS to</th>
            <th scope="col">Service window</th>
          </tr>
        </thead>
        <tbody>
          {review.rows.map(({ encounter, startPage, endPage, from, to, status }) => (
            <tr key={`${encounter ?? "p"}-${startPage}`} className={status === "out" ? "row-reject" : undefined}>
              <td>{encounter ?? "—"}</td>
              <td>{startPage}</td>
              <td>{endPage}</td>
              <td>{from ? displayIsoDates(from) : NOT_FOUND}</td>
              <td>{to ? displayIsoDates(to) : NOT_FOUND}</td>
              <td>{review.verdict === "no_window" ? "Pass (no range)" : status === "in" ? "In Time Frame" : status === "out" ? "Out of Time Frame" : "No DOS"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function MemberVerificationTable({
  rows,
  pages,
  manifest,
  verificationProcessed,
  folderId,
}: {
  rows: ImagingVerificationDetails[];
  pages: ImagingPageResult[];
  manifest?: ImagingManifestDetails | null;
  verificationProcessed: boolean;
  folderId: string;
}) {
  if (rows.length === 0) {
    return (
      <div className="ocr-empty">
        {verificationProcessed ? "No member verification summary for this chart." : YET_TO_PROCESS}
      </div>
    );
  }
  const summary = rows[0];
  const memberName = manifest?.member || summary.matchedName || "";
  const folded = (value: string) => value.trim().replace(/\s+/g, " ").toLowerCase();
  const read = (value: string | null | undefined) => {
    const text = (value ?? "").trim();
    return text && text.toUpperCase() !== "N/A" ? text : "";
  };
  // Pages the member stage read (it skips blank / junk / duplicate pages).
  const checked = pages.filter((p) => p.memberPageStatus || read(p.memberName));
  const isMember = (name: string) => Boolean(name) && nameMatchesManifest(name, memberName);
  const dobMatch = (p: ImagingPageResult) => dobMatchesManifest(p.memberDob, manifest?.dob);
  const idMatch = (p: ImagingPageResult) =>
    Boolean(read(p.memberId)) && Boolean(manifest?.memberId) && folded(read(p.memberId)) === folded(manifest?.memberId ?? "");
  // 2026-12-02 (user): a page whose model picked another person (accepted, selected, model_score
  // > 0.9) is that person's: a wrong-member page, a candidate for rejection.
  const conflictOf = (p: ImagingPageResult) => memberNameConflict(p, manifest);
  const nameMatch = (p: ImagingPageResult) => isMember(read(p.memberName)) && !conflictOf(p);
  const overall = (p: ImagingPageResult) => nameMatch(p) && (dobMatch(p) || idMatch(p));

  type NameRow = { name: string; member: boolean; pages: ImagingPageResult[] };
  const member: NameRow = { name: memberName, member: true, pages: checked.filter(nameMatch) };
  // Every name is the one Page Details shows for the page (its final Member Name), nothing
  // else (2026-10-27, user): a page showing someone else is that name's, and a wrong-member
  // page.
  const others = new Map<string, NameRow>();
  for (const page of checked) {
    const shown = conflictOf(page) ?? read(page.memberName);
    const key = folded(shown);
    if (!key || nameMatch(page)) continue;
    const row = others.get(key) ?? { name: memberDisplayName(shown) || shown, member: false, pages: [] };
    row.pages.push(page);
    others.set(key, row);
  }
  const nameRows = [member, ...[...others.values()].sort((x, y) => y.pages.length - x.pages.length)];
  const wrongPages = new Set([...others.values()].flatMap((row) => row.pages.map((p) => p.pageNumber)));
  const matched = checked.filter(overall);
  // As the member stage (what_if_rules, 2026-11-29, user; the client's workbook): 5 wrong-member
  // pages allowed in a chart of 50+ pages, else 10% rounded up; one more rejects, or splits when every
  // such page is in the first or last 5 pages. No page naming the member: Reject.
  const allowed = pages.length >= 50 ? 5 : Math.ceil(pages.length * 0.1);
  const threshold = allowed + 1;
  const atEdges =
    wrongPages.size > 0 && [...wrongPages].every((n) => n <= 5 || n > pages.length - 5);
  const decision =
    checked.length === 0
      ? "Skipped"
      : matched.length === 0
        ? "Reject"
        : wrongPages.size < threshold
          ? "Accept"
          : atEdges
            ? "Split"
            : "Reject";
  const stored = (summary.finalStatus ?? "").toLowerCase();
  const storedDecision =
    stored === "failed" ? "Reject" : stored === "verified" ? "Accept" : stored === "split" ? "Split" : null;
  const cell = (list: ImagingPageResult[]) =>
    list.length ? (
      <>
        <strong>{list.length}</strong> <span className="member-rejection-role">({pageList(list.map((p) => p.pageNumber))})</span>
      </>
    ) : (
      "0"
    );

  return (
    <div className="member-rejection">
      <table className="imaging-summary-table imaging-rejection-table">
        <thead>
          <tr>
            <th scope="col">Name</th>
            <th scope="col">Pages</th>
            <th scope="col">Name Match</th>
            <th scope="col">DOB Match</th>
            <th scope="col">Member ID Match</th>
            <th scope="col">Overall Match</th>
          </tr>
        </thead>
        <tbody>
          {nameRows.map((row) => (
            <tr key={`${row.member ? "m" : "o"}-${row.name}`}>
              <td>
                {row.member ? <strong>{fmt(memberDisplayName(row.name), verificationProcessed)}</strong> : row.name}
                <span className="member-rejection-role"> {row.member ? "(manifest)" : "(other name)"}</span>
              </td>
              <td className="imaging-decision-reason">{cell(row.pages)}</td>
              {/* An other name: only the pages it is on (2026-10-27, user). The member's DOB and
                  Member ID: every page carrying them, with or without the name. */}
              <td>{row.member ? cell(row.pages) : null}</td>
              <td className="imaging-decision-reason">{row.member ? cell(checked.filter(dobMatch)) : null}</td>
              <td className="imaging-decision-reason">
                {!row.member ? null : manifest?.memberId ? (
                  cell(checked.filter(idMatch))
                ) : (
                  <span className="member-rejection-role">no ID in manifest</span>
                )}
              </td>
              <td className="imaging-decision-reason">{row.member ? cell(row.pages.filter(overall)) : null}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="member-rejection-verdict">
        Final decision:{" "}
        <strong className={decision === "Reject" ? "cmp-mismatch" : decision === "Accept" ? "cmp-match" : undefined}>
          {decision}
        </strong>{" "}
        · {matched.length} of {checked.length} pages matched · {wrongPages.size} wrong-member{" "}
        {wrongPages.size === 1 ? "page" : "pages"} ({allowed} allowed of {pages.length}; more rejects, or splits when
        all are in the first or last 5 pages{matched.length === 0 && checked.length ? "; no page names the member: Reject" : ""})
        {decision === "Split" ? ` · split pages: ${pageList([...wrongPages])}` : ""}
        {storedDecision && storedDecision !== decision ? ` · pipeline run said ${storedDecision} (re-run the member stage)` : ""}
      </p>
      <MemberDecisionGroundTruth folderId={folderId} decision={decision} />
    </div>
  );
}

type DocumentRow = {
  seq: number;
  startPage: number;
  endPage: number;
  pageType: string | null;
  encounterType: string | null;
  dosFrom: string | null;
  dosTo: string | null;
  /** Every page is junk: a junk group (shares the document numbering), no visit. */
  junk: boolean;
  /** 2026-12-09 (user): the first page is shared with the encounter before (a new note starts
   * partway down it) / the last page is shared with the encounter after. */
  sharedStart?: boolean;
  sharedEnd?: boolean;
};

/** One row per document (continuity stage), in page order. Its type and DOS are the
 * document's Final values. Its encounter type is the staged encounter's
 * (continuity.json → encounters) when the chart has them, else the first one its
 * pages carry. */
function documentRows(pages: ImagingPageResult[], encounters: StagedEncounter[] = []): DocumentRow[] {
  const staged = new Map<number, StagedEncounter>();
  for (const encounter of encounters) {
    if (encounter.document != null && !staged.has(encounter.document)) staged.set(encounter.document, encounter);
  }
  const byDocument = new Map<number, ImagingPageResult[]>();
  for (const page of pages) {
    if (page.documentSeq == null) continue;
    const members = byDocument.get(page.documentSeq) ?? [];
    members.push(page);
    byDocument.set(page.documentSeq, members);
  }
  const rows: DocumentRow[] = [];
  for (const [seq, members] of byDocument) {
    members.sort((a, b) => a.pageNumber - b.pageNumber);
    const first = members[0];
    const text = (value: string | null | undefined) => (value ?? "").trim() || null;
    rows.push({
      seq,
      startPage: first.pageNumber,
      endPage: members[members.length - 1].pageNumber,
      // The main type only, no "(Subtype)" (2026-10-27, user).
      pageType: text(splitPageType(text(first.finalPageType) ?? text(first.pageType)).family),
      // 2026-12-21 (user: "encounter not changing"): the Final (LLM) encounter type when Final (LLM) gave one (a
      // page it re-typed to a non-visit page has none), else continuity's label.
      encounterType:
        first.finalLlm?.encounterType !== undefined
          ? text(first.encounterType)
          : text(staged.get(seq)?.encounter_label)
            ?? members.map((page) => text(page.encounterType)).find(Boolean)
            ?? null,
      dosFrom: text(first.finalDosFrom),
      dosTo: text(first.finalDosTo),
      junk: members.every((page) => lastBlankOrJunk(page).trim().toLowerCase().startsWith("yes (junk)")),
      sharedStart: first.sharedStart === true,
    });
  }
  rows.sort((a, b) => a.startPage - b.startPage);
  // 2026-12-09 (user: "1-2, 2-3"): a shared page also ends the encounter before it.
  for (let i = 1; i < rows.length; i += 1) {
    const before = rows[i - 1];
    if (rows[i].sharedStart && !before.junk && before.endPage < rows[i].startPage) {
      before.endPage = rows[i].startPage;
      before.sharedEnd = true;
    }
  }
  return rows;
}

/** An encounter's DOS From / DOS To: a one-day visit has To = From. */
function fmtDocumentDos(from: string | null, to: string | null, side: "from" | "to"): string {
  const value = side === "from" ? from ?? to : to ?? from;
  return value ? displayIsoDates(value) : NOT_FOUND;
}

function DocumentsTable({
  pages,
  sections,
  encounters,
}: {
  pages: ImagingPageResult[];
  sections: ImagingSectionsProcessed;
  encounters: StagedEncounter[];
}) {
  const rows = useMemo(() => documentRows(pages, encounters), [pages, encounters]);
  if (rows.length === 0) {
    return (
      <div className="ocr-empty">
        {pages.some((page) => page.documentPosition != null)
          ? "No encounters in this chart: every page is blank, junk or a duplicate."
          : "Encounters appear once the continuity stage has run on this chart."}
      </div>
    );
  }
  const typeKnown = Boolean(sections.junk || sections.codeable);
  const encounterKnown = Boolean(sections.encounter) || rows.some((row) => row.encounterType);
  return (
    <table className="imaging-summary-table imaging-documents-table">
      <thead>
        <tr>
          <th scope="col">Encounter #</th>
          <th scope="col">Start Page</th>
          <th scope="col">End Page</th>
          <th scope="col">Page Type</th>
          <th scope="col">Encounter Type</th>
          <th scope="col">DOS From</th>
          <th scope="col">DOS To</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.seq}>
            <td>{row.junk ? `Junk ${row.seq}` : row.seq}</td>
            <td title={row.sharedStart ? "Shared: the previous note ends on this page" : undefined}>
              {row.startPage}{row.sharedStart ? " (shared)" : ""}
            </td>
            <td title={row.sharedEnd ? "Shared: the next note starts on this page" : undefined}>
              {row.endPage}{row.sharedEnd ? " (shared)" : ""}
            </td>
            <td>{row.junk ? "Junk" : fmtPageType(row.pageType, typeKnown)}</td>
            {/* A junk group is no visit: no encounter type and no DOS to find. */}
            <td>{row.junk ? SKIPPED : fmt(row.encounterType, encounterKnown)}</td>
            {(["from", "to"] as const).map((side) => (
              <td key={side}>
                {row.junk ? SKIPPED : sections.dos ? fmtDocumentDos(row.dosFrom, row.dosTo, side) : YET_TO_PROCESS}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Encounter tab: the Algorithm encounters and the ground truth, one subtab each. The ground
 * truth stays mounted while hidden so an unsaved edit survives a switch. */
function EncounterIdentification({
  folderId,
  pages,
  sections,
  encounters,
}: {
  folderId: string;
  pages: ImagingPageResult[];
  sections: ImagingSectionsProcessed;
  encounters: StagedEncounter[];
}) {
  const [view, setView] = useState<"algo" | "truth">("algo");
  const seed = useMemo(() => encounterSeed(pages, encounters), [pages, encounters]);
  const pageCount = Math.max(0, ...pages.map((page) => page.pageNumber));
  return (
    <div className="section-coords-panel">
      <div className="section-coords-title">Encounter Identification</div>
      <div className="output-tabs imaging-doc-tabs" role="tablist" aria-label="Encounter view">
        <button
          type="button"
          role="tab"
          aria-selected={view === "algo"}
          className={view === "algo" ? "active" : ""}
          onClick={() => setView("algo")}
        >
          Algorithm
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={view === "truth"}
          className={view === "truth" ? "active" : ""}
          onClick={() => setView("truth")}
        >
          Ground Truth
        </button>
      </div>
      <div hidden={view !== "algo"}>
        <DocumentsTable pages={pages} sections={sections} encounters={encounters} />
      </div>
      <div hidden={view !== "truth"}>
        <EncounterReviewEditor folderId={folderId} seed={seed} pageCount={pageCount} />
      </div>
    </div>
  );
}

/** The pipeline's encounters as the reviewer's starting rows. */
function encounterSeed(pages: ImagingPageResult[], encounters: StagedEncounter[]): EncounterSeed[] {
  return documentRows(pages, encounters).map((row) => ({
    startPage: row.startPage,
    endPage: row.endPage,
    pageType: row.junk ? "Junk" : row.pageType,
    encounterType: row.junk ? null : row.encounterType,
    dosFrom: row.junk ? null : row.dosFrom,
    dosTo: row.junk ? null : (row.dosTo ?? row.dosFrom),
  }));
}

function DocSummary({
  pages,
  sections,
}: {
  pages: ImagingPageResult[];
  sections: ImagingSectionsProcessed;
}) {
  // Each page's own DOS, else the default 2222-02-02; never the previous page's.
  const rows = useMemo(() => withPageDos(pages, sections.dos), [pages, sections.dos]);

  return (
    <div className="imaging-doc-summary">
      {/* Member verification has its own tab (2026-10-27, user). */}
      <table className="imaging-summary-table imaging-doc-table">
        <thead>
          <tr>
            <th scope="col">Page #</th>
            <th scope="col">Page</th>
            <th scope="col">Extracted Name</th>
            <th scope="col">Extracted DOB</th>
            <th scope="col">Member ID</th>
            <th scope="col">Type (Printed/HW)</th>
            <th scope="col">Handwritten %</th>
            <th scope="col">Is Readable?</th>
            <th scope="col">Page Quality</th>
            <th scope="col" title="How far the text sits rotated counter-clockwise from upright, as scanned">Orient.</th>
            <th scope="col">Tilt</th>
            <th scope="col">Mirrored</th>
            <th scope="col">DOS From</th>
            <th scope="col">DOS To</th>
            <th scope="col">Is Blank or Junk?</th>
            <th scope="col">Duplicate</th>
            <th scope="col">Page Type</th>
            <th scope="col">Page Subtype</th>
            <th scope="col">Codable / Non-Codable</th>
            <th scope="col">Current Sequence</th>
            <th scope="col">Actual Sequence</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((p) => {
            const skip = isSkippedBlankPage(p) ? { skipped: true } : undefined;
            const mskip = memberSkip(p);
            const bits = pageBits(p, sections);
            const pageParts = splitPageType(p.pageType);
            const typeKnown = Boolean(sections.junk || sections.codeable);
            // 2026-11-29 (user): a duplicate shows its original's Page Type / Subtype.
            const typeOutShown = false;
            return (
            <tr key={`${p.pageNumber}-${p.fileName}`} id={pageRowId(p.fileName)}>
              <td>{p.pageNumber}</td>
              <td className="imaging-mono">{p.fileName}</td>
              <td>
                <GtCell text={fmt(p.memberName && memberDisplayName(p.memberName), sections.member, mskip)} bits={bits.memberName} />
                <ConfLine value={fmtConfidence(memberFieldConfidence(p, "member_name", p.memberName), sections.member, mskip)} />
              </td>
              <td>
                <GtCell text={displayIsoDates(fmt(p.memberDob, sections.member, mskip))} bits={bits.memberDob} />
              </td>
              <td>{fmt(p.memberId, sections.member, mskip)}</td>
              <td>{fmtHandwriting(pageTypeOf(p), sections.hw)}</td>
              <td>{fmtHandwrittenArea(p.handwrittenAreaPct, sections.hw)}</td>
              <td>{fmtReadability(p, sections.hw)}</td>
              <td>
                {fmtQualityTag(
                  p.pageQualityTag,
                  sections.quality ?? sections.hw,
                )}
                <ConfLine value={fmtMeasurement(p.pageQualityConfidence, sections.hw || sections.rotation)} label="Score" />
              </td>
              <td>
                <GtCell
                  text={fmtDegrees(p.orientationAngle, sections.rotation)}
                  bits={bits.rotation}
                />
              </td>
              <td>{fmtDegrees(p.tiltAngle, sections.rotation)}</td>
              <td>{fmt(p.mirrored, sections.rotation)}</td>
              <td>
                <GtCell text={displayIsoDates(fmt(p.dosFrom, sections.dos, skip))} bits={bits.dosFrom} />
                <ConfLine value={fmtConfidence(p.dosConfidence, sections.dos, skip)} />
              </td>
              <td>
                <GtCell text={displayIsoDates(fmt(p.dosTo, sections.dos, skip))} bits={bits.dosTo} />
              </td>
              <td>
                <GtCell
                  text={fmtBlankOrJunk(p.blankOrJunk, sections.junk, p)}
                  bits={bits.blankJunk}
                />
              </td>
              <td>
                <DuplicateLink
                  label={duplicateShown(fmtDuplicate(p.isDuplicate, p.pageTypeConfidence, sections.junk, p.duplicateOf, p.isPartialDuplicate, p.isDuplicateContent))}
                />
              </td>
              <td>
                <GtCell
                  text={typeOutShown ? NOT_FOUND : fmtPageType(shownParts(pageParts.family, pageParts.subtype, p.documentType).family, typeKnown)}
                  bits={bits.pageType}
                />
                <ConfLine
                  value={fmtConfidence(
                    p.isDuplicate
                      ? duplicateDisplayConfidence(p.isDuplicate, p.pageTypeConfidence, p.isPartialDuplicate, p.duplicateConfidence, p.isDuplicateContent)
                      : p.pageTypeConfidence,
                    sections.junk,
                  )}
                />
              </td>
              <td>
                <GtCell
                  text={typeOutShown ? NOT_FOUND : fmtPageType(shownParts(pageParts.family, pageParts.subtype, p.documentType).subtype, typeKnown)}
                  bits={bits.pageType}
                />
              </td>
              <td>
                <GtCell
                  text={fmtCodeable(
                    p.isCodeable,
                    p.pageType,
                    Boolean(sections.codeable) ||
                      (p.isCodeable != null && String(p.isCodeable).trim() !== ""),
                  )}
                  bits={bits.codeable}
                />
              </td>
              <td>{fmt(p.currentSequence ?? p.pageNumber, true)}</td>
              <td>
                <GtCell
                  text={fmt(p.actualSequence, Boolean(sections.sequencing), skip)}
                  bits={bits.pageSequence}
                />
              </td>
            </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Page Confidence (2026-11-19, user): the page's level from its fields' High / Medium / Low
 * (confidenceLevel.ts), at the top of Page Details. High pages can skip review. */
function PageConfidenceStrip({ page, inline = false }: { page: ImagingPageResult; inline?: boolean }) {
  // 2026-11-19 (user): a small strip like the member bar above it; no "check" hint.
  const finalOnly = useContext(ClientViewContext);
  const pc = pageConfidence(page);
  // 2026-11-29 (user): the page confidence strip is for admins only.
  if (!pc.level || !isScoringAdmin()) return null;
  // 2026-12-13 (user): each metric's score 1-5 from its confidence; the page's points over the most.
  const detail = pc.fields.map((f) => `${f.label}: ${Math.round(f.value * 100)}% -> ${f.score}/5 (${levelLabel(f.level)})`).join("\n");
  return (
    <div className={`confidence-strip level-${pc.level}${finalOnly ? " is-final-only" : ""}${inline ? " is-inline" : ""}`} title={detail}>
      <span>
        <strong>Page Confidence:</strong> {pageLevelLabel(pc)}
        {pc.value != null ? ` (${Math.round(pc.value * 100)}%${pc.points != null ? ` · ${pc.points}/${pc.maxPoints}` : ""})` : ""}
      </span>
      <span>
        <strong>Fields:</strong> High {pc.counts.high} · Medium {pc.counts.medium} · Low {pc.counts.low}
      </span>
      <span className="confidence-strip-scores">
        {pc.fields.map((f) => (
          <span key={f.key} className={`confidence-score level-${f.level}`} title={`${f.label}: ${Math.round(f.value * 100)}%`}>
            {f.label} {f.score}
          </span>
        ))}
      </span>
    </div>
  );
}

export default function ImagingPanel({
  tab,
  loading,
  error,
  document,
  shellManifest = null,
  currentPage,
  currentFileName,
  sectionHeadersSkipped = false,
  sectionHeadersLoading = false,
  extraction = null,
  headerHighlight = null,
  onHeaderHighlight,
  onGroundTruthSaved,
  groundTruthLeave,
  compact = false,
  extractedPages = null,
  fullView = false,
}: Props) {
  if (tab === "debug") {
    return (
      <div className="imaging-panel-stack">
        {isScoringAdmin() ? (
          <>
            {/* 2026-12-30 (user): three collapsible sections -- KV, Models (Blank / Junk, Continuity), LLM Calls. */}
            <details className="debug-section" open>
              <summary>Key / Value candidates</summary>
              <CandidateDebug extraction={extraction} loading={sectionHeadersLoading} />
            </details>
            <details className="debug-section" open>
              <summary>Models (Blank / Junk, Page classification, Continuity)</summary>
              <BlankJunkDebug page={currentPage} />
              <PageTypeDebug page={currentPage} />
              <ContinuityDebug page={currentPage} />
            </details>
            <details className="debug-section" open>
              <summary>LLM Calls</summary>
              <LlmCallsDebug page={currentPage} />
            </details>
          </>
        ) : null}
      </div>
    );
  }
  if (tab === "additional") {
    return (
      <div className="imaging-panel-stack">
        <ExtractedList
          extraction={extraction}
          page={currentPage}
          pages={document?.pages ?? []}
          skipped={sectionHeadersSkipped}
          loading={sectionHeadersLoading}
          headerHighlight={headerHighlight}
          onHeaderHighlight={onHeaderHighlight}
        />
      </div>
    );
  }

  const emptyManifest: ImagingManifestDetails = {
    member: null,
    dob: null,
    memberId: null,
  };
  const shell = shellManifest ?? emptyManifest;

  if (loading) {
    return (
      <div className="imaging-panel-stack" aria-busy="true">
        <ManifestDetails manifest={shell} />
        <div className="ocr-loading imaging-loading">
          <span className="imaging-loading-spinner" aria-hidden="true" />
          Loading imaging results…
        </div>
        {tab === "page" ? (
          <div className="imaging-page-details imaging-page-details-skeleton" aria-hidden="true">
            {Array.from({ length: 6 }, (_, i) => (
              <div key={i} className="imaging-skeleton-row">
                <span className="imaging-skeleton-label" />
                <span className="imaging-skeleton-value" />
              </div>
            ))}
          </div>
        ) : null}
      </div>
    );
  }
  if (error) {
    return (
      <div className="imaging-panel-stack">
        <ManifestDetails manifest={shell} />
        <div className="ocr-empty">{error}</div>
      </div>
    );
  }
  if (!document || document.pages.length === 0) {
    return (
      <div className="imaging-panel-stack">
        <ManifestDetails manifest={shell} />
        <div className="ocr-empty">No imaging results for this chart.</div>
      </div>
    );
  }

  const manifest = document.manifest ?? shell;
  const sections = document.sectionsProcessed ?? DEFAULT_SECTIONS;
  const verifications =
    document.verifications && document.verifications.length > 0
      ? document.verifications
      : document.verification
        ? [document.verification]
        : [];

  if (tab === "sequencing") {
    const seqRows = [...document.pages].sort((a, b) => a.pageNumber - b.pageNumber);
    return (
      <div className="imaging-panel-stack">
        <GroundTruthBanner folderId={document.folder_id} tab="sequencing" />
        <ManifestDetails manifest={manifest} />
        <SequencingTable
          folderId={document.folder_id}
          pages={seqRows}
          sections={sections}
          chartSequence={document.chartSequence ?? null}
          onSaved={(page, groundTruth) =>
            onGroundTruthSaved?.(page.pageNumber, page.fileName, groundTruth)
          }
        />
      </div>
    );
  }

  if (tab === "encounter") {
    const encounterPages = document.pages.map((page) => (page.finalLlm ? finalLlmView(page) : page));
    // One row per encounter (continuity document); staged encounters first. The
    // reviewer's encounters below, starting from a copy of these.
    return (
      <div className="imaging-panel-stack">
        <GroundTruthBanner folderId={document.folder_id} tab="encounter" />
        <ManifestDetails manifest={manifest} />
        <EncounterIdentification
          key={document.folder_id}
          folderId={document.folder_id}
          // 2026-12-21 (user: "encounter not changing"): the encounters as Final (LLM) / Client shows the pages.
          pages={encounterPages}
          sections={sections}
          encounters={document.encounters ?? []}
        />
      </div>
    );
  }

  if (tab === "member") {
    return (
      <div className="imaging-panel-stack">
        <GroundTruthBanner folderId={document.folder_id} tab="member" />
        <ManifestDetails manifest={manifest} />
        <RejectionRules
          member={
            <>
              <MemberVerificationTable
                rows={verifications}
                pages={document.pages}
                manifest={manifest}
                verificationProcessed={sections.verification}
                folderId={document.folder_id}
              />
            </>
          }
          pages={document.pages}
          manifest={manifest}
          sections={sections}
        />
      </div>
    );
  }

  if (tab === "doc") {
    return (
      <div className="imaging-panel-stack">
        <ManifestDetails manifest={manifest} />
        <DocSummary pages={document.pages} sections={sections} />
      </div>
    );
  }

  if (!currentPage) {
    return (
      <div className="imaging-panel-stack">
        <GroundTruthBanner folderId={document.folder_id} tab="page" />
        <ManifestDetails manifest={manifest} />
        <div className="ocr-empty">
          {currentFileName
            ? `No imaging row for ${currentFileName}.`
            : "Select a page to view imaging details."}
        </div>
      </div>
    );
  }

  return (
    <div className="imaging-panel-stack">
      {/* 2026-11-16 (user): Last Updated above the manifest row; the full-screen Results
          drawer (compact) shows the manifest too. */}
      {/* 2026-12-15 (user: "remove top bar"): not in the full-screen drawer. */}
      {/* 2026-12-16 (user: "Too many bars"): the Page Confidence line sits inside the Last Updated box. */}
      {compact ? null : (
        <GroundTruthBanner folderId={document.folder_id} tab="page" update={pageUpdate(currentPage.groundTruth)}>
          <PageConfidenceStrip page={currentPage} inline />
        </GroundTruthBanner>
      )}
      <ManifestDetails manifest={manifest} />
      <PageDetails
        folderId={document.folder_id}
        page={currentPage}
        manifest={manifest}
        extraction={extraction}
        extractedPages={extractedPages}
        sections={sections}
        compact={compact}
        groundTruthLeave={groundTruthLeave}
        fullView={fullView}
        onSaved={(groundTruth) =>
          onGroundTruthSaved?.(currentPage.pageNumber, currentPage.fileName, groundTruth)
        }
      />
    </div>
  );
}

const SECTION_SKIP_MESSAGE = "Skipped for Junk/Blank";





function PageShare({ same, of }: { same: number; of: number }) {
  if (!of) return <span>—</span>;
  return (
    <span className={same === of ? "cmp-match" : "cmp-mismatch"}>
      {Math.round((100 * same) / of)}% ({same}/{of})
    </span>
  );
}

/** The chart's sequencing (chart_sequencing_results, 2026-12-19, user: "Chart level sequencing - add or averaged"):
 * v9's average and lowest page confidence, its out-of-order estimate and the pages it moved. */
function ChartSequenceLine({ summary }: { summary: ChartSequence | null }) {
  if (!summary?.method) return null;
  const pct = (v: number | null) => (v == null ? "—" : `${Math.round(v * 100)}%`);
  if (summary.method !== "v9") {
    return (
      <p className="chart-sequence-line" title="The v9 sequencing model did not run: the Main pages keep their scan order">
        Chart sequencing: <strong>scan order</strong> (no model)
      </p>
    );
  }
  return (
    <p
      className="chart-sequence-line"
      title="v9 page confidence: how well each Main page fits where it was placed (weaker of its links). A ranking, not calibrated."
    >
      Chart sequencing (v9): avg confidence <strong>{pct(summary.confidence)}</strong> · lowest{" "}
      <strong>{pct(summary.minConfidence)}</strong> · out-of-order chance <strong>{pct(summary.pOutOfOrder)}</strong> ·{" "}
      <strong>{summary.pagesMoved ?? 0}</strong>
      {summary.mainPages ? ` of ${summary.mainPages}` : ""} Main {summary.pagesMoved === 1 && !summary.mainPages ? "page" : "pages"} moved
      from scan order
    </p>
  );
}

/** The Algo. Sequence of every page, in page order: Main pages (partial duplicates
 * included) keep the sequencing stage's number; blank / junk pages and complete
 * duplicates are J1, J2 … in page order. */
function algoSequences(
  pages: ImagingPageResult[],
  processed: boolean,
): Map<number, string> {
  const out = new Map<number, string>();
  let junk = 0;
  for (const page of [...pages].sort((a, b) => a.pageNumber - b.pageNumber)) {
    if (isJunkSequencePage(page)) out.set(page.pageNumber, `J${(junk += 1)}`);
    else out.set(page.pageNumber, fmt(page.actualSequence, processed));
  }
  return out;
}

/** Original order as ground truth: Main pages renumbered 1, 2, 3 … and blank / junk
 * pages and complete duplicates J1, J2 … in page order. */
function originalSequences(pages: ImagingPageResult[]): Map<number, string> {
  const out = new Map<number, string>();
  let main = 0;
  let junk = 0;
  const ordered = [...pages].sort(
    (a, b) => (a.currentSequence ?? a.pageNumber) - (b.currentSequence ?? b.pageNumber),
  );
  for (const page of ordered) {
    if (isJunkSequencePage(page)) out.set(page.pageNumber, `J${(junk += 1)}`);
    else out.set(page.pageNumber, String((main += 1)));
  }
  return out;
}


/** The ground-truth sequences after one page's entry, renumbered (2026-10-26, user):
 * entering 2 puts the page 2nd in its series (Main 1, 2, 3 … or J1, J2 …) and the
 * pages from 2 on move down one; clearing a page closes the gap (the rest move up one);
 * moving a page between Main and J renumbers both. A value that is not a sequence
 * leaves every other page as it is. */
function reflowSequences(
  draft: Record<number, string>,
  pageNumber: number,
  entered: string,
): Record<number, string> {
  const value = normalizeSequence(entered);
  if (value !== "" && !SEQUENCE_VALUE.test(value)) return { ...draft, [pageNumber]: entered };
  const series: Record<"" | "J", [number, number][]> = { "": [], J: [] };
  for (const [key, raw] of Object.entries(draft)) {
    const page = Number(key);
    const current = normalizeSequence(raw);
    if (page === pageNumber || !SEQUENCE_VALUE.test(current)) continue;
    const prefix = current.startsWith("J") ? "J" : "";
    series[prefix].push([Number(current.slice(prefix.length)), page]);
  }
  const out: Record<number, string> = { ...draft, [pageNumber]: value };
  for (const prefix of ["", "J"] as const) {
    const ordered = series[prefix].sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(([, page]) => page);
    if (value && (value.startsWith("J") ? "J" : "") === prefix) {
      const at = Math.min(Number(value.slice(prefix.length)), ordered.length + 1) - 1;
      ordered.splice(at, 0, pageNumber);
    }
    ordered.forEach((page, i) => {
      out[page] = `${prefix}${i + 1}`;
    });
  }
  return out;
}

/** What is wrong with one series of sequences: each must run 1, 2, 3 … with no gap or
 * repeat. ``prefix`` is "" for Main pages, "J" for blank / junk. */
function seriesProblem(values: string[], prefix: "" | "J"): string | null {
  const numbers = values
    .filter((value) => (prefix ? value.startsWith("J") : /^\d/.test(value)))
    .map((value) => Number(value.slice(prefix.length)))
    .sort((a, b) => a - b);
  const repeated = numbers.find((n, i) => i > 0 && numbers[i - 1] === n);
  if (repeated != null) return `Sequence ${prefix}${repeated} is used more than once.`;
  const gap = numbers.findIndex((n, i) => n !== i + 1);
  if (gap >= 0) {
    return `The ${prefix ? "J" : "Main"} sequence must run ${prefix}1–${prefix}${numbers.length} with no gaps: ${prefix}${gap + 1} is missing.`;
  }
  return null;
}


/** Page sequencing with its ground truth (page_ground_truth.page_sequence, text: "3" for
 * a Main page, "J2" for a blank / junk one; see groundTruthSequences). Edit turns the
 * ground-truth column into inputs; Save writes every page whose stored value differs.
 * Outside editing, each ground truth is marked: a Main page by breaks against the Algo.
 * Sequence, a J page as correct when the Algo. also has it blank / junk. */
function SequencingTable({
  folderId,
  pages,
  sections,
  chartSequence,
  onSaved,
}: {
  folderId: string;
  pages: ImagingPageResult[];
  sections: ImagingSectionsProcessed;
  chartSequence: ChartSequence | null;
  onSaved: (page: ImagingPageResult, groundTruth: PageGroundTruth) => void;
}) {
  const sequencingProcessed = Boolean(sections.sequencing);
  const frozen = useChartFrozen();
  const stored = (p: ImagingPageResult) => normalizeSequence(p.groundTruth?.pageSequence);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Record<number, string>>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const algo = useMemo(() => algoSequences(pages, sequencingProcessed), [pages, sequencingProcessed]);
  const truth = useMemo(() => groundTruthSequences(pages), [pages]);
  const tally = useMemo(() => chartSequencing(pages), [pages]);
  const shown = (p: ImagingPageResult) => truth.get(p.pageNumber) ?? "";

  const startEdit = () => {
    setDraft(Object.fromEntries(pages.map((p) => [p.pageNumber, shown(p)])));
    setError(null);
    setEditing(true);
  };
  const drafted = (p: ImagingPageResult) => normalizeSequence(draft[p.pageNumber]);
  // 2026-12-22 (user): against what is shown as well as what is stored. A page that Page Details calls
  // Blank / Junk / Invoice / Duplicate shows as J whatever its stored number, so typing the stored number
  // back changed nothing against the store and Save stayed off.
  const changed = editing ? pages.filter((p) => drafted(p) !== stored(p) || drafted(p) !== shown(p)) : [];
  // A Main number typed for a page the ground truth keeps in the J series: Page Details has to change first.
  // Only while editing: the client's sheet numbers every page, junk included, so a stored number is normal.
  // A draft in J / Main form stands as typed (inJMainForm), so the note is only for a plain 1..N draft.
  const heldAsJunk = (editing && !inJMainForm(pages.map(drafted)) ? pages : [])
    .map((p) => {
      const value = drafted(p);
      const flag = gtJunkFlag(p);
      return flag && sequenceNumber(value) != null ? { page: p.pageNumber, value, flag } : null;
    })
    .filter((row): row is { page: number; value: string; flag: string } => row != null);
  const invalid = changed.find((p) => drafted(p) !== "" && !SEQUENCE_VALUE.test(drafted(p)));
  // A complete duplicate copies as blank; blank / junk pages as J1, J2 ….
  const fill = (from: "algo" | "original") => {
    const original = originalSequences(pages);
    setDraft(
      Object.fromEntries(
        pages.map((p) => {
          if (from === "original") return [p.pageNumber, original.get(p.pageNumber) ?? ""];
          const value = algo.get(p.pageNumber) ?? "";
          return [p.pageNumber, SEQUENCE_VALUE.test(value) ? value : (draft[p.pageNumber] ?? "")];
        }),
      ),
    );
  };
  // Main pages must run 1, 2, 3 … and blank / junk pages J1, J2, J3 …, no gap or repeat.
  const continuity = (() => {
    if (!editing) return null;
    const values = pages.map(drafted).filter(Boolean);
    return seriesProblem(values, "") ?? seriesProblem(values, "J");
  })();
  const { breaks, compared } = sequenceBreaks(pages, (p) => sequenceNumber(shown(p)));
  /** Exact match in order (2026-10-27, user): a Main page is a tick only when its Algo.
   * sequence is the ground truth's number, so once the two part, every page after is a
   * cross. A J page agrees when the Algo. also has it blank / junk. */
  const verdict = (p: ImagingPageResult): "match" | "break" | "mismatch" | null => {
    const value = shown(p);
    if (editing || !SEQUENCE_VALUE.test(value)) return null;
    const gtJunk = value.startsWith("J");
    if (gtJunk !== isJunkSequencePage(p)) return "mismatch";
    if (gtJunk) return "match";
    const own = sequenceNumber(p.actualSequence);
    if (own == null) return null;
    return own === sequenceNumber(value) ? "match" : "break";
  };
  const marks = editing ? [] : pages.map(verdict).filter((mark) => mark != null);
  // The chart (2026-10-27, user): in order only when every page matches; Break Rate =
  // breaks / (Main pages − 1), the joins the Algo. got wrong; Accuracy = 1 − Break Rate.
  const inOrder = marks.every((mark) => mark === "match");
  const breakRate = compared > 1 ? Math.min(1, breaks.size / (compared - 1)) : breaks.size ? 1 : 0;

  async function save() {
    // 2026-12-22 (user): Save is never off while editing. With nothing changed (Copy Algo. or Copy Original
    // giving the saved values back) every page is saved again: the sequence is confirmed and Last Updated By set.
    const toSave = changed.length ? changed : pages;
    setSaving(true);
    setError(null);
    try {
      const saved = await savePageSequences(
        folderId,
        toSave.map((p) => ({
          pageNumber: p.pageNumber,
          sourcePageId: p.fileName,
          pageSequence: drafted(p) || null,
        })),
      );
      const byNumber = new Map(saved.map((gt) => [gt.pageNumber, gt]));
      for (const page of toSave) {
        const gt = byNumber.get(page.pageNumber);
        if (gt) onSaved(page, gt);
      }
      setEditing(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the page sequence");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="section-coords-panel">
      <div className="encounter-review-head">
        <div className="section-coords-title">Page Sequencing</div>
        <span className="encounter-review-bar">
          {editing ? (
            <>
              <button type="button" className="imaging-gt-discard" onClick={() => fill("original")} disabled={saving}>
                Copy Original
              </button>
              <button type="button" className="imaging-gt-discard" onClick={() => fill("algo")} disabled={saving}>
                Copy Algo.
              </button>
              <button type="button" className="imaging-gt-discard" onClick={() => setEditing(false)} disabled={saving}>
                <CircleMinus size={15} aria-hidden="true" />
                Discard
              </button>
              <button
                type="button"
                className="imaging-gt-save"
                onClick={() => void save()}
                // 2026-12-18 (user: "no hard stopping user in any case"): a gap, repeat or odd value is a warning only;
                // 2026-12-22 (user): nothing changed is not a stop either.
                disabled={saving}
                title={changed.length ? undefined : "No change: saves the sequence as it is, to confirm it"}
              >
                <Save size={15} aria-hidden="true" />
                {saving ? "Saving…" : `Save${changed.length ? ` (${changed.length})` : ""}`}
              </button>
            </>
          ) : (
            <button
              type="button"
              className="imaging-gt-discard"
              onClick={startEdit}
              disabled={Boolean(frozen)}
              title={frozen ? frozenNote(frozen) : "Edit the ground truth"}
            >
              <Pencil size={14} aria-hidden="true" />
              Edit
            </button>
          )}
        </span>
      </div>
      <ChartSequenceLine summary={chartSequence} />
      {!sequencingProcessed ? (
        <p className="section-coords-empty">
          Sequencing has not run for this chart yet — Algo. Sequence stays Yet
          to Process until the page_sequencing stage writes results.
        </p>
      ) : null}
      {marks.length > 0 && isScoringAdmin() ? (
        <div className="sequence-break-summary">
          <p>
            Overall:{" "}
            {inOrder ? <span className="cmp-match">In order ✓</span> : <span className="cmp-mismatch">Not in order ✗</span>}
          </p>
          <p>
            Break Rate ={" "}
            <span className={breaks.size ? "cmp-mismatch" : "cmp-match"}>{(100 * breakRate).toFixed(1)}%</span>{" "}
            ({breaks.size} {breaks.size === 1 ? "break" : "breaks"} / {Math.max(compared - 1, 0)})
          </p>
          <p>
            Accuracy ={" "}
            <span className={breaks.size ? "cmp-mismatch" : "cmp-match"}>{(100 * (1 - breakRate)).toFixed(1)}%</span>
          </p>
          {/* 2026-12-19 (user): page accuracy -- the same sequence, J for J -- for every page, B/J and Main. */}
          <p>
            Page accuracy: Overall <PageShare same={tally.same} of={tally.pages} /> · B/J{" "}
            <PageShare same={tally.junkSame} of={tally.junk} /> · Main <PageShare same={tally.mainSame} of={tally.main} />
          </p>
        </div>
      ) : null}
      {invalid ? (
        <div className="encounter-review-problem">
          Page {invalid.pageNumber}: a sequence is a whole number from 1 (Main) or J1, J2 … (blank / junk).
        </div>
      ) : null}
      {continuity ? <div className="encounter-review-problem">{continuity}</div> : null}
      {heldAsJunk.length ? (
        <div className="encounter-review-problem">
          {heldAsJunk.map((row) => (
            <div key={row.page}>
              Page {row.page}: typed as Main ({row.value}), but its ground truth says{" "}
              {row.flag} (Page Details), so it stays in the J series. Set that to No in Page Details to make it Main.
            </div>
          ))}
        </div>
      ) : null}
      {error ? <div className="error-banner">{error}</div> : null}
      <table className="imaging-summary-table imaging-sequencing-table">
        <thead>
          <tr>
            <th scope="col">S.No</th>
            <th scope="col">Page</th>
            <th scope="col">Original Sequence</th>
            <th scope="col">Algo. Sequence</th>
            <th scope="col">Ground Truth</th>
          </tr>
        </thead>
        <tbody>
          {pages.map((p, index) => {
            const mark = verdict(p);
            return (
            <tr key={`seq-${p.pageNumber}-${p.fileName}`}>
              <td>{index + 1}</td>
              <td>{p.fileName}</td>
              <td>{fmt(p.currentSequence ?? p.pageNumber, true)}</td>
              <td>{algo.get(p.pageNumber)}</td>
              <td>
                {editing ? (
                  <input
                    className="encounter-review-input encounter-review-page"
                    type="text"
                    inputMode="text"
                    value={draft[p.pageNumber] ?? ""}
                    aria-label={`Ground-truth sequence of page ${p.pageNumber}`}
                    onChange={(e) =>
                      setDraft((values) => ({ ...values, [p.pageNumber]: e.target.value }))
                    }
                    // Enter renumbers the rest of the series around this entry.
                    onKeyDown={(e) => {
                      if (e.key !== "Enter") return;
                      e.preventDefault();
                      const entered = e.currentTarget.value;
                      setDraft((values) => reflowSequences(values, p.pageNumber, entered));
                    }}
                  />
                ) : (
                  <>
                    {shown(p)}
                    {mark === "match" && isScoringAdmin() ? <span className="cmp-match sequence-break-mark"> ✓</span> : null}
                    {mark === "break" && isScoringAdmin() ? <span className="cmp-mismatch sequence-break-mark"> ✗</span> : null}
                    {mark === "mismatch" && isScoringAdmin() ? (
                      <span
                        className="cmp-mismatch sequence-break-mark"
                        title={isJunkSequencePage(p) ? "Blank / junk in the Algo., Main in the ground truth" : "Main in the Algo., blank / junk in the ground truth"}
                      >
                        {" "}✗ {isJunkSequencePage(p) ? "Junk in Algo." : "Main in Algo."}
                      </span>
                    ) : null}
                  </>
                )}
              </td>
            </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Extra classes for a header chip or box: a heading has none; a rejected candidate is
 *  heading-like (a little lighter) or plain (lightest). */
export function headerTier(header: OcrSectionHeader | undefined): string {
  if (!header?.candidate) return "";
  return header.heading_like ? " is-candidate is-heading-like" : " is-candidate";
}

/** Section headers shown under Additional: every Heron candidate, the ones not accepted
 *  marked ``candidate`` (shown lighter). OCR "Show Headers" uses this list only. */
export function additionalSectionHeaders(
  extraction: ExtractionReviewResponse | null | undefined,
): { names: string[]; boxes: OcrSectionHeader[] } {
  const boxes = (extraction?.section_headers ?? []).filter(
    (header) => header.text.trim() && header.width > 0 && header.height > 0,
  );
  if (boxes.length > 0) {
    return { names: boxes.map((header) => header.text.trim()), boxes };
  }
  const names = (stagedField(extraction, "heading_heron")?.value ?? "")
    .split("|")
    .map((part) => part.trim())
    .filter(Boolean);
  return { names, boxes: [] };
}

function ExtractedList({
  extraction,
  page,
  pages,
  skipped,
  loading,
  headerHighlight,
  onHeaderHighlight,
}: {
  extraction: ExtractionReviewResponse | null | undefined;
  page: ImagingPageResult | null;
  /** Every page of the chart, to place the page in its encounter (Start / Continue / End). */
  pages: readonly ImagingPageResult[];
  skipped: boolean;
  loading: boolean;
  headerHighlight: "all" | number | null;
  onHeaderHighlight?: (next: "all" | number | null) => void;
}) {
  const pageNo = stagedField(extraction, "page_no");
  const { names, boxes } = additionalSectionHeaders(extraction);
  const canDraw = boxes.length > 0 && Boolean(onHeaderHighlight);

  return (
    <div className="section-coords-panel">
      <div className="section-coords-title">Extracted</div>
      {loading ? (
        <p className="section-coords-empty">Loading extracted fields…</p>
      ) : (
        <div className="section-coords-list">
          <div className="section-coords-row">
            <span className="section-coords-text">Page Numbers</span>
            <span>{pageNo?.value || "Not Found"}</span>
          </div>
          <div className="section-coords-row">
            <span className="section-coords-text">Continuation</span>
            <span>{page ? fmtContinuation(page, pages) : "—"}</span>
          </div>
          <div className="section-coords-row section-headers-row">
            <div className="section-headers-label">
              <span className="section-coords-text">Section Headers</span>
              {canDraw ? (
                <label className="header-highlight-all">
                  <input
                    type="checkbox"
                    checked={headerHighlight === "all"}
                    onChange={() =>
                      onHeaderHighlight?.(headerHighlight === "all" ? null : "all")
                    }
                  />
                  Highlight all
                </label>
              ) : null}
            </div>
            {skipped ? (
              <span>{SECTION_SKIP_MESSAGE}</span>
            ) : names.length === 0 ? (
              <span>Not Found</span>
            ) : (
              <span className="extracted-header-list">
                {names.map((text, index) =>
                  canDraw ? (
                    <button
                      key={`${text}-${index}`}
                      type="button"
                      className={`header-highlight-one${headerTier(boxes[index])}`}
                      title={boxes[index]?.candidate ? "Candidate: not accepted as a heading" : undefined}
                      aria-pressed={
                        headerHighlight === "all" || headerHighlight === index
                      }
                      onClick={() =>
                        onHeaderHighlight?.(headerHighlight === index ? null : index)
                      }
                    >
                      {text}
                    </button>
                  ) : (
                    <span key={`${text}-${index}`} className="header-highlight-one">
                      {text}
                    </span>
                  ),
                )}
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

/** The Debug tab's LLM calls (admins, 2026-12-29, user): for each metric the LLM was asked about on this page, why
 * it was asked, whether its answer was used, the answer, whether it agrees with Final, its confidence and reason. */
/** 2026-12-29 (user: "Debug Tab - Add blank Junk Reasoning too please! With model Details"): the rules' decision,
 * the check that decided and why, and the blank / junk model's keep / junk / blank chances (stored after " | model: "). */
function BlankJunkDebug({ page }: { page: ImagingPageResult | null }) {
  const stored = page?.blankJunkWhy ?? "";
  const [why, model] = stored.includes(" | model: ") ? stored.split(" | model: ", 2) : [stored, ""];
  // "G3: ...", "RB: ...", "short_page:S6: ..." -- the first rule ID, after an optional route prefix.
  const rule = /^\s*(?:[a-z_]+:)?([A-Z][A-Z0-9_]*\d*[a-z]?)\s*[:(]/.exec(why)?.[1] ?? "";
  // " | model: keep 85% / junk 12% / blank 2% (Others)" (blank_junk/stage.py reason_with_model): one column each.
  const chance = (name: string) => new RegExp(`${name}\\s+(\\d+%)`).exec(model)?.[1] ?? "—";
  const modelLabel = /\(([^)]+)\)\s*$/.exec(model)?.[1] ?? "—";
  return (
    <div className="section-coords-panel">
      <div className="section-coords-title">Blank / Junk (rules)</div>
      <div className="section-coords-list kv-debug">
        {!page || !stored ? (
          <p className="section-coords-empty">No blank / junk reason stored for this page</p>
        ) : (
          <div className="kv-debug-field">
            <table className="kv-debug-table">
              <colgroup>
                <col className="llm-col-metric" />
                <col className="llm-col-status" />
                <col className="llm-col-small" />
                <col className="llm-col-small" />
                <col className="llm-col-small" />
                <col className="llm-col-small" />
                <col className="llm-col-status" />
                <col className="bj-col-why" />
              </colgroup>
              <thead>
                <tr>
                  <th>Decision</th>
                  <th>Rule</th>
                  <th>Conf.</th>
                  <th>Model keep</th>
                  <th>Model junk</th>
                  <th>Model blank</th>
                  <th>Model label</th>
                  <th>Why</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>{page.blankOrJunk || "—"}</td>
                  <td>{rule || "—"}</td>
                  <td>{pct(page.blankJunkConfidence ?? null)}</td>
                  {model ? (
                    <>
                      <td>{chance("keep")}</td>
                      <td>{chance("junk")}</td>
                      <td>{chance("blank")}</td>
                      <td>{modelLabel}</td>
                    </>
                  ) : (
                    <td colSpan={4}>not stored (re-run blank_junk on the new code)</td>
                  )}
                  <td>{why.trim() || "—"}</td>
                </tr>
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

/** 2026-12-30 (user: "The debug can we have continuity rules also shown"): the page's Break Before -- joined to the
 * page before or a new document -- who decided it, its score and confidence, and the signals behind it. */
/** 2026-12-30 (user: "add Page classification model results to the debug"): how the page type was decided -- the
 * model's and the keywords' top 5 side by side, the rule that re-placed it, the title and the winning keyword hits. */
function PageTypeDebug({ page }: { page: ImagingPageResult | null }) {
  const d = page?.pageTypeDebug;
  const model = d?.modelTop ?? [];
  const keyword = d?.keywordTop ?? [];
  const rows = Math.max(model.length, keyword.length);
  const score = (v: number | null | undefined, asPct: boolean) =>
    v == null ? "" : asPct ? ` (${Math.round(v * 100)}%)` : ` (${Math.round(v * 10) / 10})`;
  const hits = Object.entries(d?.hits ?? {}).map(([node, words]) => `${node}: ${words.join(", ")}`).join(" · ");
  const deciding = Array.isArray(d?.deciding) ? d?.deciding.join(", ") : d?.deciding;
  return (
    <div className="section-coords-panel">
      <div className="section-coords-title">Page classification</div>
      <div className="section-coords-list kv-debug">
        {!d ? (
          <p className="section-coords-empty">No page classification stored for this page</p>
        ) : (
          <div className="kv-debug-field">
            <table className="kv-debug-table">
              <tbody>
                <tr><th>Extracted</th><td colSpan={2}>{page?.pageType || "—"} · {pct(d.confidence ?? null)} · decided by {d.decidedBy || "—"}{d.how ? ` (${d.how})` : ""}{d.tier ? ` · agreement ${d.tier}` : ""}</td></tr>
                <tr><th>Rule / title</th><td colSpan={2}>{d.rule || "no priority rule"} · title: {d.titleL1 || "none"}{deciding ? ` · deciding: ${deciding}` : ""}</td></tr>
                <tr><th>#</th><th>Model top 5{d.modelSource ? ` (${d.modelSource})` : ""}</th><th>Keyword top 5</th></tr>
                {Array.from({ length: rows }, (_, i) => (
                  <tr key={i}>
                    <td>{i + 1}</td>
                    <td>{model[i] ? `${model[i].path}${score(model[i].score, true)}` : "—"}</td>
                    <td>{keyword[i] ? `${keyword[i].path}${score(keyword[i].score, false)}` : "—"}</td>
                  </tr>
                ))}
                <tr><th>Keyword hits</th><td colSpan={2}>{hits || "—"}</td></tr>
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

function ContinuityDebug({ page }: { page: ImagingPageResult | null }) {
  const relation = page?.continuityRelation;
  const decision = relation === "new_document" ? "New document" : relation === "continue" ? "Continues previous" : relation || "—";
  const score = page?.continuityScore;
  const note = page?.noteSection
    ? `${page.noteSection === "note" ? "Note" : "Additional"}${page.isNoteEnd ? " · note end" : ""}${page.noteEndReason ? ` (${page.noteEndReason})` : ""}`
    : "—";
  return (
    <div className="section-coords-panel">
      <div className="section-coords-title">Continuity (break before this page)</div>
      <div className="section-coords-list kv-debug">
        {!page || (!relation && !page.documentLabel) ? (
          <p className="section-coords-empty">No continuity row stored for this page</p>
        ) : (
          <div className="kv-debug-field">
            <table className="kv-debug-table">
              <colgroup>
                <col className="llm-col-metric" />
                <col className="llm-col-status" />
                <col className="llm-col-small" />
                <col className="llm-col-small" />
                <col className="llm-col-answer" />
                <col className="bj-col-why" />
              </colgroup>
              <thead>
                <tr>
                  <th>Decision</th>
                  <th>Decided by</th>
                  <th>Score</th>
                  <th>Conf.</th>
                  <th>Document / note</th>
                  <th>Signals</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>{decision}{page.sharedStart ? " (new note mid-page)" : ""}</td>
                  <td>{page.continuityDecidedBy || "—"}</td>
                  <td>{score == null ? "—" : `${score > 0 ? "+" : ""}${score}`}</td>
                  <td>{pct(page.continuityConfidence ?? null)}</td>
                  <td>{page.documentLabel || "—"}{note !== "—" ? ` · ${note}` : ""}</td>
                  <td>{page.continuityEvidence || "not stored (apply schema/pending/2026-12-30_continuity_evidence.sql, re-run continuity)"}</td>
                </tr>
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

function LlmCallsDebug({ page }: { page: ImagingPageResult | null }) {
  const calls = page?.llmCalls ?? [];
  return (
    <div className="section-coords-panel">
      <div className="section-coords-title">LLM Calls</div>
      <div className="section-coords-list kv-debug">
        {calls.length === 0 ? (
          <p className="section-coords-empty">No LLM call on this page</p>
        ) : (
          <div className="kv-debug-field">
            <table className="kv-debug-table">
              <colgroup>
                <col className="llm-col-metric" />
                <col className="llm-col-why" />
                <col className="llm-col-status" />
                <col className="llm-col-answer" />
                <col className="llm-col-small" />
                <col className="llm-col-small" />
                <col className="llm-col-reason" />
              </colgroup>
              <thead>
                <tr>
                  <th>Metric</th>
                  <th>Why asked</th>
                  <th>Status</th>
                  <th>Answer</th>
                  <th>Agrees</th>
                  <th>Conf.</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                {calls.map((c, i) => (
                  <tr key={`${c.metric}-${i}`} className={c.status.startsWith("Used") ? "is-selected" : ""} title={c.model ? `model: ${c.model}` : undefined}>
                    <td>{c.metric}</td>
                    <td>{c.why || "—"}</td>
                    <td>{c.status || "—"}</td>
                    <td>{c.answer || "—"}</td>
                    <td>{c.agrees == null ? "—" : c.agrees ? "Yes" : "No"}</td>
                    <td>{pct(c.confidence)}</td>
                    <td>{c.reason || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

const pct = (value: number | null) => (value == null ? "—" : `${Math.round(value * 100)}%`);

/** The Debug tab, admins only (2026-12-29, user: its own tab next to Additional): every key/value
 * field's top 5 candidates with the rules' score and the model's, from the page's staged extraction. */
function CandidateDebug({
  extraction,
  loading,
}: {
  extraction: ExtractionReviewResponse | null | undefined;
  loading: boolean;
}) {
  // 2026-12-29 (user: "Dont show Provider Name and Credentials in the Debug. Signature alone is enough").
  const fields = (extraction?.candidates ?? []).filter((f) => !/provider[_ ]?(name|credential)/i.test(`${f.id} ${f.label}`));
  return (
    <div className="section-coords-panel">
      <div className="section-coords-title">Key/Value Candidates (top 5)</div>
      <div className="section-coords-list kv-debug">
      {loading ? (
        <p className="section-coords-empty">Loading extracted fields…</p>
      ) : fields.length === 0 ? (
        <p className="section-coords-empty">Not stored for this page (sign in again, else re-run kv_extract)</p>
      ) : (
        fields.map((field) => (
          <div key={field.id} className="kv-debug-field">
            <div className="kv-debug-label">
              {field.label}
              {field.total > field.candidates.length ? <span className="kv-debug-more"> · {field.total} found</span> : null}
            </div>
            {field.candidates.length === 0 ? (
              <div className="kv-debug-none">None</div>
            ) : (
              <table className="kv-debug-table">
                <colgroup>
                  <col className="kv-col-value" />
                  <col className="kv-col-key" />
                  <col className="kv-col-num" />
                  <col className="kv-col-num" />
                  <col className="kv-col-chosen" />
                </colgroup>
                <thead>
                  <tr>
                    <th>Value</th>
                    <th>Key</th>
                    <th>Score</th>
                    <th>Model</th>
                    <th>Chosen</th>
                  </tr>
                </thead>
                <tbody>
                  {field.candidates.map((c, i) => (
                    <tr key={`${field.id}-${i}`} className={c.selected ? "is-selected" : c.accepted ? "is-accepted" : ""}
                        title={[c.sentence, c.region && `region: ${c.region}`, c.source && `source: ${c.source}`].filter(Boolean).join("\n")}>
                      <td>{c.text}</td>
                      <td>{c.key || "—"}</td>
                      <td>{pct(c.score)}</td>
                      <td>{pct(c.model_score)}</td>
                      <td>{c.selected ? "Selected" : c.accepted ? "Accepted" : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        ))
      )}
      </div>
    </div>
  );
}

export type { ImagingTab };

/** The chart's QA ground truth by page number for the testing user, fetched once a minute per
 * chart, and a setter for one saved page; null for anyone else (no QA column), or while loading. */
const qaPagesCache = new Map<string, { at: number; request: Promise<Record<string, QaPage>> }>();
const QA_CACHE_MS = 60_000; // a QA file loaded in Manual Review shows within a minute
function useQaPages(folderId: string): [Record<string, QaPage> | null, (pageNumber: string, page: QaPage) => void] {
  const [pages, setPages] = useState<Record<string, QaPage> | null>(null);
  useEffect(() => {
    setPages(null);
    if (!isQaUser() || !folderId) return undefined;
    let live = true;
    const cached = qaPagesCache.get(folderId);
    let request = cached && Date.now() - cached.at < QA_CACHE_MS ? cached.request : undefined;
    if (!request) {
      request = getFolderQaGroundTruth(folderId).then((body) => body.pages ?? {});
      qaPagesCache.set(folderId, { at: Date.now(), request });
      request.catch(() => qaPagesCache.delete(folderId));
    }
    request
      .then((found) => live && setPages(found))
      .catch(() => live && setPages({}));
    return () => {
      live = false;
    };
  }, [folderId]);
  const keep = (pageNumber: string, page: QaPage) => {
    setPages((current) => {
      const next = { ...(current ?? {}), [pageNumber]: page };
      qaPagesCache.set(folderId, { at: Date.now(), request: Promise.resolve(next) });
      return next;
    });
  };
  return [pages, keep];
}
