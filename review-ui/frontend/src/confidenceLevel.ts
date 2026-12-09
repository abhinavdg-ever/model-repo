/** Page and chart confidence levels (2026-11-19, user): High pages can skip review, Low pages
 * are looked at carefully.
 *
 * Only the features of the final accuracy list count (2026-11-19, user): Member Verification,
 * DOS, Blank / Junk, Page Type, Codability, Provider Signature, Orientation. Each has its Final
 * confidence (Member Verification: the average of Member Name and Member DOB), banded as
 * everywhere: High >= 0.80, Medium 0.50-0.80, Low < 0.50. A feature with no confidence
 * (nothing read, a default value) is not counted.
 *
 * Page (2026-11-30, user): the Page Score -- the plain average of the counted fields' confidences,
 * less 5 points for each field below 75% (Blank / Junk: below 95%; 2026-12-01 / 12-02, user), at
 * most Medium (79%) on a short page or with a DOS below 75% (2026-12-02, user) -- is the page's %, and its level is that score banded (High 80%+, Medium 50-80%, Low under 50%).
 * (2026-11-22 to 11-29 the level was NPS-like: (High fields - Low fields) / fields; still reported
 * as ``nps``.) A Blank / Junk or duplicate page counts only what matters for it: Blank / Junk and
 * Codability.
 *
 * Chart (2026-11-30, user): the average of its pages' scores, a critical page (CRITICAL_PAGE_TYPES,
 * its Final page type) counting twice, banded the same way. (2026-11-23 to 11-29: the pages' levels
 * weighted High 1.0, Medium 0.6, Low 0.)
 */
import type { ImagingPageResult } from "./api";
import { scoreFinalOnly } from "./clientView";

export type Level = "high" | "medium" | "low";

export const HIGH_AT = 0.8;
export const LOW_BELOW = 0.5;
/** No confidence is shown below this (2026-11-19, user). */
export const FLOOR = 0.2;

/** NPS-like score from High / Medium / Low counts: a page over its fields (2026-11-22, user). */
export function npsScore(counts: Record<Level, number>): { nps: number; value: number; level: Level } | null {
  const n = counts.high + counts.medium + counts.low;
  if (!n) return null;
  const nps = (counts.high - counts.low) / n;
  const value = round4(Math.max(FLOOR, (1 + nps) / 2));
  return { nps, value, level: band(value) };
}
/** The % never contradicts the level (2026-11-19, user): a Medium page / chart shows at most
 * 79%, a Low one at most 49%, whatever the plain average. */
export const LEVEL_CAP: Record<Level, number> = { high: 1, medium: 0.79, low: 0.49 };

export function capToLevel(level: Level, value: number): number {
  return Math.min(value, LEVEL_CAP[level]);
}

/** A value not found on the page -- DOS, encounter type, member fields (2026-12-01, user): 90%,
 * whatever an older run stored. Not the duplicate check nor the Provider Signature. */
export const NOT_FOUND_CONFIDENCE = 0.9;
/** A member Name / DOB / ID not found on the page (2026-11-23, user: 80%; 90% since 2026-12-01). */
export const MEMBER_NOT_FOUND = NOT_FOUND_CONFIDENCE;

/** Page confidence penalty (2026-12-01, user): 5 points off the average for each counted field
 * below 75%. */
export const PENALTY_BELOW = 0.75;
export const PENALTY_EACH = 0.05;
/** 2026-12-02 (user): Blank / Junk is penalised from below 95% (not 75%). */
export const PENALTY_BELOW_FEATURE: Record<string, number> = { blank_junk: 0.95 };
/** 2026-12-02 (user): never High -- a short page (the pipeline's review field "short_page"), or a
 * DOS below 75% -- the page reads at most Medium (79%). */
export const MEDIUM_CAP = 0.79;
export const DOS_CAP_BELOW = 0.75;
export const SHORT_PAGE = "short_page";

