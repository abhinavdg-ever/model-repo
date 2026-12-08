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

/** What a score uses. The Accuracy page chooses No LLM, LLM, or Final and starts on Final.
 * Everywhere else stays on Final: there is no Extracted / Final / Both switch. */
export type ScoringMode = "extracted" | "final" | "both";
export type AccuracyBasis = "raw" | "llm" | "final";

let accuracyBasis: AccuracyBasis = "final";

export function setAccuracyBasis(next: AccuracyBasis): void {
  accuracyBasis = next;
}

export function currentAccuracyBasis(): AccuracyBasis {
  return accuracyBasis;
}

export function setScoringModeChoice(mode: ScoringMode): void {
  setAccuracyBasis(mode === "extracted" ? "llm" : "final");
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
  if (clientCopy || accuracyBasis === "final") return "final";
  return "extracted";
}

export function scoreFinalOnly(): boolean {
  return scoringMode() === "final";
}

export function scoreExtractedOnly(): boolean {
  return scoringMode() === "extracted";
}
