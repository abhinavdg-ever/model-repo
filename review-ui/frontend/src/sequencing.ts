/** Page sequencing, shared by the chart's Page Sequencing table (ImagingPanel) and the Confidence Analysis'
 * Page Sequencing tab (2026-12-14, user): the two series (Main 1, 2, 3 …; blank / junk J1, J2 …), the
 * ground truth as compared, the breaks, and a chart's sequencing tally. */
import type { ImagingPageResult } from "./api";
import { isCompleteDuplicate } from "./duplicateLabel";

function yesNo(value: string | null | undefined): "yes" | "no" | null {
  const folded = (value ?? "").trim().toLowerCase();
  if (folded === "yes" || folded === "y" || folded === "true") return "yes";
  if (folded === "no" || folded === "n" || folded === "false") return "no";
  return null;
}

/** Blank / junk — downstream member/DOS/encounter metrics were skipped. A duplicate is
 * not: it shows its original's values (withDuplicateValues, 2026-10-26, user). */
export function isBlankJunkPage(page: ImagingPageResult): boolean {
  if (page.isDuplicate === true) return false;
  // 2026-12-02 (user): a Junk / Invoice page is read as any other page (member, DOS ...).
  if (/^\s*invoice\b/i.test(page.finalPageType || page.pageType || "")) return false;
  const bj = (page.blankOrJunk || "").trim().toLowerCase();
  if (bj.startsWith("yes")) return true;
  const pt = (page.pageType || "").trim().toLowerCase();
  return pt === "blank" || pt === "duplicate";
}

/** Whole-number sequence of a Main page, or null ("J3" and anything else: null). */
export function sequenceNumber(value: string | number | null | undefined): number | null {
  const text = normalizeSequence(value);
  return /^[1-9]\d*$/.test(text) ? Number(text) : null;
}

/** A sequence as it is compared and saved: "3", "3.0" and "03" are "3"; "j 2" is "J2".
 * Anything else is returned trimmed, so a bad value shows up. */
export function normalizeSequence(value: string | number | null | undefined): string {
  const text = String(value ?? "").trim();
  const junk = /^j\s*0*([1-9]\d*)$/i.exec(text);
  if (junk) return `J${junk[1]}`;
  if (/^\d+(\.0+)?$/.test(text) && Number(text) >= 1) return String(Math.trunc(Number(text)));
  return text;
}

/** The ground truth's Is Duplicate says Yes (1 / y / true / "Yes ..."); Partial is not a duplicate here. */
export function gtDuplicateYes(value: string | null | undefined): boolean {
  const folded = (value ?? "").trim().toLowerCase();
  return folded === "1" || folded === "y" || folded === "true" || folded.startsWith("yes");
}

/** A Blank page (not junk, not a duplicate): the only page the extraction stages skip (2026-12-19, user:
 * "Dont skip anything except for Blank"), so the only one shown Skipped. */
export function isSkippedBlankPage(page: ImagingPageResult): boolean {
  if (page.isDuplicate === true) return false;
  const bj = (page.blankOrJunk || "").trim().toLowerCase();
  if (bj.startsWith("yes")) return bj.includes("blank");
  return (page.pageType || "").trim().toLowerCase() === "blank";
}

/** Two series: Main pages 1, 2, 3 …; blank / junk pages J1, J2, J3 …. */
export const SEQUENCE_VALUE = /^J?[1-9]\d*$/;

/** A page in the J series: blank, junk, or a complete duplicate (≥ 98%; 2026-10-25,
 * user: duplicates are junk for sequencing too). */
export function isJunkSequencePage(page: ImagingPageResult): boolean {
  return isBlankJunkPage(page) || isCompleteDuplicate(page.isDuplicate, page.pageTypeConfidence);
}

/** Why the ground truth puts a page in the J series whatever number it carries: the Page Details
 * answer that says so ("Duplicate = Yes"), or null. 2026-12-22 (user): the Sequencing editor names it,
 * since a Main number typed for such a page still shows as J. */
