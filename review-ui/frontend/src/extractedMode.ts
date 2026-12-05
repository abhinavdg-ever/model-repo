/** Extracted: LLM or No LLM (2026-12-05, user). The pipeline keeps Extracted, Extracted (LLM assist)
 * and Final; review-ui shows Extracted (LLM assist) as "Extracted" by default. "No LLM" shows the
 * raw Extracted value instead (DOS, member name and DOB). The choice is this browser's, sent on every
 * API call as the X-Extracted header (llm | raw); the backend picks the columns per request. */

export type ExtractedMode = "llm" | "raw";

const KEY = "review-ui.extracted-mode";

export function readExtractedMode(): ExtractedMode {
  try {
    return localStorage.getItem(KEY) === "raw" ? "raw" : "llm";
  } catch {
    return "llm";
  }
}

export function writeExtractedMode(mode: ExtractedMode): void {
  try {
    if (mode === "raw") localStorage.setItem(KEY, "raw");
    else localStorage.removeItem(KEY);
  } catch {
    /* private window: the default (LLM) */
  }
}

export function extractedModeHeader(): Record<string, string> {
  return { "X-Extracted": readExtractedMode() };
}