/** The features counted, in the accuracy list's order: [key, label]. */
export const CONFIDENCE_FIELDS: [string, string][] = [
  ["member", "Member Verification"],
  ["dos", "DOS"],
  ["blank_junk", "Blank / Junk"],
  ["page_type", "Page Type"],
  ["codability", "Codability"],
  ["provider", "Provider Signature"],
  ["orientation", "Orientation"],
];
const BLANK_JUNK_FIELDS = new Set(["blank_junk", "codability"]);

/** 2026-11-24 (user: the download's % must agree with the level): every confidence is rounded to
 * the database's 4 decimals before it is banded or shown, so a float average a hair under a cut
 * (0.79999...) is 80% and High, never "80.0%" and Medium. */
export function round4(value: number): number {
  return Math.round(value * 10000) / 10000;
}

export function band(value: number): Level {
  return value >= HIGH_AT ? "high" : value >= LOW_BELOW ? "medium" : "low";
}

/** Per-feature cuts [High at, Low below]: Orientation High from 90%, Low under 60% (2026-11-25,
 * user; was 95% / 75%); DOS High from 75%. Blank / Junk and Provider Signature High from 99% (2026-11-24, user; was
 * 95%), Low under 75%. Others: 80% / 50%. */
export const FEATURE_CUTS: Record<string, [number, number]> = {
  blank_junk: [0.99, 0.75], provider: [0.99, 0.75], orientation: [0.9, 0.6], dos: [0.75, 0.5],
};
/** The features with 1-point bands from 95% in the Confidence Analysis. */
export const STRICT_FEATURES = new Set(["blank_junk", "provider", "orientation"]);

/** A feature's level by its own cuts (FEATURE_CUTS), else the usual 80% / 50%. */
export function bandFor(key: string, value: number): Level {
  const [highAt, lowBelow] = FEATURE_CUTS[key] ?? [HIGH_AT, LOW_BELOW];
  return value >= highAt ? "high" : value >= lowBelow ? "medium" : "low";
}

/** Very High (2026-12-04, user): a High page whose every counted field reaches its own minimum --
 * Member 90%+, DOS 95%+, Page Type and Codability 80%+, Provider Signature 99%+, Blank / Junk 95%+,
 * Orientation 75%+ (2026-12-04, user) -- and that is not a short page. Shown as its own bucket above High; the page's level (and every
 * High / Medium / Low count) stays High. */
export const VERY_HIGH_MIN: Record<string, number> = {
  member: 0.9, dos: 0.95, page_type: 0.8, codability: 0.8, provider: 0.99, orientation: 0.75, blank_junk: 0.95,
};

export type FieldConfidence = { key: string; label: string; value: number; level: Level };
export type PageConfidence = {
  level: Level | null;
  value: number | null;
  /** (High fields - Low fields) / fields, -1..+1 (2026-11-22). */
  nps?: number | null;
  /** Page Score (2026-11-25, user): the plain average of the same fields' confidences. A number
   * beside the level only: colours and levels stay the level's. */
  score: number | null;
  counts: Record<Level, number>;
  fields: FieldConfidence[];
  /** Every counted field at its VERY_HIGH_MIN, not a short page (a High page). */
  veryHigh?: boolean;
};

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** Page Type / Codability confidence curves (2026-11-24, user: a higher band must be more accurate;
 * fewer pages High is fine, High must be right). feature -> knots [[raw, measured accuracy], ...],
 * fitted on the ground truth by the Confidence Analysis and stored by the backend
 * (confidence_calibration); a raw confidence is read through its curve. None: the raw value. */
export const CALIBRATED_FEATURES = ["page_type", "codability"] as const;
export type Calibration = Record<string, number[][]>;
let calibration: Calibration = {};

export function setCalibration(table: Calibration | null | undefined): void {
  calibration = table ?? {};
}

export function currentCalibration(): Calibration {
  return calibration;
}

