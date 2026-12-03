/**
 * The Final DOS and its confidence, derived here from the page's values (2026-12-03, user).
 * The accuracy, the confidence and the page view all read the result, so every screen shows
 * the same Final DOS. The backend's Manual Review does not apply this rule yet.
 *
 * 1. Final = the page's Extracted DOS first. With no Extracted DOS, the pipeline's Final
 *    (the document's date) is kept.
 * 2. On a non-first page of a document (Continue / Last), when the Extracted DOS is Key/Value
 *    Extract's accepted + selected date and its rule score x model score is under 0.30, the
 *    Final DOS is Not Found, confidence 1 - (score x model score), at most 0.80.
 * 3. A Final DOS that is that accepted + selected date reads its model score.
 * 4. Where the pipeline's own Final (the older continuity rule: the document's date) differs
 *    from the Extracted DOS, the Extracted-based confidence (rule 3's model score, else the
 *    stage's own) reads 90% of itself, at most 0.90 (2026-12-04, user). Not on a Not Found
 *    (rule 2 has its own). With no Extracted DOS, the pipeline's Final keeps its own confidence.
 *
 * Temporary: when the backend applies this rule it sets ``finalDosDerived`` on the page, and this
 * step leaves such a page as sent. Once every page arrives derived, delete this file and its call
 * in api.ts (withDuplicateValues); nothing else depends on it.
 */
import type { ImagingPageResult } from "./api";
import { parseDate } from "./groundTruth";

export const WEAK_CONTINUATION_BELOW = 0.3;
export const WEAK_NOT_FOUND_CAP = 0.8;
export const FINAL_DIFFERS_FACTOR = 0.9;
export const FINAL_DIFFERS_MAX = 0.9;
const NOT_FOUND = "Not Found";

function realDate(value: string | null | undefined): boolean {
  const text = (value ?? "").trim();
  return text !== "" && text.toLowerCase() !== "not found" && !text.startsWith("2222") && parseDate(text) != null;
}

function sameDate(a: string | null | undefined, b: string | null | undefined): boolean {
  const x = parseDate(a);
  const y = parseDate(b);
  return x != null && y != null && x.join("-") === y.join("-");
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

const round4 = (value: number) => Math.round(value * 10000) / 10000;

/** A page of a document other than its first (Continue / Last). */
export function continuationPage(page: ImagingPageResult): boolean {
  const position = (page.documentPosition ?? "").trim().toLowerCase();
  return position === "continue" || position === "last";
}

/** The selected row's score x model score (one alone when the other is missing). */
function kvProduct(kv: NonNullable<ImagingPageResult["dosKvSelected"]>): number | null {
  const score = num(kv.score);
  const model = num(kv.modelScore);
  if (score != null && model != null) return score * model;
  return model ?? score;
}

/** The pipeline's Final DOS (the older continuity rule) is a date other than the Extracted one. */
function continuityDiffers(page: ImagingPageResult): boolean {
  if (!realDate(page.finalDosFrom)) return false;
  const ownTo = realDate(page.dosTo) ? page.dosTo : page.dosFrom;
  const finalTo = realDate(page.finalDosTo) ? page.finalDosTo : page.finalDosFrom;
  return !sameDate(page.finalDosFrom, page.dosFrom) || !sameDate(finalTo, ownTo);
}

export function withDerivedFinalDos(page: ImagingPageResult): ImagingPageResult {
  // The backend already applied the rule: its values stand.
  if (page.finalDosDerived) return page;
  const stored = num(page.finalConfidences?.dos);
  let from: string | null | undefined;
  let to: string | null | undefined;
  let confidence: number | null;
  if (realDate(page.dosFrom)) {
    from = page.dosFrom;
    to = realDate(page.dosTo) ? page.dosTo : page.dosFrom;
    confidence = num(page.dosConfidence) ?? stored;
    const kv = page.dosKvSelected;
    if (kv && sameDate(kv.date, page.dosFrom)) {
      const product = kvProduct(kv);
      if (continuationPage(page) && product != null && product < WEAK_CONTINUATION_BELOW) {
        from = NOT_FOUND;
        to = NOT_FOUND;
        confidence = Math.min(WEAK_NOT_FOUND_CAP, 1 - product);
      } else {
        confidence = num(kv.modelScore) ?? confidence;
      }
    }
    if (from !== NOT_FOUND && confidence != null && continuityDiffers(page)) {
      confidence = Math.min(FINAL_DIFFERS_MAX, confidence * FINAL_DIFFERS_FACTOR);
    }
  } else {
    if (!realDate(page.finalDosFrom)) return page;
    from = page.finalDosFrom;
    to = realDate(page.finalDosTo) ? page.finalDosTo : page.finalDosFrom;
    confidence = stored;
  }
  // A run from before the Final confidences keeps none (its pages read the stage's own number).
  let confidences = page.finalConfidences;
  if (confidences) {
    confidences = { ...confidences };
    if (confidence != null) confidences.dos = round4(confidence);
    else delete confidences.dos;
  }
  return { ...page, finalDosFrom: from ?? null, finalDosTo: to ?? null, finalConfidences: confidences };
}
