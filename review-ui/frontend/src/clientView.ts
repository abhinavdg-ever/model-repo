import { createContext } from "react";

/** The client's copy of the UI (CLIENT_VIEW=true in /api/config): Page Details shows only
 * the Final values, headed Algorithm (2026-10-27, user). */
export const ClientViewContext = createContext(false);

const CHOICE_KEY = "advantmed_accuracy_final_only";
let byDefault = false;
let admin = false;

/** Accuracy on the Final values alone, or the better of Final and Extracted (2026-10-27,
 * user). The client's copy defaults to Final only, ours to the better of the two; an admin
 * switches it with "Include Extracted: Yes / No" in the profile menu (remembered in this
 * browser). No also hides the Extracted column in Page Details, as the client's copy does
 * (2026-10-28, user). Set from /api/config before any chart is shown. */
export function setScoreFinalOnly(on: boolean): void {
  byDefault = on;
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

/** What accuracy scores on (2026-11-30, user: "Only E | Only F | Both"): the Extracted values only,
 * the Final values only, or the better of the two. Stored per browser; an older "yes" (Final only)
 * reads as "final", "no" as "both". */
export type ScoringMode = "extracted" | "final" | "both";
export const SCORING_MODES: { mode: ScoringMode; short: string; label: string }[] = [
  { mode: "extracted", short: "Only E", label: "Extracted values only" },
  { mode: "final", short: "Only F", label: "Final values only" },
  { mode: "both", short: "Both", label: "the better of Final and Extracted" },
];

function choice(): ScoringMode | null {
  try {
    const stored = localStorage.getItem(CHOICE_KEY);
    if (stored === "yes" || stored === "final") return "final";
    if (stored === "no" || stored === "both") return "both";
    return stored === "extracted" ? "extracted" : null;
  } catch {
    return null;
  }
}

export function setScoringModeChoice(mode: ScoringMode): void {
  try {
    localStorage.setItem(CHOICE_KEY, mode === (byDefault ? "final" : "both") ? "" : mode);
  } catch {
    /* storage blocked: the default stays */
  }
}

export function setFinalOnlyChoice(on: boolean): void {
  setScoringModeChoice(on ? "final" : "both");
}

export function scoringMode(): ScoringMode {
  if (clientCopy) return "final";
  const chosen = admin ? choice() : null;
  return chosen ?? (byDefault ? "final" : "both");
}

export function scoreFinalOnly(): boolean {
  return scoringMode() === "final";
}

export function scoreExtractedOnly(): boolean {
  return scoringMode() === "extracted";
}