/** ``value`` through ``knots`` (linear between them, flat beyond the ends), 4 decimals. */
export function applyKnots(knots: number[][] | undefined, value: number): number {
  if (!knots || knots.length < 2) return value;
  const pts = [...knots].sort((a, b) => a[0] - b[0]);
  if (value <= pts[0][0]) return round4(pts[0][1]);
  if (value >= pts[pts.length - 1][0]) return round4(pts[pts.length - 1][1]);
  for (let i = 1; i < pts.length; i += 1) {
    const [x0, y0] = pts[i - 1];
    const [x1, y1] = pts[i];
    if (value <= x1) return round4(x1 <= x0 ? y0 : y0 + ((y1 - y0) * (value - x0)) / (x1 - x0));
  }
  return value;
}

/** One curve from (raw confidence, right 0 / 0.5 / 1) points: bins of about 25 pages by raw value,
 * pooled until accuracy never falls as the raw value rises (pool adjacent violators); one knot
 * per pool, (mean raw, smoothed accuracy). Fewer than 30 points: null. */
export function fitKnots(points: [number, number][], binPages = 25, minPages = 30): number[][] | null {
  if (points.length < minPages) return null;
  const sorted = [...points].sort((a, b) => a[0] - b[0]);
  const bins: [number, number, number][] = []; // [sum raw, pages, right]
  for (let start = 0; start < sorted.length; start += binPages) {
    const chunk = sorted.slice(start, start + binPages);
    const sumRaw = chunk.reduce((s, [r]) => s + r, 0);
    const right = chunk.reduce((s, [, ok]) => s + ok, 0);
    if (bins.length && chunk.length < Math.floor(binPages / 2)) {
      const last = bins[bins.length - 1];
      bins[bins.length - 1] = [last[0] + sumRaw, last[1] + chunk.length, last[2] + right];
    } else {
      bins.push([sumRaw, chunk.length, right]);
    }
  }
  const pools: [number, number, number][] = [];
  for (const b of bins) {
    pools.push([...b]);
    while (pools.length > 1) {
      const a = pools[pools.length - 2];
      const c = pools[pools.length - 1];
      if (a[2] / a[1] < c[2] / c[1]) break;
      pools.splice(pools.length - 2, 2, [a[0] + c[0], a[1] + c[1], a[2] + c[2]]);
    }
  }
  const knots = pools.map(([sumRaw, n, right]) => [round4(sumRaw / n), round4((right + 1) / (n + 2))]);
  // One pool: a flat line at the measured accuracy (two knots, so it is a curve).
  if (knots.length === 1) return [[0, knots[0][1]], [1, knots[0][1]]];
  return knots;
}

/** A Discharge Summary page. (Its Codability was capped at 49% from 2026-11-25; undone 2026-11-30,
 * user: a Discharge page is now scored on Codability -- Discharge vs a ground-truth Codable is a
 * Match -- so its own confidence stands.) */
export function isDischargeSummary(pageType: string | null | undefined): boolean {
  return (pageType ?? "").split(" (")[0].trim().toLowerCase() === "discharge summary";
}

function fieldValue(page: ImagingPageResult, key: string): number | null {
  const raw = rawFieldValue(page, key);
  return raw == null || !calibration[key] ? raw : applyKnots(calibration[key], raw);
}

