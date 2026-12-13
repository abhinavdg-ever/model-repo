/** Page and chart confidence levels (2026-11-19, user): High pages can skip review, Low pages
 * are looked at carefully.
 *
 * 2026-12-13 (user: "Averages doesn't work"): each of the seven metrics -- Member Verification, DOS,
 * Blank / Junk, Page Type, Codability, Provider Signature, Orientation -- is SCORED 1-5 from its own
 * confidence through its table in confidenceScores.json (its own five ranges, cut where its accuracy
 * drops on the Confidence Analysis of 2026-12-13).
 * A metric's level is its score's: High 5, Medium 4 / 3, Low 2 / 1. The page's score is the sum of its
 * metrics' scores, weighted (Page Type and Codability 0.5, the rest 1), over 5 x the weights (0-100%), its level by the page zones (confidenceScores.json page_zones: High 90%+, an average score
 * of 4.5+; Medium 50%+, 2.5+; else Low). A Blank / Junk or duplicate page counts only Blank / Junk and Codability. Very High: a
 * High page with every metric at 5, not a short page.
 *
 * Chart: the average of its pages' scores, a critical page (CRITICAL_PAGE_TYPES, its Final page type)
 * counting twice, banded by the same zones.
 * (Before 2026-12-13: the page was the plain average of the confidences less 5 points per field
 * under 75%.)
 */
import type { ImagingPageResult } from "./api";
import { finalView } from "./finalView";
import { scoreFinalOnly } from "./clientView";
import confidenceScores from "./confidenceScores.json";

export type Level = "high" | "medium" | "low";

/** The page (and chart) zones on the 0-1 score (confidenceScores.json page_zones). */
export const HIGH_AT = confidenceScores.page_zones.high_at;
export const LOW_BELOW = confidenceScores.page_zones.medium_at;
/** 2026-12-13 (user): Very High 27+ / 30 with every metric 4+; High 24+ (capped 89%); Medium 18+ with no
 * metric at 1 (capped 79%); Low the rest (capped 59%). confidenceScores.json page_zones. */
const ZONES = confidenceScores.page_zones;
export function pageBucket(value: number, lowestScore: number): { level: Level; veryHigh: boolean; value: number } {
  const cap = (v: number, c: number) => Math.min(v, c);
  if (value >= ZONES.very_high_at && lowestScore >= ZONES.very_high_min_score) return { level: "high", veryHigh: true, value };
  if (value >= HIGH_AT) return { level: "high", veryHigh: false, value: cap(value, ZONES.caps.high) };
  if (value >= LOW_BELOW && lowestScore >= ZONES.medium_min_score) return { level: "medium", veryHigh: false, value: cap(value, ZONES.caps.medium) };
  return { level: "low", veryHigh: false, value: cap(value, ZONES.caps.low) };
}

/** Each metric's [lowest confidence %, score] rows, top first (confidenceScores.json). */
export const METRIC_SCORES: Record<string, number[][]> = confidenceScores.metrics;
/** Each metric's weight in the page score (confidenceScores.json weights; 2026-12-13, user: Page Type
 * and Codability 0.5 each); a metric not listed weighs 1. */
export function metricWeight(key: string): number {
  const found = (confidenceScores.weights as Record<string, unknown>)[key];
  return typeof found === "number" ? found : 1;
}
/** A metric score's level: High 5, Medium 4 / 3, Low 2 / 1. */
export function scoreLevel(score: number): Level {
  return score >= 5 ? "high" : score >= 3 ? "medium" : "low";
}
/** A metric's score 1-5 from its confidence (0-1) through its table; 1 under every row. */
export function metricScore(key: string, value: number): number {
  const pct = Math.round(value * 10000) / 100;
  for (const [lowest, score] of METRIC_SCORES[key] ?? []) if (pct >= lowest) return score;
  return 1;
}
/** The score a band of measured accuracy earns (score_from_accuracy): for the Confidence Analysis's
 * suggested scores. */
export function scoreForAccuracy(accuracy: number): number {
  for (const [lowest, score] of confidenceScores.score_from_accuracy) if (accuracy >= lowest) return score;
  return 1;
}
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
/** A short page (the pipeline's review field) is never Very High; its % is not capped (2026-12-09). */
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

/** A feature's level: its score's (2026-12-13, user; was its own cuts, FEATURE_CUTS). */
export function bandFor(key: string, value: number): Level {
  return scoreLevel(metricScore(key, value));
}

/** Very High (2026-12-04, user): a High page whose every counted field reaches its own minimum --
 * Member 90%+, DOS 95%+, Page Type and Codability 80%+, Provider Signature 99%+, Blank / Junk 95%+,
 * Orientation 75%+ (2026-12-04, user) -- and that is not a short page. Shown as its own bucket above High; the page's level (and every
 * High / Medium / Low count) stays High. */
export const VERY_HIGH_MIN: Record<string, number> = {
  member: 0.9, dos: 0.95, page_type: 0.8, codability: 0.8, provider: 0.99, orientation: 0.75, blank_junk: 0.95,
};

export type FieldConfidence = { key: string; label: string; value: number; level: Level; score: number };
export type PageConfidence = {
  level: Level | null;
  value: number | null;
  /** (High fields - Low fields) / fields, -1..+1 (2026-11-22). */
  nps?: number | null;
  /** Page Score: the fields' scores over 5 x fields, 0-1 (2026-12-13, user; the same as ``value``). */
  score: number | null;
  /** The fields' scores added up, and the most they could reach (5 x fields). */
  points?: number;
  maxPoints?: number;
  counts: Record<Level, number>;
  fields: FieldConfidence[];
  /** Every counted field scored 5, not a short page (a High page; 2026-12-13). */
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
  // Rows written before the Final confidences: the stage's own number.
  switch (key) {
    case "dos": return num(page.dosConfidence);
    case "page_type": return num(page.pageTypeConfidence);
    case "blank_junk": return num(page.blankJunkConfidence);
    case "orientation": return num(page.measuredConfidences?.orientation);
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
  // 2026-12-09 (user): a page is scored on its Final values (finalView: imaging_final's own).
  page = finalView(page);
  const only = isBlankJunkOrDuplicate(page) ? BLANK_JUNK_FIELDS : null;
  const fields: FieldConfidence[] = [];
  for (const [key, label] of CONFIDENCE_FIELDS) {
    if (only && !only.has(key)) continue;
    const value = fieldValue(page, key);
    if (value == null) continue;
    const score = metricScore(key, value);
    fields.push({ key, label, value, level: scoreLevel(score), score });
  }
  const counts: Record<Level, number> = { high: 0, medium: 0, low: 0 };
  for (const f of fields) counts[f.level] += 1;
  if (!fields.length) return { level: null, value: null, nps: null, score: null, counts, fields };
  const nps = npsScore(counts)!;
  // 2026-12-13 (user: "add the scores ... and then normalize to 100"): the fields' scores over 5 x fields.
  // 2026-12-13 (user): weighted -- Page Type and Codability count half (metricWeight).
  const points = Math.round(100 * fields.reduce((sum, f) => sum + metricWeight(f.key) * f.score, 0)) / 100;
  const maxPoints = 5 * fields.reduce((sum, f) => sum + metricWeight(f.key), 0);
  const score = round4(points / maxPoints);
  const bucket = pageBucket(score, Math.min(...fields.map((f) => f.score)));
  return { level: bucket.level, value: bucket.value, nps: nps.nps, score: bucket.value, points, maxPoints, counts, fields,
           veryHigh: bucket.veryHigh };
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
 * Scores, a critical page counting twice, banded by the page zones (High 90%+, Medium 50-90%, Low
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