export function gtJunkFlag(page: ImagingPageResult): string | null {
  const gt = page.groundTruth;
  if (yesNo(gt?.blankPage) === "yes") return "Blank = Yes";
  if (yesNo(gt?.junkPage) === "yes") return "Junk = Yes";
  if (yesNo(gt?.isInvoice) === "yes") return "Invoice = Yes";
  if (gtDuplicateYes(gt?.isDuplicate)) return "Duplicate = Yes";
  return null;
}

/** The chart's ground truth is already in J / Main form: some page carries a J value. A reviewer's
 * own sequence then stands as saved and the Page Details flags do not move pages into the J series;
 * only the client's plain 1..N sheet is read through the flags. 2026-12-22 (user: J1-J4, 1-4 typed on
 * a chart whose pages 5 and 6 say Duplicate = Yes would not stick). */
export function inJMainForm(values: (string | null | undefined)[]): boolean {
  return values.some((value) => /^J[1-9]\d*$/.test(normalizeSequence(value)));
}

/** The ground-truth sequence as shown, edited and compared. The client's sheet numbers
 * every page 1, 2, 3 …, junk included, so a page whose ground truth is blank, junk or an
 * invoice (blank_page / junk_page / is_invoice) becomes J1, J2 … and the Main pages are renumbered 1, 2, 3 …,
 * each in stored order. A chart already in that form comes back unchanged. */
export function groundTruthSequences(pages: ImagingPageResult[]): Map<number, string> {
  const out = new Map<number, string>();
  // [rank, number, page]: rank 0 for a page whose own value is its place in the series, 1 for a page a Page
  // Details flag holds in the J series though it carries a Main number. 2026-12-22 (user): the two numberings
  // never interleave -- "1" sorted beside "J1" scrambled the J series (J1, J2 … then the held pages, in order).
  const main: [number, number, number][] = [];
  const junk: [number, number, number][] = [];
  const explicit = inJMainForm(pages.map((page) => page.groundTruth?.pageSequence));
  for (const page of pages) {
    const value = normalizeSequence(page.groundTruth?.pageSequence);
    const j = /^J([1-9]\d*)$/.exec(value);
    const n = j ? Number(j[1]) : sequenceNumber(value);
    if (n == null) {
      out.set(page.pageNumber, value);
      continue;
    }
    // 2026-12-19 (user: "Duplicate Pages - Skipped out of Page Sequence - Do that in Ground Truth also"): a page the
    // ground truth calls a Duplicate (Yes, not Partial) is in the J series, as the Algo.'s duplicates are.
    const isJunk = Boolean(j) || (!explicit && gtJunkFlag(page) != null);
    if (isJunk) junk.push([j ? 0 : 1, n, page.pageNumber]);
    else main.push([0, n, page.pageNumber]);
  }
  for (const [list, prefix] of [[main, ""], [junk, "J"]] as const) {
    [...list]
      .sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2])
      .forEach(([, , pageNumber], i) => out.set(pageNumber, `${prefix}${i + 1}`));
  }
  return out;
}

/** Breaks in the Algo. Sequence against the ground truth, Main pages only. Pages with
 * both numbers are put in Algo. order; a page breaks when it is not the next page in
 * ground-truth order after the one before it (the first page: not the first in
 * ground-truth order). */
export function sequenceBreaks(
  pages: ImagingPageResult[],
  truth: (page: ImagingPageResult) => number | null,
): { breaks: Set<number>; compared: number } {
  const both = pages.filter(
    (p) => !isJunkSequencePage(p) && sequenceNumber(p.actualSequence) != null && truth(p) != null,
  );
  const rank = new Map(
    [...both]
      .sort((a, b) => truth(a)! - truth(b)! || a.pageNumber - b.pageNumber)
      .map((p, i) => [p.pageNumber, i]),
  );
  const algo = [...both].sort(
    (a, b) => sequenceNumber(a.actualSequence)! - sequenceNumber(b.actualSequence)! || a.pageNumber - b.pageNumber,
  );
  const breaks = new Set<number>();
  algo.forEach((p, i) => {
    const expected = i === 0 ? 0 : rank.get(algo[i - 1].pageNumber)! + 1;
    if (rank.get(p.pageNumber) !== expected) breaks.add(p.pageNumber);
  });
  return { breaks, compared: both.length };
}