/** A feature's confidence as the pipeline stored it (no calibration): what a refit measures. */
export function rawFieldValue(page: ImagingPageResult, key: string): number | null {
  if (key === "member") {
    // 2026-11-23 (user): the average of Member Name and Member DOB (was the lower of the two); a field
    // with no confidence (not found) reads MEMBER_NOT_FOUND (90% since 2026-12-01).
    // Only on a page the Final stage scored (any Final confidence).
    const scored = Object.values(page.finalConfidences ?? {}).some((v) => typeof v === "number");
    const raw = [rawValue(page, "member_name"), rawValue(page, "member_dob")];
    if (!scored && raw.every((v) => v == null)) return null;
    // 2026-12-01 (user): a field not found reads 90% whatever an older run stored.
    const parts = [found(page.memberName) ? raw[0] : null, found(page.memberDob) ? raw[1] : null];
    return round4(parts.map((v) => v ?? MEMBER_NOT_FOUND).reduce((sum, v) => sum + v, 0) / parts.length);
  }
  if (key === "dos" && Object.keys(page.finalConfidences ?? {}).length && !dated(page)) {
    // 2026-12-01 (user): no DOS on the page (an older run's 2222 placeholder is none) -> 90%.
    return NOT_FOUND_CONFIDENCE;
  }
  const value = sideValue(page, key);
  if (value == null) return null;
  // 2026-12-03 (user): a Final value that differs from the Extracted one reads at most 90% -- not
  // on Final only (the client's copy): there the Final value's own confidence, as stored.
  return round4(!scoreFinalOnly() && finalDiffers(page, key) ? Math.min(value, FINAL_DIFFERS_CAP) : value);
}

/** 2026-12-03 (user): the most a metric reads when its Final value differs from the Extracted. */
export const FINAL_DIFFERS_CAP = 0.9;

/** Which metrics only the Extracted value matched (accuracy.ts registers it; none without
 * ground truth). */
let extractedMatches: ((page: ImagingPageResult) => ReadonlySet<string>) | null = null;
export function setExtractedMatches(fn: (page: ImagingPageResult) => ReadonlySet<string>): void {
  extractedMatches = fn;
}

/** The Extracted value's own confidence for a metric that has a Final and an Extracted value. */
function extractedConfidence(page: ImagingPageResult, key: string): number | null {
  switch (key) {
    case "page_type": return num(page.pageTypeConfidence);
    case "codability": return num(page.codabilityConfidence) ?? num(page.pageTypeConfidence);
    case "dos": return num(page.dosConfidence);
    default: return null;
  }
}

/** The metric's confidence: the Final value's; the Extracted value's where only it matched the
 * ground truth (2026-12-03, user). */
function sideValue(page: ImagingPageResult, key: string): number | null {
  if (extractedMatches?.(page).has(key)) {
    const own = extractedConfidence(page, key);
    if (own != null) return own;
  }
  return rawValue(page, key);
}

function plain(value: string | null | undefined): string {
  return (value ?? "").trim().toLowerCase().replace(/\s+/g, " ");
}

function codableSide(value: string | null | undefined): string {
  const t = plain(value);
  if (!t || t.includes("sure")) return "";
  if (t.includes("discharge")) return "discharge";
  return /non|not/.test(t) ? "non_codable" : /cod/.test(t) ? "codable" : t;
}

/** The page's Final value is there and differs from its Extracted value. */
export function finalDiffers(page: ImagingPageResult, key: string): boolean {
  switch (key) {
    case "page_type":
    {
      // A page with no Extracted type of its own (Not Available) has nothing to differ from.
      const own = plain(page.pageType);
      if (!own || own === "not available") return false;
      return Boolean(plain(page.finalPageType)) && plain(page.finalPageType) !== own;
    }
    case "codability": {
      const fin = codableSide(page.finalCodeable);
      const own = codableSide(page.isCodeable);
      return Boolean(fin && own) && fin !== own;
    }
    case "dos": {
      const real = (v: string | null | undefined) => (found(v) && !plain(v).startsWith("2222") ? plain(v) : "");
      const finFrom = real(page.finalDosFrom);
      if (!finFrom) return false;
      const finTo = real(page.finalDosTo) || finFrom;
      const ownFrom = real(page.dosFrom);
      const ownTo = real(page.dosTo) || ownFrom;
      return finFrom !== ownFrom || finTo !== ownTo;
    }
    default:
      return false;
  }
}

