/** Extracted: LLM or No LLM (2026-12-05, user). The pipeline keeps Extracted (raw), the LLM's
 * (llm_*) and one Final. The Accuracy page's No LLM / LLM / Final toggle chooses which Extracted
 * Member, DOS and Blank / Junk the scores use; it is sent on every API call as the X-Extracted header
 * (llm | raw). Held in memory only (2026-12-08): every page load starts on LLM, so a browser can no
 * longer stay on No LLM without a visible switch. */

export type ExtractedMode = "llm" | "raw";

const OLD_KEY = "review-ui.extracted-mode";
let current: ExtractedMode = "llm";

try {
  localStorage.removeItem(OLD_KEY); // the profile menu's stored choice (until 2026-12-08)
} catch {
  /* private window */
}

export function readExtractedMode(): ExtractedMode {
  return current;
}

export function writeExtractedMode(mode: ExtractedMode): void {
  current = mode === "raw" ? "raw" : "llm";
}

export function extractedModeHeader(): Record<string, string> {
  return { "X-Extracted": current };
}