/** One chart's sequencing against its ground truth (the chart table's rules): ``joins`` = Main pages
 * compared - 1, ``breaks`` among them; ``inOrder`` = every marked page matches (null: no ground truth);
 * pages = pages with a ground-truth sequence, ``same`` = the same sequence (a Main page its number, a J page
 * blank / junk in the Algo. too). */
export type SequencingTally = {
  joins: number; breaks: number; inOrder: boolean | null;
  pages: number; same: number; main: number; mainSame: number; junk: number; junkSame: number;
};

export function emptySequencing(): SequencingTally {
  return { joins: 0, breaks: 0, inOrder: null, pages: 0, same: 0, main: 0, mainSame: 0, junk: 0, junkSame: 0 };
}

/** Each page with a ground-truth sequence: is it J in the ground truth / the Algo., and does it match (a Main page:
 * the same number, null when the Algo. has none; a J page: J in the Algo. too). The chart table's rules
 * (chartSequencing), page by page, for the Confidence Analysis (2026-12-19, user: "sequencing accuracy by
 * confidence"). */
export function pageSequenceMarks(pages: ImagingPageResult[]): Map<number, { gtJunk: boolean; algoJunk: boolean; match: boolean | null }> {
  const out = new Map<number, { gtJunk: boolean; algoJunk: boolean; match: boolean | null }>();
  const truth = groundTruthSequences(pages);
  for (const page of pages) {
    const value = truth.get(page.pageNumber) ?? "";
    if (!SEQUENCE_VALUE.test(value)) continue;
    const gtJunk = value.startsWith("J");
    const algoJunk = isJunkSequencePage(page);
    const own = sequenceNumber(page.actualSequence);
    const match = gtJunk ? algoJunk : algoJunk ? false : own == null ? null : own === sequenceNumber(value);
    out.set(page.pageNumber, { gtJunk, algoJunk, match });
  }
  return out;
}

export function chartSequencing(pages: ImagingPageResult[]): SequencingTally {
  const out = emptySequencing();
  const truth = groundTruthSequences(pages);
  let marked = 0;
  let allMatch = true;
  for (const page of pages) {
    const value = truth.get(page.pageNumber) ?? "";
    if (!SEQUENCE_VALUE.test(value)) continue;
    out.pages += 1;
    const gtJunk = value.startsWith("J");
    const algoJunk = isJunkSequencePage(page);
    let mark: boolean | null;
    if (gtJunk) {
      out.junk += 1;
      mark = algoJunk;
      if (algoJunk) out.junkSame += 1;
    } else {
      out.main += 1;
      const own = sequenceNumber(page.actualSequence);
      mark = algoJunk ? false : own == null ? null : own === sequenceNumber(value);
      if (mark) out.mainSame += 1;
    }
    if (mark) out.same += 1;
    if (mark != null) {
      marked += 1;
      if (!mark) allMatch = false;
    }
  }
  const { breaks, compared } = sequenceBreaks(pages, (p) => sequenceNumber(truth.get(p.pageNumber)));
  out.joins = Math.max(0, compared - 1);
  out.breaks = Math.min(breaks.size, out.joins);
  out.inOrder = marked ? allMatch : null;
  return out;
}

export function addSequencing(into: SequencingTally, add: SequencingTally): void {
  into.joins += add.joins; into.breaks += add.breaks;
  into.pages += add.pages; into.same += add.same;
  into.main += add.main; into.mainSame += add.mainSame;
  into.junk += add.junk; into.junkSame += add.junkSame;
}