function found(value: string | null | undefined): boolean {
  const text = (value ?? "").trim().toLowerCase();
  return text !== "" && text !== "not found";
}

/** The page has a DOS: its Final one (not a 2222 placeholder), else its own. */
function dated(page: ImagingPageResult): boolean {
  const real = (v: string | null | undefined) => found(v) && !(v ?? "").trim().startsWith("2222");
  return real(page.finalDosFrom) || real(page.dosFrom);
}

function rawValue(page: ImagingPageResult, key: string): number | null {
  const stored = num(page.finalConfidences?.[key]);
  if (stored != null) return stored;
  // No Final confidence (an older run, or Final not written): the last stage's own number --
  // Extracted (LLM) where the LLM answered, else Extracted (2026-12-09, user: "Confidence always
  // based on last man!"), so every metric counts, not only four.
  switch (key) {
    case "dos": return num(page.dosConfidence);
    case "page_type": return num(page.pageTypeConfidence);
    case "blank_junk": return num(page.blankJunkConfidence);
    case "orientation": return num(page.measuredConfidences?.orientation);
    case "codability": return num(page.codabilityConfidence);
    case "provider": return num(page.providerSignatureConfidence);
    case "member_name":
    case "member_dob": return num(page.memberConfidence);
    default: return null;
  }
}

/** Every feature's confidence on the page, Blank / Junk pages included (the Confidence Analysis
 * scores each metric on every page the accuracy scores it, 2026-11-19, user). */
export function featureConfidences(page: ImagingPageResult): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [key] of CONFIDENCE_FIELDS) {
    const value = fieldValue(page, key);
    if (value != null) out[key] = value;
  }
  return out;
}

/** The calibrated features' raw confidences (before their curve), for a refit. */
export function rawFeatureConfidences(page: ImagingPageResult): Record<string, number> {
  const out: Record<string, number> = {};
  for (const key of CALIBRATED_FEATURES) {
    const value = rawFieldValue(page, key);
    if (value != null) out[key] = value;
  }
  return out;
}

export function isBlankJunkOrDuplicate(page: ImagingPageResult): boolean {
  // 2026-12-02 (user): a Junk / Invoice page counts every feature, as any other page.
  if (/^\s*invoice\b/i.test(page.finalPageType || page.pageType || "")) return page.isDuplicate === true;
  return page.isDuplicate === true || (page.blankOrJunk ?? "").trim().toLowerCase().startsWith("yes");
}

export function pageConfidence(page: ImagingPageResult): PageConfidence {
  const only = isBlankJunkOrDuplicate(page) ? BLANK_JUNK_FIELDS : null;
  const fields: FieldConfidence[] = [];
  for (const [key, label] of CONFIDENCE_FIELDS) {
    if (only && !only.has(key)) continue;
    const value = fieldValue(page, key);
    if (value == null) continue;
    fields.push({ key, label, value, level: bandFor(key, value) });
  }
  const counts: Record<Level, number> = { high: 0, medium: 0, low: 0 };
  for (const f of fields) counts[f.level] += 1;
  if (!fields.length) return { level: null, value: null, nps: null, score: null, counts, fields };
  // 2026-11-30 (user): the level and % are the Page Score's (the average of the fields); the NPS-like
  // count stays as ``nps`` for reference.
  const nps = npsScore(counts)!;
  // 2026-12-01 (user): 5 points off for each field below 75%.
  const low = fields.filter((f) => f.value < (PENALTY_BELOW_FEATURE[f.key] ?? PENALTY_BELOW)).length;
  const average = fields.reduce((sum, f) => sum + f.value, 0) / fields.length;
  let score = round4(Math.max(FLOOR, average - PENALTY_EACH * low));
  const dos = fields.find((f) => f.key === "dos");
  if ((page.reviewFields ?? []).includes(SHORT_PAGE) || (dos && dos.value < DOS_CAP_BELOW)) {
    score = Math.min(score, MEDIUM_CAP);
  }
  const veryHigh = band(score) === "high" && !(page.reviewFields ?? []).includes(SHORT_PAGE)
    && fields.every((f) => f.value >= (VERY_HIGH_MIN[f.key] ?? HIGH_AT));
  return { level: band(score), value: score, nps: nps.nps, score, counts, fields, veryHigh };
}

