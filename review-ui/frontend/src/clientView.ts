import { createContext } from "react";

/** The client's copy of the UI (CLIENT_VIEW=true in /api/config): Page Details shows only
 * the Final values, headed Algorithm (2026-10-27, user). */
export const ClientViewContext = createContext(false);

const CHOICE_KEY = "advantmed_accuracy_final_only";
let admin = false;

/** The client's copy scores and shows Final only (2026-10-27). Set from /api/config. */
export function setScoreFinalOnly(on: boolean): void {
  clientCopy = on;
}

// The client's copy: Include Extracted is always No there, whatever an admin picked
// (2026-11-05, user).
let clientCopy = false;

export function isClientCopy(): boolean {
  return clientCopy;
}

export function setScoringAdmin(isAdmin: boolean): void {
  admin = isAdmin;
}

export function isScoringAdmin(): boolean {
  return admin;
}

/** What a score uses. The Accuracy page chooses Extracted, Final or Final (LLM) and starts on Final
 * (2026-12-12, user: Extracted = the stage tables, Final = imaging_final, Final (LLM) =
 * imaging_final_llm). Everywhere else stays on Final: there is no Extracted / Final / Both switch. */
export type ScoringMode = "extracted" | "final" | "both";
export type AccuracyBasis = "raw" | "final" | "final_llm" | "client";

let accuracyBasis: AccuracyBasis = "final";
/** The Accuracy page's choice of Final table while it is open; null elsewhere (the backend's default:
 * Final (LLM) on the client's copy, else Final). */
let finalOverride: "final" | "final_llm" | "client" | null = null;

export function setAccuracyBasis(next: AccuracyBasis): void {
  accuracyBasis = next;
}

export function setFinalOverride(next: "final" | "final_llm" | "client" | null): void {
  finalOverride = next;
}

/** The X-Final header (services/final_source.py): which table Final reads for this request. The
 * client's copy sends none (always Final (LLM)). */
export function finalSourceHeader(): Record<string, string> {
  return !clientCopy && finalOverride ? { "X-Final": finalOverride } : {};
}

/** 2026-12-16 (user): a chart opened from the Accuracy page's Client view (?view=client): its Page Details show
 * Client -- Final with the LLM's DOS, Blank / Junk, page type and codability -- in place of Final (LLM). */
export function chartViewIsClient(): boolean {
  if (clientCopy) return true; // 2026-12-22 (user: "make it show view=client"): the client's copy always shows Client
  try {
    return new URLSearchParams(window.location.search).get("view") === "client";
  } catch {
    return false;
  }
}

export function currentAccuracyBasis(): AccuracyBasis {
  return accuracyBasis;
}

export function setScoringModeChoice(mode: ScoringMode): void {
  setAccuracyBasis(mode === "extracted" ? "raw" : "final");
  try {
    localStorage.removeItem(CHOICE_KEY);
  } catch {
    /* storage blocked */
  }
}

export function setFinalOnlyChoice(on: boolean): void {
  setScoringModeChoice(on ? "final" : "both");
}

export function scoringMode(): ScoringMode {
  if (clientCopy || accuracyBasis !== "raw") return "final";
  return "extracted";
}

export function scoreFinalOnly(): boolean {
  return scoringMode() === "final";
}

export function scoreExtractedOnly(): boolean {
  return scoringMode() === "extracted";
}
