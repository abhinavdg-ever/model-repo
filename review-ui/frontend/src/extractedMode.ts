/** Extracted: LLM or No LLM (2026-12-05, user). The pipeline keeps Extracted (raw), the LLM's
 * (llm_*) and one Final. What "Extracted" shows (Member, DOS, Blank / Junk) is sent on every API call
 * as the X-Extracted header (llm | raw).
 *
 * 2026-12-08 (user): two places choose it.
 * - The profile menu's No LLM | LLM switch (admins; not the client's copy): this browser's choice,
 *   remembered, for the chart view.
 * - The Accuracy page's No LLM | LLM | Final toggle: an override while that page is open; leaving
 *   it hands back to the menu's choice. */

export type ExtractedMode = "llm" | "raw";

const KEY = "review-ui.extracted-mode";
let override: ExtractedMode | null = null;

/** The profile menu's choice (this browser). */
/** 2026-12-09 (user: "Please remove the switch.. show both"): the chart view always reads LLM;
 * an older "No LLM" choice left in this browser is dropped. Admins see both in Page Details. */
export function readExtractedMode(): ExtractedMode {
  try {
    localStorage.removeItem(KEY);
  } catch {
    /* storage blocked */
  }
  return "llm";
}

export function writeExtractedMode(mode: ExtractedMode): void {
  try {
    if (mode === "raw") localStorage.setItem(KEY, "raw");
    else localStorage.removeItem(KEY);
  } catch {
    /* private window: the default (LLM) */
  }
}

/** The Accuracy page's toggle; null hands back to the menu's choice. */
export function setExtractedOverride(mode: ExtractedMode | null): void {
  override = mode;
}

/** The mode this browser's requests carry now. */
export function currentExtractedMode(): ExtractedMode {
  return override ?? readExtractedMode();
}

export function extractedModeHeader(): Record<string, string> {
  return { "X-Extracted": currentExtractedMode() };
}