/** A page's bucket as shown: Very High, else its level. */
export function pageLevelLabel(pc: Pick<PageConfidence, "level" | "veryHigh"> | null | undefined): string {
  return pc?.veryHigh ? "Very High" : levelLabel(pc?.level ?? null);
}

/** Final page types (their family) whose Low page makes the whole chart Low and which count twice in
 * its score (2026-11-23, user: "any critical clinical page, e.g. Discharge Summary"). */
export const CRITICAL_PAGE_TYPES = ["Discharge Summary", "Operative Note", "Procedure Note"];
export const CHART_WEIGHTS: Record<Level, number> = { high: 1.0, medium: 0.6, low: 0 };
export const CRITICAL_WEIGHT = 2;
export function isCriticalPageType(pageType: string | null | undefined): boolean {
  const family = (pageType ?? "").split(" (")[0].trim().toLowerCase();
  return CRITICAL_PAGE_TYPES.some((t) => t.toLowerCase() === family);
}

/** A chart's (or any set of pages') confidence (2026-11-30, user): the average of its pages' Page
 * Scores, a critical page counting twice, banded like any confidence (High 80%+, Medium 50-80%, Low
 * under 50%). No guardrails. */
export function chartScore(pages: { level: Level; value: number; critical: boolean }[]):
    { value: number; level: Level; reason: string; criticalLow: number } | null {
  if (!pages.length) return null;
  let sum = 0, weight = 0, criticalLow = 0;
  for (const p of pages) {
    const w = p.critical ? CRITICAL_WEIGHT : 1;
    sum += p.value * w;
    weight += w;
    if (p.level === "low" && p.critical) criticalLow += 1;
  }
  // Rounded first, so a score of exactly 80% is High (not 79.99999...).
  const value = Math.round(Math.max(FLOOR, sum / weight) * 10000) / 10000;
  return { value, level: band(value), reason: "", criticalLow };
}

export type ChartConfidence = {
  level: Level | null;
  value: number | null;
  /** Kept for callers; empty since the level is the score's band (2026-11-23). */
  reason: string | null;
  /** Pages per level; pages with nothing to score are not counted. */
  counts: Record<Level, number>;
  /** Of the High pages, how many are Very High (2026-12-04, user). */
  veryHigh?: number;
  /** Page numbers per level, for "Low: 3, 8, 12". */
  pages: Record<Level, number[]>;
};

export function chartConfidence(pages: ImagingPageResult[]): ChartConfidence {
  const counts: Record<Level, number> = { high: 0, medium: 0, low: 0 };
  const byLevel: Record<Level, number[]> = { high: [], medium: [], low: [] };
  const scored: { level: Level; value: number; critical: boolean }[] = [];
  let veryHigh = 0;
  for (const page of pages) {
    const pc = pageConfidence(page);
    if (!pc.level || pc.value == null) continue;
    counts[pc.level] += 1;
    if (pc.veryHigh) veryHigh += 1;
    byLevel[pc.level].push(page.pageNumber);
    scored.push({ level: pc.level, value: pc.value, critical: isCriticalPageType(page.finalPageType) });
  }
  const score = chartScore(scored);
  if (!score) return { level: null, value: null, reason: null, counts, pages: byLevel, veryHigh };
  return { level: score.level, value: score.value, reason: score.reason, counts, pages: byLevel, veryHigh };
}

export function levelLabel(level: Level | null): string {
  return level ? level.charAt(0).toUpperCase() + level.slice(1) : "Not scored";
}
