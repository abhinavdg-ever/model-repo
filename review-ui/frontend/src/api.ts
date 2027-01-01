import { dbChoiceHeader, type DbBackendInfo } from "./dbBackend";
import { deploymentHeaders, type DeploymentInfo } from "./deployment";
import { chartViewIsClient, finalSourceHeader } from "./clientView";
import { showArchivedHeader } from "./tagArchive";
import { clientLlm } from "./finalView";
import { groundTruthQuery, readGroundTruthSource } from "./groundTruthSource";
import { readSession, type Session } from "./session";

export type OcrRunStatus =
  | "QUEUED"
  | "IN_PROGRESS"
  | "COMPLETED"
  | "IMAGING_IN_PROGRESS"
  | "IMAGING_COMPLETED"
  | "FAILED";

export type FolderSummary = {
  id: string;
  name: string;
  page_count: number;
  ocr_processed: number;
  imaging_processed: number;
  ocr_status: OcrRunStatus;
  /** While the chart runs: its phase, "Stage 2/4 · Extraction" (2026-12-26). */
  run_phase?: string | null;
  last_updated_at: string | null;
  run_id?: string | null;
  batch_id?: string | null;
  ground_truth_available?: boolean;
  /** Pages with any ground truth (2026-12-16): the chart list's validation status. */
  ground_truth_pages?: number;
  /** A QA Ground Truth file loaded in Manual Review covers this chart (qa_ground_truth). */
  qa_ground_truth_available?: boolean;
  /** Marked Reviewed in History: the chart's ground truth is frozen. */
  reviewed?: boolean;
  reviewed_by?: string | null;
  reviewed_by_id?: number | null;
  /** 2027-01-01 (user: Allocation): the reviewer the chart is allocated to. */
  assigned_to?: string | null;
  assigned_to_id?: number | null;
  reviewed_at?: string | null;
  on_disk?: boolean;
  /** Chart metadata (manifest / metadata CSV). */
  project_scope?: string | null;
  source_name?: string | null;
  measure?: string | null;
  rr_method?: string | null;
  /** The chart's tags (2026-11-07). */
  tags?: string[];
  /** chart_list.chart_cluster (chart-clustering, 2026-11-15). */
  chart_cluster?: string | null;
  /** chart_list.language: spanish / mixed / english / unknown (2026-12-20, History's S badge). */
  language?: string | null;
};

export type FolderListParams = {
  limit?: number | null;
  offset?: number;
  q?: string;
  status?: OcrRunStatus[];
  run?: string[];
  batch?: string[];
  /** Project Scope. */
  scope?: string[];
  source?: string[];
  measure?: string[];
  /** RR Method. */
  retrieval?: string[];
  /** Chart tags: any of these ("(Blank)" = no tag). */
  tag?: string[];
  /** Chart clusters ("(Blank)" = not clustered). */
  cluster?: string[];
  /** Reviewed / Not Reviewed. */
  reviewed?: string[];
  /** With / No Ground Truth. */
  truth?: string[];
  /** Only charts last run at or after this ISO date-time (with its offset). */
  run_after?: string | null;
  /** Page count, inclusive (2026-11-25, user). */
  pages_min?: number | null;
  pages_max?: number | null;
  /** Chart confidence levels (High / Medium / Low / "(Blank)") and shown % range. */
  confidence?: string[];
  confidence_min?: number | null;
  confidence_max?: number | null;
  /** QA Ground Truth: Yes / No (2026-11-25, the testing user's column). */
  qa?: string[];
  /** 2026-12-20 (user: "remove spanish toggle in chart dropdown"): leave out Spanish charts. */
  remove_spanish?: boolean;
  /** 2026-12-21: the Chart column's Language filter (none = every language). */
  language?: string[];
  sort?: "filename" | "pages" | "updated";
  sort_dir?: "asc" | "desc";
};

export type FolderListResponse = {
  items: FolderSummary[];
  total: number;
  page_count_sum: number;
  ocr_processed_sum: number;
  /** Imaging Completed charts among the matches, their pages, and those with ground truth. */
  imaging_completed_charts?: number;
  imaging_completed_pages?: number;
  ground_truth_charts?: number;
  run_options: string[];
  batch_options: string[];
  scope_options?: string[];
  source_options?: string[];
  measure_options?: string[];
  retrieval_options?: string[];
  tag_options?: string[];
  cluster_options?: string[];
  language_options?: string[];
  reviewed_options?: string[];
  truth_options?: string[];
  limit: number | null;
  offset: number;
};

export type PageSummary = {
  page_number: number;
  filename: string;
  image_url: string;
  has_preliminary_ocr: boolean;
  has_final1_ocr: boolean;
  has_final2_ocr: boolean;
  has_imaging?: boolean;
};

export type FolderDetail = FolderSummary & {
  pages: PageSummary[];
  /** From manifest_member_list (SQL) or metadata CSV — available with folder shell. */
  manifest?: ImagingManifestDetails | null;
};

/** preliminary = Tess (_prelim), final1 = OSS/Docling (_final1.json), final2 = AzDocInt (_final2.json) */
export type OcrKind = "preliminary" | "final1" | "final2";

export type OutputMode = "ocr" | "imaging";

export type ExtractionFieldRow = {
  id: string;
  label: string;
  extracted: string;
  processed: string;
  confidence: number | null;
  ground_truth: string;
};

/** One LLM question about a page: its answer, whether it agrees with Final, its reason and why it was asked. */
export type LlmCall = {
  metric: string;
  status: string;
  answer: string;
  agrees: boolean | null;
  confidence: number | null;
  reason: string;
  why: string;
  model: string;
};

/** One key/value hit the extraction considered (admins' debug list, 2026-12-29). */
export type ExtractionCandidate = {
  text: string;
  key: string;
  region: string;
  sentence: string;
  score: number | null;
  model_score: number | null;
  accepted: boolean;
  selected: boolean;
  source: string;
};

export type ExtractionCandidateField = {
  id: string;
  label: string;
  total: number;
  candidates: ExtractionCandidate[];
};

export type ExtractionReviewResponse = {
  folder_id: string;
  available: boolean;
  model_version: string;
  page_file: string;
  fields: ExtractionFieldRow[];
  section_headers: OcrSectionHeader[];
  /** Admins only (empty otherwise): each key/value field's top 5 candidates with scores. */
  candidates?: ExtractionCandidateField[];
};

/** Every page's extraction review for a chart, by page file name. */
export type ExtractionPagesResponse = {
  folder_id: string;
  available: boolean;
  pages: Record<string, ExtractionReviewResponse>;
};

export type OcrSectionHeader = {
  text: string;
  level: number;
  left: number;
  top: number;
  width: number;
  height: number;
  /** A heading candidate that did not pass: shown and drawn lighter. */
  candidate?: boolean;
  /** A candidate that still reads like a heading: heavier than a form label. */
  heading_like?: boolean;
};

export type OcrTextResponse = {
  folder_id: string;
  kind: OcrKind;
  text: string;
  section_headers_by_file?: Record<string, OcrSectionHeader[]>;
};

export type ImagingPageResult = {
  pageNumber: number;
  fileName: string;
  memberName: string | null;
  memberDob: string | null;
  memberId: string | null;
  memberConfidence: number | null;
  /** The member stage's page verdict: verified / wrong_member / not_verified. */
  memberPageStatus?: string | null;
  /** The people the page names who are not the manifest member. */
  memberOtherNames?: string[] | null;
  handwrittenOrPrinted: string | null;
  handwrittenOrPrintedConfidence?: number | null;
  /** Printed | Handwritten | Form | Visual | Blank | Uncertain */
  documentType?: string | null;
  /** Page-tag model only. */
  isVisible?: boolean | null;
  /** Page-tag model only, 0–100. */
  handwrittenAreaPct?: number | null;
  orientationAngle: number | null;
  tiltAngle: number | null;
  mirrored: boolean | null;
  /** Stage 1's measured values' confidences: orientation, mirrored, tilt, visibility, handwritten_area. */
  measuredConfidences?: Record<string, number> | null;
  /** The page classifier's model / keyword agreement tier, A (both #1) to E (2026-11-24). */
  classificationTier?: string | null;
  /** The subtype's own confidence (the deepest named level), apart from the page type's. */
  subtypeConfidence?: number | null;
  /** The page's own (Extracted) codability confidence (2026-12-03). */
  codabilityConfidence?: number | null;
  pageQualityTag?: string | null;
  /** The OCR match rate the routing ended on, 0-1 (2026-11-19, user). */
  ocrMatchRate?: number | null;
  /** page_list.language: spanish / mixed / english / unknown (2026-12-19, user). */
  language?: string | null;
  /** Readability (2026-11-28, user; was Visibility): is_readable, and why not. */
  isReadable?: boolean | null;
  /** Readability v2 (2026-11-28): the rule (R0 = blank page, Not Applicable), score, confidence, review. */
  readabilityRule?: string | null;
  readabilityConfidence?: number | null;
  readabilityWhy?: string | null;
  /** 2026-12-06: isReadable is the LLM stage's answer (Extracted (LLM)). */
  readabilityLlm?: boolean | null;
  pageQualityConfidence: number | null;
  /** Encounter classification — logic TBD; UI shows Yet to Process when absent. */
  encounterType?: string | null;
  dosFrom: string | null;
  dosTo: string | null;
  dosConfidence: number | null;
  docDosFrom?: string | null;
  docDosTo?: string | null;
  /** DOS resolver label. `span` only on runs from before the continuity stage. */
  dosMatch?: string | null;
  /** The page's own date; `continuation` on runs from before the continuity stage. */
  finalDos?: string | null;
  /** Document continuity: which document the page belongs to. */
  documentSeq?: number | null;
  /** single | first | continue | last */
  documentPosition?: string | null;
  /** 2026-12-05: a Progress Note document's section (note | additional) and its note-end page
   * (the Signature page); null outside Progress Notes. */
  noteSection?: string | null;
  isNoteEnd?: boolean | null;
  /** A new note starts partway down this page: it starts its encounter and ends the previous one. */
  sharedStart?: boolean | null;
  /** imaging_final's blank / junk ("Yes (Junk)" / "Yes (Blank)" / "No") and readability (2026-12-10). */
  finalBlankOrJunk?: string | null;
  finalReadable?: boolean | null;
  finalReadabilityRule?: string | null;
  noteEndConfidence?: number | null;
  /** "First (Doc 3)", "Continue (Doc 3)", "Last (Doc 3)", "Single (Doc 3)" */
  documentLabel?: string | null;
  /** new_document | continue | unknown */
  continuityDecidedBy?: string | null;
  /** 2026-12-30: the Break Before decision (new_document | continue), its score, confidence and signals. */
  continuityRelation?: string | null;
  continuityEvidence?: string | null;
  continuityScore?: number | null;
  /** 2026-12-30: the page classification decision (page_classification.axes), for the Debug tab. */
  pageTypeDebug?: {
    decidedBy?: string | null; how?: string | null; leaf?: string | null; confidence?: number | null;
    tier?: string | null; modelSource?: string | null; titleL1?: string | null; rule?: string | null;
    deciding?: string | string[] | null;
    modelTop?: { path: string; score: number | null }[]; keywordTop?: { path: string; score: number | null }[];
    hits?: Record<string, string[]>;
  } | null;
  continuityConfidence?: number | null;
  noteEndReason?: string | null;
  /** Final values (imaging_final). Inside a document, its first page's. */
  finalPageType?: string | null;
  /** Codable | Non-Codable | Discharge — follows finalPageType. */
  finalCodeable?: string | null;
  finalDosFrom?: string | null;
  finalDosTo?: string | null;
  /** Final specialty (imaging_final): the page's own. */
  finalSpecialty?: string | null;
  /** 2026-12-09 (user: "the final UI should just show db values"): imaging_final's own values
   * (finalView). hasFinal: the page has an imaging_final row. */
  hasFinal?: boolean | null;
  finalMemberName?: string | null;
  finalMemberDob?: string | null;
  finalMemberId?: string | null;
  finalEncounterType?: string | null;
  finalProviderName?: string | null;
  finalProviderCredentials?: string | null;
  finalProviderSigners?: { name?: string | null; credentials?: string | null; signatureDate?: string | null }[] | null;
  finalProviderSignature?: string | null;
  finalProviderSignatureConfidence?: number | null;
  /** 2026-12-12 (user): Final (LLM), imaging_final_llm -- only the fields the LLM answered
   * (readability, blank / junk, page type, DOS, signature, member; llm_encounter's page type). */
  hasFinalLlm?: boolean | null;
  /** 2026-12-13: Final (LLM)'s member match (Yes / No); No when the LLM found a second patient. */
  finalMemberMatch?: string | null;
  /** The Debug tab's LLM calls (admins, 2026-12-29): per metric, from imaging_final_llm.llm_detail. */
  llmCalls?: LlmCall[] | null;
  finalLlm?: {
    pageType?: string | null;
    codeable?: string | null;
    blankOrJunk?: string | null;
    readable?: boolean | null;
    /** The rotation LLM's turn and the flip that goes with it (2026-12-20). */
    orientationAngle?: number | null;
    mirrored?: boolean | null;
    memberName?: string | null;
    memberDob?: string | null;
    dosFrom?: string | null;
    dosTo?: string | null;
    providerSignature?: string | null;
    providerName?: string | null;
    providerCredentials?: string | null;
    memberMatch?: string | null;
    /** The other people on the page the LLM found (shown beside the member as No). */
    memberOtherNames?: string[];
    /** A page the LLM made Main again (2026-12-13): the specialty and encounter type the pipeline gave it. */
    specialty?: string | null;
    encounterType?: string | null;
    /** The duplicate LLM's verdict (2026-12-23): Final (LLM)'s own Is Duplicate and its original page file. */
    isDuplicate?: boolean;
    duplicateOf?: string | null;
    /** Fields sent to the LLM whose answer was not used (rejected, ambiguous, failed). */
    sent?: string[];
    /** The questions whose answer Final (LLM) used (llm_detail keys; encounter_page_type as page_type). */
    used?: string[];
    confidences?: Record<string, number>;
    reasons?: Record<string, string>;
  } | null;
  /** Each Final value's confidence (imaging_final.confidences): >= 0.8 good, 0.5–0.8
   * passable, < 0.5 review. Keys: page_type, codability, specialty, dos, encounter_type,
   * member, provider, blank_junk, handwriting. */
  finalConfidences?: Record<string, number> | null;
  /** The Final values below the review line. */
  reviewFields?: string[] | null;
  blankJunkConfidence?: number | null;
  blankJunkWhy?: string | null;
  encounterConfidence?: number | null;
  sequenceConfidence?: number | null;
  /** null = not classified yet → UI shows NA; else "Yes (Blank)" | "Yes (Junk)" | "No" */
  blankOrJunk?: string | null;
  /** null = not classified → NA */
  isDuplicate?: boolean | null;
  /** Always false since 2026-11-11 (user): there are no Partials any more. */
  isPartialDuplicate?: boolean | null;
  /** "Copy of N" (2026-11-11, user): a 100% text match a hard block kept from being a
   * duplicate; a Main page. */
  isDuplicateContent?: boolean | null;
  /** The page's highest duplicate similarity (0–1), whatever its verdict. */
  duplicateConfidence?: number | null;
  /** Page file this page was marked a duplicate of, e.g. "4.png". */
  duplicateOf?: string | null;
  /** Blank/Main/Duplicate → Not Available; Invoice|Cover → type */
  pageType: string | null;
  pageTypeConfidence: number | null;
  /** Page-axes specialty; no ground truth exists for it. */
  specialty?: string | null;
  specialtyConfidence?: number | null;
  /** Accuracy report: semantic similarity of the ground-truth page type (0–1). */
  pageTypeSemantic?: number | null;
  /** Codable | Non-Codable | Discharge (older runs: Codeable / Non Codeable). */
  isCodeable?: string | null;
  /** Pipeline / file order (1-based). */
  currentSequence?: number | null;
  /** Reordered sequence — logic TBD. */
  actualSequence?: number | null;
  /** Name, credentials, and signature from the provider-signature CSV. */
  providerName?: string | null;
  providerCredentials?: string | null;
  providerSignature?: string | null;
  providerSignatureConfidence?: number | null;
  /** The questions the LLM assist checked on this page (blank_junk, member, dos, page_type, provider, readability). */
  llmChecked?: string[] | null;
  /** Every accepted signer, the selected one first. None on rows from before 2026-10-18. */
  providerSigners?: { name?: string | null; credentials?: string | null; signatureDate?: string | null }[] | null;
  groundTruth?: PageGroundTruth | null;
};

export type PageGroundTruth = {
  pageNumber: number;
  sourcePageId?: string | null;
  memberName?: string | null;
  memberDob?: string | null;
  memberId?: string | null;
  dosFrom?: string | null;
  dosTo?: string | null;
  encounterType?: string | null;
  pageType?: string | null;
  codeable?: string | null;
  blankPage?: string | null;
  junkPage?: string | null;
  isInvoice?: string | null;
  pageSequence?: string | null;
  rotation?: string | null;
  isVisible?: string | null;
  renderingProvider?: string | null;
  /** Yes / No. Older rows hold credentials here. */
  providerSignature?: string | null;
  providerCredentials?: string | null;
  /** Free text (2026-10-27, user): page_subtype and provider_specialty. */
  pageSubtype?: string | null;
  specialty?: string | null;
  /** Encounter type (2026-10-27, user): page_ground_truth.encounter_label, since
   * encounter_type holds the page-type label of the client sheet. */
  encounterLabel?: string | null;
  tilt?: string | null;
  /** High / Medium / Low. */
  quality?: string | null;
  mirrored?: string | null;
  printedOrHandwritten?: string | null;
  isDuplicate?: string | null;
  /** The Handwritten % band, as picked (page_ground_truth.handwritten_pct). */
  handwrittenPct?: string | null;
  /** Progress Note section: Note / Additional / Signature (the note-end page); 2026-12-06. */
  noteSection?: string | null;
  /** The page's last manual save: who, and when (GMT ISO; shown in IST). Read only. */
  reviewedBy?: string | null;
  reviewedAt?: string | null;
  /** The page's last spreadsheet load (UTC ISO). */
  bulkUploadedAt?: string | null;
};

export type ImagingManifestDetails = {
  member: string | null;
  dob: string | null;
  memberId: string | null;
  /** The chart's measure and service note; the requested DOS window read from the note. */
  measure?: string | null;
  serviceNote?: string | null;
  serviceFrom?: string | null;
  serviceTo?: string | null;
  serviceWindowText?: string | null;
};

export type ImagingVerificationDetails = {
  finalStatus: string | null;
  matchedName?: string | null;
  matchedMemberId?: string | null;
  matchedConfidence: number | null;
  pagesMatched: number | null;
  pagesChecked: number | null;
  decisionReason: string | null;
};

export type ImagingSectionsProcessed = {
  member: boolean;
  dos: boolean;
  hw: boolean;
  quality?: boolean;
  rotation: boolean;
  junk: boolean;
  codeable?: boolean;
  encounter?: boolean;
  sequencing?: boolean;
  verification: boolean;
};

/** One encounter staged by the pipeline (staging/continuity.json → encounters). */
export type StagedEncounter = {
  seq: number;
  document?: number | null;
  page_family?: string | null;
  pages: string[];
  dos_from?: string | null;
  dos_to?: string | null;
  encounter_type?: string | null;
  encounter_label?: string | null;
  confidence?: number | null;
  decided_by?: string | null;
  reason?: string | null;
  matched_keyword?: string | null;
};

export type ImagingDocumentResponse = {
  folder_id: string;
  manifest: ImagingManifestDetails;
  verification?: ImagingVerificationDetails | null;
  verifications?: ImagingVerificationDetails[];
  pages: ImagingPageResult[];
  sectionsProcessed?: ImagingSectionsProcessed;
  /** Staged encounter grouping; empty or absent = derive it from documentSeq. */
  encounters?: StagedEncounter[];
  /** chart_sequencing_results (2026-12-19): the page_sequencing stage's chart summary. */
  chartSequence?: ChartSequence | null;
};

export type ChartSequence = {
  method: string | null;
  confidence: number | null;
  minConfidence: number | null;
  pOutOfOrder: number | null;
  pagesMoved: number | null;
  mainPages?: number | null;
};

export type BlobAuthMode = "entra" | "sas";

export type AppConfig = {
  /** The mode this browser is in: its Local / DB switch, else DATA_MODE. */
  /** Always "production": the database is the only source (2026-11-07). */
  data_mode: string;
  /** A database is configured, so the DB side of the switch is offered. */
  db_available?: boolean;
  default_mode?: string;
  mode_label?: string;
  file_viewer_blob_enabled: boolean;
  blob_auth_mode: BlobAuthMode;
  blob_account_url: string;
  blob_container: string;
  blob_path_template: string;
  blob_entra_ready: boolean;
  blob_auth_required: boolean;
  blob_sas_configured: boolean;
  /** Playground (admins): CORE_PIPELINE_URLS is set on the server; the first is the default. */
  playground_enabled?: boolean;
  playground_targets?: { label: string; url: string }[];
  playground_container?: string;
  /** CLIENT_VIEW: Page Details shows Final only, headed Algorithm. */
  client_view?: boolean;
};

export const OCR_TAB_LABELS: Record<OcrKind, string> = {
  preliminary: "Preliminary (Tess)",
  final1: "Final (OSS)",
  final2: "Final (AzDocInt)",
};

export const OCR_STATUS_LABELS: Record<OcrRunStatus, string> = {
  QUEUED: "Queued",
  IN_PROGRESS: "OCR in Progress",
  COMPLETED: "OCR Completed",
  IMAGING_IN_PROGRESS: "Imaging in Progress",
  IMAGING_COMPLETED: "Imaging Completed",
  FAILED: "Failed",
};

/** R1 / Run1 / 1 → "Run 1". Blank (no RunN in the folder path) is "Test". */
export function formatRunLabel(raw: string | null | undefined): string {
  const s = (raw || "").trim();
  if (!s || s.toLowerCase() === "test") return "Test";
  const m = /^(?:run[_.\-\s]*)?r?(\d+)$/i.exec(s);
  return m ? `Run ${m[1]}` : s;
}

/** B1 / Batch1 / 1 → "Batch 1". Blank (no BatchN in the folder path) is "Test". */
export function formatBatchLabel(raw: string | null | undefined): string {
  const s = (raw || "").trim();
  if (!s || s.toLowerCase() === "test") return "Test";
  const m = /^(?:batch[_.\-\s]*)?b?(\d+)$/i.exec(s);
  return m ? `Batch ${m[1]}` : s;
}

/** The admin store switch: what this deployment can use and what it is on (dbBackend.ts). */
export function fetchDbBackendInfo(): Promise<DbBackendInfo> {
  return api("/api/db-backend");
}

/** The deployment versions with output on Cosmos (deployment.ts); enabled false when the store keeps none. */
export function fetchDeployments(): Promise<DeploymentInfo> {
  return api("/api/deployments");
}

/** 2026-12-30 (user: "I have to signout and sign in to see the KV results"): is the stored sign-in still accepted?
 * False only on a 401 (expired, or the backend restarted without AUTH_SECRET); a network error is not a sign-out. */
export async function sessionStillValid(): Promise<boolean> {
  const token = readSession()?.token;
  if (!token) return false;
  try {
    const res = await fetch("/api/auth/me", { headers: { Authorization: `Bearer ${token}` } });
    return res.status !== 401;
  } catch {
    return true;
  }
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  // Every request carries the signed-in user, so a ground-truth save records who made it.
  const token = readSession()?.token;
  const res = await fetch(path, {
    ...init,
    headers: {
      // A FormData upload sets its own multipart Content-Type (2027-01-01, Allocation).
      ...(init?.body && !(init.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      // An admin's Postgres / Cosmos choice (ignored by the backend for anyone else).
      ...dbChoiceHeader(),
      // Which table Final reads (2026-12-12): the Accuracy page's Final / Final (LLM).
      ...finalSourceHeader(),
      // An admin's Show archived (2026-12-16): charts with an archived tag are listed again.
      ...showArchivedHeader(),
      // 2026-12-27 (user): which deployment's output to read on Cosmos (latest unless chosen).
      ...deploymentHeaders(),
      ...init?.headers,
    },
  });
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new Error(detail || `${res.status} ${res.statusText}`);
  }
  return res.json() as Promise<T>;
}

/** Chart confidence for History (2026-11-19, user): the confidenceLevel.ts rule, on the server. */
export type FolderConfidence = {
  level: "high" | "medium" | "low" | null;
  value: number | null;
  counts: { high: number; medium: number; low: number };
};

export function getFoldersConfidence(ids: string[]): Promise<Record<string, FolderConfidence>> {
  const sp = new URLSearchParams();
  for (const id of ids) sp.append("ids", id);
  return api(`/api/folders-confidence?${sp.toString()}`);
}

/** Admins only: run charts again from their recorded blob source (History's Rerun). */
export function rerunCharts(body: { target: string; charts: string[]; skip_ocr: boolean }): Promise<{
  target: string;
  target_label: string;
  runs: unknown[];
}> {
  return api("/api/playground/rerun", { method: "POST", body: JSON.stringify(body) });
}

/** Admins only: delete a chart and its pipeline results (ground truth, manifest and files
 * on disk are kept). */
export function deleteFolder(folderId: string): Promise<{ chart_name: string; page_count: number | null }> {
  return api(`/api/folders/${encodeURIComponent(folderId)}`, { method: "DELETE" });
}

export type PlaygroundRunRequest = {
  /** One of playground_targets. */
  target: string;
  container_name: string;
  input_path: string;
  chart_list: string;
  skip_ocr: boolean;
  skip_completed: boolean;
};

export type PlaygroundRunResponse = {
  /** The core-pipeline the run went to, and its label (VM / Local). */
  target: string;
  target_label: string;
  /** What was sent to core-pipeline's batch-run, output_path derived. */
  request: Record<string, unknown> & { input_path: string; output_path: string };
  /** core-pipeline's answer (queued in the background). */
  pipeline: Record<string, unknown>;
};

/** Admins only: start a core-pipeline batch run over a blob folder. */
export function startPlaygroundRun(body: PlaygroundRunRequest): Promise<PlaygroundRunResponse> {
  return api("/api/playground/batch-run", { method: "POST", body: JSON.stringify(body) });
}

/** Admins only: every chart tag and the charts carrying it (the Playground's Tag Run). */
export function playgroundTags(): Promise<{ tags: { tag: string; charts: string[] }[] }> {
  return api("/api/playground/tags");
}

export type PlaygroundTagRunResponse = {
  target: string;
  target_label: string;
  /** What was sent to core-pipeline's batch-run-tag. */
  request: Record<string, unknown>;
  /** The tagged charts started. */
  charts: string[];
  pipeline: Record<string, unknown>;
};

/** Admins only: every chart cluster and its charts (the Playground's Cluster Run, 2026-12-09). */
export function playgroundClusters(): Promise<{ clusters: { cluster: string; charts: string[] }[] }> {
  return api("/api/playground/clusters");
}

/** Admins only: run every chart in the cluster(s), each from its recorded blob folder to its own
 * Processed folder (core-pipeline batch-run-cluster). */
export function startPlaygroundClusterRun(body: {
  target: string;
  clusters: string[];
  skip_ocr: boolean;
  skip_completed: boolean;
}): Promise<PlaygroundTagRunResponse> {
  return api("/api/playground/cluster-run", { method: "POST", body: JSON.stringify(body) });
}

/** Admins only: run every chart with the tag(s), across runs and batches, each from its
 * recorded blob folder to its own Processed folder. */
export function startPlaygroundTagRun(body: {
  target: string;
  tags: string[];
  match: "any" | "all";
  skip_ocr: boolean;
  skip_completed: boolean;
}): Promise<PlaygroundTagRunResponse> {
  return api("/api/playground/tag-run", { method: "POST", body: JSON.stringify(body) });
}

export type UserRole = "reviewer" | "lead" | "admin" | "viewer";

// -- Allocation (2027-01-01, user): Admins and Leads assign records from one .xlsx --------------

export type AllocationRow = { row: number; record: string; user: string; action: string; result: string; message: string };
export type AllocationResult = { rows: AllocationRow[]; applied: boolean };

async function allocationUpload(path: string, file: File): Promise<AllocationResult> {
  const form = new FormData();
  form.append("file", file);
  return api(path, { method: "POST", body: form });
}

/** What each row of the upload would do; nothing changes. */
export function previewAllocation(file: File): Promise<AllocationResult> {
  return allocationUpload("/api/allocation/preview", file);
}

/** Carry out every row that can be. */
export function applyAllocation(file: File): Promise<AllocationResult> {
  return allocationUpload("/api/allocation/apply", file);
}

async function downloadBlob(path: string, init: RequestInit, fileName: string): Promise<void> {
  const token = readSession()?.token;
  const res = await fetch(path, {
    ...init,
    headers: { ...(init.body ? { "Content-Type": "application/json" } : {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  if (!res.ok) throw new Error((await res.text().catch(() => "")) || `HTTP ${res.status}`);
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = fileName;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function downloadAllocationTemplate(): Promise<void> {
  return downloadBlob("/api/allocation/template", {}, "allocation_template.xlsx");
}

export function downloadAllocationResults(result: AllocationResult): Promise<void> {
  return downloadBlob("/api/allocation/results", { method: "POST", body: JSON.stringify(result) }, "allocation_results.xlsx");
}

/** The signed-in user's next allocated record (History's Start), null when none is left. */
export function nextAllocatedRecord(skip: string[] = []): Promise<{ chart: string | null; remaining: number }> {
  const sp = new URLSearchParams();
  for (const chart of skip) sp.append("skip", chart);
  const qs = sp.toString();
  return api(`/api/allocation/next${qs ? `?${qs}` : ""}`);
}

export type UserRow = {
  username: string;
  name: string;
  role: UserRole;
  isActive: boolean;
  lastLoginAt: string | null;
};

/** Admins only: every user (no passwords). */
export function listUsers(): Promise<UserRow[]> {
  return api("/api/users");
}

/** Admins only: a new user; fails (409) when the username is taken. */
export function createUser(body: { username: string; name: string; password: string; role: UserRole }): Promise<UserRow> {
  return api("/api/users", { method: "POST", body: JSON.stringify(body) });
}

/** Admins only: a new password for an existing user; fails (404) when there is none. */
/** Admins only (2026-11-29): a new role for an existing user. */
export function setUserRole(body: { username: string; role: UserRole }): Promise<UserRow> {
  return api("/api/users/role", { method: "PUT", body: JSON.stringify(body) });
}

export function resetUserPassword(body: { username: string; password: string }): Promise<UserRow> {
  return api("/api/users/password", { method: "PUT", body: JSON.stringify(body) });
}

export type OcrSearchSnippet = { before: string; match: string; after: string };
export type OcrSearchPage = { page_number: number | null; page_name: string; hits: number; snippets: OcrSearchSnippet[] };
/** A section header that matches: its page, its text and the match within it. */
export type OcrSearchHeader = {
  page_number: number | null;
  page_name: string;
  text: string;
  hits: number;
  snippet: OcrSearchSnippet;
};
export type OcrSearchChart = {
  chart: string;
  run: string;
  batch: string;
  /** Every page of the chart; null when the chart has no page_list rows. */
  total_pages: number | null;
  /** Word hits in the Tesseract text, and the pages they are on. */
  hits: number;
  pages: OcrSearchPage[];
  /** Section headers that match, and how many pages they are on. */
  header_hits: number;
  header_pages: number;
  headers: OcrSearchHeader[];
};
export type OcrSearchBatch = { run: string; batch: string; charts: number; pages: number; hits: number; header_hits: number };
export type OcrSearchResult = {
  query: string;
  whole_word: boolean;
  charts: OcrSearchChart[];
  batches: OcrSearchBatch[];
  total_charts: number;
  total_pages: number;
  total_hits: number;
  total_header_hits: number;
  /** Section headers past the cap were left out. */
  truncated: boolean;
  /** Pages per chunk. */
  max_pages: number;
  /** Lazy loading (2026-11-16): this chunk's first page, the next chunk's (null: no more),
   * and every matching page (the first chunk only; null when unknown). */
  offset?: number;
  next_offset?: number | null;
  matching_pages?: number | null;
};

/** Admins only: pages whose Tesseract text has the word or phrase, a chunk at a time. */
export function searchOcr(params: { q: string; wholeWord: boolean; run?: string; batch?: string; offset?: number }): Promise<OcrSearchResult> {
  const qs = new URLSearchParams({ q: params.q, whole_word: String(params.wholeWord) });
  if (params.offset) qs.set("offset", String(params.offset));
  if (params.run?.trim()) qs.set("run", params.run.trim());
  if (params.batch?.trim()) qs.set("batch", params.batch.trim());
  return api(`/api/search/ocr?${qs.toString()}`);
}

export type ValueSide = "prediction" | "ground_truth";
export type ValueOperator = "is" | "contains" | "empty";
export type ValueCondition = { column: string; side: ValueSide; op: ValueOperator; value: string };
export type ValueSearchColumn = { key: string; label: string };
export type ValueSearchPage = {
  page_number: number | null;
  page_name: string;
  values: Record<string, { prediction: string | null; ground_truth: string | null }>;
};
export type ValueSearchChart = { chart: string; run: string; batch: string; total_pages: number | null; pages: ValueSearchPage[] };
export type ValueSearchResult = {
  columns: ValueSearchColumn[];
  charts: ValueSearchChart[];
  batches: { run: string; batch: string; charts: number; pages: number }[];
  total_charts: number;
  total_pages: number;
  truncated: boolean;
  max_pages: number;
};

/** Admins only: the columns a value search reads. */
export function valueSearchColumns(): Promise<{ columns: ValueSearchColumn[] }> {
  return api("/api/search/values/columns");
}

/** A column's values on one side, most pages first. */
export function valueSearchOptions(column: string, side: ValueSide): Promise<{ options: { value: string; pages: number }[] }> {
  const qs = new URLSearchParams({ column, side });
  return api(`/api/search/values/options?${qs.toString()}`);
}

/** Admins only: pages whose Prediction or Ground Truth has the columns at the values (all must hold). */
export function searchValues(body: { conditions: ValueCondition[]; run?: string; batch?: string }): Promise<ValueSearchResult> {
  return api("/api/search/values", {
    method: "POST",
    body: JSON.stringify({ conditions: body.conditions, run: body.run?.trim() || null, batch: body.batch?.trim() || null }),
  });
}

/** The server's ``detail`` from a failed call's message, else the message. */
export function errorDetail(err: unknown, fallback: string): string {
  const raw = err instanceof Error ? err.message : String(err);
  try {
    const detail = (JSON.parse(raw) as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return detail.map((d) => (d as { msg?: string }).msg ?? String(d)).join("; ");
    return raw || fallback;
  } catch {
    return raw || fallback;
  }
}

/** Sign in; throws with the server's message ("Invalid username or password.") on failure. */
export async function login(username: string, password: string): Promise<Session> {
  const res = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...deploymentHeaders() },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) {
    let detail = "";
    try {
      detail = ((await res.json()) as { detail?: string }).detail ?? "";
    } catch {
      /* not JSON */
    }
    throw new Error(detail || (res.status === 401 ? "Invalid username or password." : "Sign-in failed."));
  }
  return (await res.json()) as Session;
}

export function getAppConfig(): Promise<AppConfig> {
  return api("/api/config");
}

export function listFolders(params?: FolderListParams): Promise<FolderListResponse> {
  const sp = new URLSearchParams();
  if (params?.limit != null && params.limit > 0) {
    sp.set("limit", String(params.limit));
  }
  if (params?.offset != null && params.offset > 0) {
    sp.set("offset", String(params.offset));
  }
  if (params?.q?.trim()) sp.set("q", params.q.trim());
  for (const s of params?.status ?? []) sp.append("status", s);
  for (const s of params?.run ?? []) sp.append("run", s);
  for (const s of params?.batch ?? []) sp.append("batch", s);
  for (const s of params?.scope ?? []) sp.append("scope", s);
  for (const s of params?.source ?? []) sp.append("source", s);
  for (const s of params?.measure ?? []) sp.append("measure", s);
  for (const s of params?.retrieval ?? []) sp.append("retrieval", s);
  for (const s of params?.tag ?? []) sp.append("tag", s);
  for (const s of params?.cluster ?? []) sp.append("cluster", s);
  for (const s of params?.reviewed ?? []) sp.append("reviewed", s);
  for (const s of params?.truth ?? []) sp.append("truth", s);
  // 2026-12-30 (user): the Last Run At calendar gives "from|until" (either side may be empty; no until = till now).
  if (params?.run_after) {
    const [from, until] = params.run_after.split("|");
    if (from) sp.set("run_after", from);
    if (until) sp.set("run_before", until);
  }
  if (params?.pages_min != null) sp.set("pages_min", String(params.pages_min));
  if (params?.pages_max != null) sp.set("pages_max", String(params.pages_max));
  for (const s of params?.confidence ?? []) sp.append("confidence", s);
  if (params?.confidence_min != null) sp.set("confidence_min", String(params.confidence_min));
  if (params?.confidence_max != null) sp.set("confidence_max", String(params.confidence_max));
  for (const s of params?.qa ?? []) sp.append("qa", s);
  if (params?.remove_spanish) sp.set("remove_spanish", "true");
  for (const s of params?.language ?? []) sp.append("language", s);
  if (params?.sort) sp.set("sort", params.sort);
  if (params?.sort_dir) sp.set("sort_dir", params.sort_dir);
  const qs = sp.toString();
  return api(`/api/folders${qs ? `?${qs}` : ""}`);
}

export function getFolder(folderId: string): Promise<FolderDetail> {
  return api(`/api/folders/${encodeURIComponent(folderId)}`);
}

export function getFolderOcr(folderId: string, kind: OcrKind): Promise<OcrTextResponse> {
  const params = new URLSearchParams({ kind });
  return api(`/api/folders/${encodeURIComponent(folderId)}/ocr?${params}`);
}

/** The chart's QA ground truth by page number (qa_ground_truth), for the testing user's QA
 * Ground Truth column (2026-11-25). */
export function getFolderQaGroundTruth(
  folderId: string,
): Promise<{ pages: Record<string, Record<string, string | null>> }> {
  return api(`/api/folders/${encodeURIComponent(folderId)}/qa-ground-truth`);
}

/** The testing user's QA values for one page, entered in the chart view (2026-11-25): only the
 * qa_ground_truth columns given are set; "" clears one. Returns the page as saved. */
export function saveQaGroundTruth(
  folderId: string,
  pageNumber: number,
  values: Record<string, string>,
): Promise<{ page: Record<string, string | null> }> {
  return api(`/api/folders/${encodeURIComponent(folderId)}/qa-ground-truth/${pageNumber}`, {
    method: "PUT",
    body: JSON.stringify({ values }),
  });
}

export function getFolderImaging(folderId: string): Promise<ImagingDocumentResponse> {
  return api<ImagingDocumentResponse>(
    `/api/folders/${encodeURIComponent(folderId)}/imaging${groundTruthQuery()}`,
  ).then(withDuplicateValues).then(withClientView);
}

/** 2026-12-16 (user): a chart opened from the Accuracy page's Client view (?view=client) keeps only the LLM's DOS
 * and Blank / Junk answers on its pages, so its LLM column is Client. */
function withClientView(doc: ImagingDocumentResponse): ImagingDocumentResponse {
  return chartViewIsClient() ? { ...doc, pages: doc.pages.map(clientLlm) } : doc;
}

/** A page with no Blank / Junk verdict whose Type (Printed/HW) is Blank reads
 * "Yes (Blank)", on the page and in the accuracy report (2026-10-27, user): the image
 * stage saw no ink, so the blank / junk stage had no text to judge. */
function withBlankFromType(page: ImagingPageResult): ImagingPageResult {
  if (String(page.blankOrJunk ?? "").trim()) return page;
  const type = String(page.documentType || page.handwrittenOrPrinted || "").trim().toLowerCase();
  return type === "blank" ? { ...page, blankOrJunk: "Yes (Blank)" } : page;
}

/** 2026-12-09 (user: "for duplicates db should copy from the seed.. the final ui should just show
 * db values"): nothing is copied from a duplicate's original here -- imaging_final holds the
 * original's values for it (2026-10-26 to 12-09 this copied every content value). */
export function withDuplicateValues(doc: ImagingDocumentResponse): ImagingDocumentResponse {
  return doc.pages.some((page) => withBlankFromType(page) !== page)
    ? { ...doc, pages: doc.pages.map(withBlankFromType) }
    : doc;
}


export type AccuracyChartPayload = {
  chartId: string;
  chartName: string;
  lastUpdatedAt?: string | null;
  lastVerifiedAt?: string | null;
  runId?: string | null;
  batchId?: string | null;
  projectScope?: string | null;
  sourceName?: string | null;
  measure?: string | null;
  rrMethod?: string | null;
  tags?: string[];
  chartCluster?: string | null;
  /** chart_list.language: spanish / mixed / english / unknown (2026-12-18, user). */
  language?: string | null;
  metrics?: Record<string, { correct: number; wrong: number; scored: number }> | null;
  overall?: { correct: number; wrong: number; scored: number } | null;
  document?: ImagingDocumentResponse | null;
  /** The chart's pages with no ground truth (2026-12-10): counted in its confidence only. */
  confidencePages?: ImagingPageResult[] | null;
  /** 2026-12-27 (user): the chart scored on the backend (services/accuracy_scoring), shaped as ChartAccuracy. */
  scored?: unknown;
};

/** ``fresh`` skips the backend's minute-long reuse of the report (Refresh). */
/** Every chart's QA ground truth by page (2026-11-25): the testing user's QA accuracy. */
export function getAllQaGroundTruth(): Promise<{ charts: Record<string, Record<string, Record<string, string | null>>> }> {
  return api("/api/qa-ground-truth");
}

/** ``basis``: score Final or Extracted values; ``withDocument``: also send each chart's document (QA scoring,
 * done in the browser). Otherwise each chart comes scored by the backend (``scored``, 2026-12-27). */
export function getAccuracyReport(
  fresh = false,
  basis: "final" | "extracted" = "final",
  withDocument = false,
): Promise<{ charts: AccuracyChartPayload[] }> {
  const params = new URLSearchParams(groundTruthQuery().replace(/^\?/, ""));
  if (fresh) params.set("refresh", "true");
  params.set("basis", basis);
  if (withDocument) params.set("with_document", "true");
  return api<{ charts: AccuracyChartPayload[] }>(`/api/accuracy?${params.toString()}`).then((report) => ({
    ...report,
    charts: report.charts.map((chart) =>
      chart.document ? { ...chart, document: withDuplicateValues(chart.document) } : chart,
    ),
  }));
}


/** Fired on window after a ground-truth save succeeds (detail: the folder id), so the
 * "Last Updated By" banner reloads. */
export const GROUND_TRUTH_SAVED = "ground-truth-saved";

function announceSave<T>(folderId: string, saved: Promise<T>): Promise<T> {
  return saved.then((result) => {
    window.dispatchEvent(new CustomEvent(GROUND_TRUTH_SAVED, { detail: folderId }));
    return result;
  });
}

/** Who last changed one ground-truth tab: a user's save, or (bulk) the spreadsheet load. */
export type GroundTruthUpdate = { bulk: boolean; by?: string | null; at?: string | null };

export type ChartGroundTruthUpdates = {
  page: GroundTruthUpdate;
  encounter: GroundTruthUpdate;
  sequencing: GroundTruthUpdate;
  member: GroundTruthUpdate;
  /** What the review still lacks, one line each; shown before marking Reviewed. */
  missing?: string[];
};

export function getGroundTruthUpdates(folderId: string): Promise<ChartGroundTruthUpdates> {
  return api(`/api/folders/${encodeURIComponent(folderId)}/ground-truth/updates`);
}

export function savePageGroundTruth(
  folderId: string,
  body: PageGroundTruth,
): Promise<PageGroundTruth> {
  return announceSave(folderId, api(`/api/folders/${encodeURIComponent(folderId)}/ground-truth`, {
    method: "POST",
    body: JSON.stringify(body),
  }));
}

/** Set the ground-truth actual sequence of the given pages; returns the chart's
 * ground-truth pages. */
export function savePageSequences(
  folderId: string,
  pages: { pageNumber: number; sourcePageId?: string | null; pageSequence: string | null }[],
): Promise<PageGroundTruth[]> {
  return announceSave(folderId, api(`/api/folders/${encodeURIComponent(folderId)}/ground-truth/sequence`, {
    method: "PUT",
    body: JSON.stringify({ pages }),
  }));
}

/** A reviewer's encounter: a page range and its values. Not ground truth. */
export type EncounterReviewRow = {
  seq: number;
  startPage: number;
  endPage: number;
  pageType: string | null;
  encounterType: string | null;
  dosFrom: string | null;
  dosTo: string | null;
};

export type EncounterReview = {
  rows: EncounterReviewRow[];
  savedAt: string | null;
  savedBy: string | null;
};

export function getEncounterReview(folderId: string): Promise<EncounterReview> {
  return api(`/api/folders/${encodeURIComponent(folderId)}/encounter-review`);
}

/** Replace the chart's reviewed encounters. */
export function saveEncounterReview(
  folderId: string,
  rows: EncounterReviewRow[],
): Promise<EncounterReview> {
  return announceSave(folderId, api(`/api/folders/${encodeURIComponent(folderId)}/encounter-review`, {
    method: "PUT",
    body: JSON.stringify({ rows }),
  }));
}

/** The reviewer's chart-level ground truth: the member decision (Rejection Rules tab). */
export type ChartGroundTruth = {
  memberDecision?: "accept" | "reject" | null;
  memberDecisionReason?: string | null;
  savedAt?: string | null;
  savedBy?: string | null;
};

export function getChartGroundTruth(folderId: string): Promise<ChartGroundTruth> {
  return api(`/api/folders/${encodeURIComponent(folderId)}/chart-ground-truth`);
}

export function saveChartGroundTruth(folderId: string, body: ChartGroundTruth): Promise<ChartGroundTruth> {
  return announceSave(folderId, api(`/api/folders/${encodeURIComponent(folderId)}/chart-ground-truth`, {
    method: "PUT",
    body: JSON.stringify(body),
  }));
}

export function getFolderExtraction(
  folderId: string,
  pageFile: string,
): Promise<ExtractionReviewResponse> {
  const params = new URLSearchParams({ page: pageFile });
  return api(`/api/folders/${encodeURIComponent(folderId)}/extraction?${params}`);
}

/** Every page's extraction review in one request (once per chart, like imaging). */
export function getFolderExtractionPages(folderId: string): Promise<ExtractionPagesResponse> {
  return api(`/api/folders/${encodeURIComponent(folderId)}/extraction/pages`);
}

/** URL for History bulk imaging export (server-side stream; Landing uses client progress). */
export function imagingExportCsvUrl(opts?: {
  status?: OcrRunStatus | "ALL";
  q?: string;
}): string {
  const params = new URLSearchParams();
  if (opts?.status && opts.status !== "ALL") {
    params.set("status", opts.status);
  }
  const q = opts?.q?.trim();
  if (q) params.set("q", q);
  const qs = params.toString();
  return qs ? `/api/imaging/export.csv?${qs}` : "/api/imaging/export.csv";
}

// Bumped by retryPageImages so every page image URL changes and the browser asks again
// instead of reusing the failed response.
let imageAttempt = 0;

export function pageImageUrl(
  folderId: string,
  pageNumber: number,
  opts?: { thumb?: boolean; corrected?: boolean },
): string {
  const base = `/api/folders/${encodeURIComponent(folderId)}/pages/${pageNumber}/image`;
  const params = new URLSearchParams();
  if (opts?.thumb) params.set("thumb", "1");
  if (opts?.corrected) params.set("corrected", "1");
  if (imageAttempt > 0) params.set("attempt", String(imageAttempt));
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}

/** Ask the backend to try Azure Blob again, then load every page image afresh. */
export async function retryPageImages(): Promise<string> {
  imageAttempt += 1;
  try {
    const res = await api<{ blob: string }>("/api/blob/retry", { method: "POST" });
    return res.blob;
  } catch {
    return "";
  }
}

/** UNVALIDATED: matched on PDF ID + Page Number with no field to compare --
 * not evidence the fields agree. EXCLUDED: both sides call the page Blank, or both
 * Junk -- matched, not evaluated. */
export type ManualReviewStatus = "CORRECT" | "ERROR" | "MISSING" | "EXTRA" | "UNVALIDATED" | "EXCLUDED";

export type ManualReviewRow = {
  pdfId: string;
  pageNumber: string;
  /** Field -> the value, or "GT: … | Algo: …" when the two differ. */
  values: Record<string, string>;
  mismatched: string[];
  /** Page Type a Partial match (the Accuracy View's 0.5): counted as a mismatch, shown "!". */
  partial?: string[];
  status: ManualReviewStatus;
  reason: string;
  /** The pipeline value's confidence per field, whole percent (2026-11-25); absent: none. */
  confidences?: Record<string, number>;
};

export type ManualReviewResult = {
  groundCount: number;
  systemCount: number;
  correctCount: number;
  errorCount: number;
  missingCount: number;
  extraCount: number;
  unvalidatedCount: number;
  /** Blank/Blank + Junk/Junk pages: matched, not evaluated. */
  excludedCount?: number;
  /** CORRECT + ERROR + UNVALIDATED + EXCLUDED. Set once the comparison is done. */
  matchedCount?: number;
  /** Matched minus EXCLUDED, and CORRECT / that. Set once the comparison is done. */
  evaluatedCount?: number;
  evaluatedAccuracyRate?: number | null;
  /** Distinct PDF IDs. Set once the comparison is done. */
  groundCharts?: number;
  systemCharts?: number;
  chartsCompared?: number;
  /** Matched records that disagreed on each field, most first. Set once done. */
  fieldErrors?: { field: string; count: number; percentage: number }[];
  /** Names this finished comparison for the downloads, which then build from it
   * instead of comparing again. Absent while streaming or after a Stop. */
  reportId?: string;
  /** The fields compared this run, in report order. */
  fields: string[];
  exemptedColumns: { column: string; reason: string }[];
  /** percentage is null where the summary says N/A (nothing compared) or "-" (chart counts). */
  summary: { metric: string; count: number; percentage: number | null }[];
  rows: ManualReviewRow[];
  /** Chart -> its last pipeline run (ISO); null when never run. Streamed compare only. */
  lastRun?: Record<string, string | null>;
};

/** Up to three sources. QA Ground Truth is an upload (absent when null). Client ground
 * truth (``ground``) and the pipeline output (``system``) are each an uploaded sheet, the
 * database, or left out ("none"). Database ground truth follows the user menu's
 * manual-edits choice and covers the QA file's PDF IDs (else the system file's; every
 * chart with ground truth when neither is uploaded). Database pipeline output covers the
 * ground truth's PDF IDs. Any two sources are enough. */
export type ManualReviewInput = {
  qa: File | null;
  ground: File | null;
  groundSource: "upload" | "db" | "none";
  system: File | null;
  systemSource: "db" | "upload" | "none";
};

/** qa_client / qa_pipeline / client_pipeline, and ``all`` (every pair agrees) with three sources. */
export type ManualReviewComparisonKey = "qa_client" | "qa_pipeline" | "client_pipeline" | "all";

/** What a comparison is between: its sources' names, and the prefixes its differing
 * cells carry ("GT: a | Algo: b" for a pair, "QA: a | Client: b | Pipeline: c" for all 3). */
export type ManualReviewComparisonMeta = {
  key: ManualReviewComparisonKey;
  label: string;
  sides: string[];
  shortSides: string[];
  tokens: string[];
};

export type ManualReviewComparison = ManualReviewResult & ManualReviewComparisonMeta;

/** Every comparison of one run, in display order; one reportId builds the downloads. */
export type ManualReviewBundle = {
  order: ManualReviewComparisonKey[];
  comparisons: Partial<Record<ManualReviewComparisonKey, ManualReviewComparison>>;
  reportId?: string;
  lastRun: Record<string, string | null>;
};

export type ManualReviewColumns = {
  required: { column: string; aliases: string[] }[];
  compared: { column: string; aliases: string[] }[];
  exempt: string[];
};

function manualReviewForm({ qa, ground, groundSource, system, systemSource }: ManualReviewInput): FormData {
  const form = new FormData();
  if (qa) form.append("qa_file", qa);
  form.append("ground_source", groundSource);
  if (groundSource === "upload" && ground) form.append("ground_file", ground);
  if (groundSource === "db") form.append("ground_truth", readGroundTruthSource());
  form.append("system_source", systemSource);
  if (systemSource === "upload" && system) form.append("system_file", system);
  return form;
}

export function getManualReviewColumns(): Promise<ManualReviewColumns> {
  return api("/api/excel-compare/columns");
}

/** FastAPI's {"detail": "..."} as plain text. */
async function errorText(res: Response): Promise<string> {
  const body = await res.text().catch(() => "");
  try {
    const detail = (JSON.parse(body) as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
  } catch {
    // not JSON
  }
  return body || `${res.status} ${res.statusText}`;
}

/** Multipart, so not api(): that helper sends JSON. */
export async function compareManualReview(input: ManualReviewInput): Promise<ManualReviewResult> {
  const res = await fetch("/api/excel-compare", {
    method: "POST", body: manualReviewForm(input), headers: deploymentHeaders(),
  });
  if (!res.ok) throw new Error(await errorText(res));
  return res.json() as Promise<ManualReviewResult>;
}

type ManualReviewCounts = Pick<
  ManualReviewResult,
  "groundCount" | "systemCount" | "correctCount" | "errorCount" | "missingCount" | "extraCount" | "unvalidatedCount"
>;

type ManualReviewTotals = Pick<
  ManualReviewResult,
  "matchedCount" | "groundCharts" | "systemCharts" | "chartsCompared" | "fieldErrors" | "reportId"
>;

type ManualReviewDone = { summary: ManualReviewResult["summary"] } & ManualReviewCounts & ManualReviewTotals;

/** The two-source stream (no QA file, Client and Pipeline both given), or, with a QA
 * file or a source left out, the same events carrying ``comparisons``. */
export type ManualReviewEvent =
  | ({ type: "start"; charts: number; comparisons?: undefined } & Pick<ManualReviewResult, "fields" | "exemptedColumns">)
  | ({ type: "chart"; pdfId: string; lastRunAt: string | null; rows: ManualReviewRow[]; comparisons?: undefined } &
      ManualReviewCounts)
  | ({ type: "done"; comparisons?: undefined } & ManualReviewDone)
  | {
      type: "start";
      charts: number;
      sources: string[];
      comparisons: (ManualReviewComparisonMeta & Pick<ManualReviewResult, "fields" | "exemptedColumns">)[];
    }
  | {
      type: "chart";
      pdfId: string;
      lastRunAt: string | null;
      comparisons: Partial<Record<ManualReviewComparisonKey, { rows: ManualReviewRow[] } & ManualReviewCounts>>;
    }
  | {
      type: "done";
      reportId: string;
      comparisons: Partial<Record<ManualReviewComparisonKey, Omit<ManualReviewDone, "reportId">>>;
    }
  | { type: "error"; pdfId: string; detail: string }
  /** 2026-11-25 (user): a chart that could not be compared; the others go on. */
  | { type: "skipped"; pdfId: string; detail: string };

/** The comparison one chart at a time (NDJSON), handed to ``onEvent`` as each
 * line arrives. Input errors reject before any event. */
export async function streamManualReview(
  input: ManualReviewInput,
  onEvent: (event: ManualReviewEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch("/api/excel-compare/stream", {
    method: "POST",
    body: manualReviewForm(input),
    headers: deploymentHeaders(),
    signal,
  });
  if (!res.ok || !res.body) throw new Error(await errorText(res));
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffered = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (value) buffered += value;
    const lines = buffered.split("\n");
    buffered = done ? "" : (lines.pop() ?? "");
    for (const line of lines) {
      if (line.trim()) onEvent(JSON.parse(line) as ManualReviewEvent);
    }
    if (done) return;
  }
}

/** ``reportId`` (the comparison on screen) builds the file without comparing again;
 * the inputs are sent too, for when the backend no longer has that comparison. */
function downloadForm(input: ManualReviewInput, reportId?: string): FormData {
  const form = manualReviewForm(input);
  if (reportId) form.append("report_id", reportId);
  return form;
}

export async function downloadManualReviewReport(input: ManualReviewInput, reportId?: string): Promise<Blob> {
  const res = await fetch("/api/excel-compare/report", {
    method: "POST",
    body: downloadForm(input, reportId),
    headers: deploymentHeaders(),
  });
  if (!res.ok) throw new Error(await errorText(res));
  return res.blob();
}

/** The printable Master Summary (PDF) of the same comparison. */
export async function downloadManualReviewSummary(input: ManualReviewInput, reportId?: string): Promise<Blob> {
  const res = await fetch("/api/excel-compare/summary", {
    method: "POST",
    body: downloadForm(input, reportId),
    headers: deploymentHeaders(),
  });
  if (!res.ok) throw new Error(await errorText(res));
  return res.blob();
}

/** Tables as an .xlsx, one sheet each (2026-11-19, user: the Accuracy download, Pages + Charts). */
export async function downloadXlsx(
  // outline (2026-12-14, Confidence Report): each row's Excel group level, 1 = grouped under the row above, collapsed.
  sheets: { name: string; header: string[]; rows: (string | number)[][]; outline?: number[]; header_colors?: string[]; body_colors?: string[] }[],
  options: { signal?: AbortSignal; onProgress?: (received: number, total: number | null) => void } = {},
): Promise<Blob> {
  const res = await fetch("/api/accuracy/xlsx", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...deploymentHeaders() },
    body: JSON.stringify({ sheets }),
    signal: options.signal,
  });
  if (!res.ok) throw new Error(await errorText(res));
  // 2026-11-29 (user): the file streams in; report what has arrived against its Content-Length.
  const type = res.headers.get("Content-Type") ?? "application/octet-stream";
  const length = Number(res.headers.get("Content-Length"));
  const total = Number.isFinite(length) && length > 0 ? length : null;
  if (!res.body) return res.blob();
  const reader = res.body.getReader();
  const parts: BlobPart[] = [];
  let received = 0;
  options.onProgress?.(0, total);
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    received += value.byteLength;
    options.onProgress?.(received, total);
  }
  return new Blob(parts, { type });
}

/** A chart marked Reviewed: its ground truth is frozen until an admin clears the mark. */
export type ChartReview = {
  reviewed: boolean;
  reviewedBy?: string | null;
  reviewedById?: number | null;
  reviewedAt?: string | null;
};

export function getChartReview(folderId: string): Promise<ChartReview> {
  return api(`/api/folders/${encodeURIComponent(folderId)}/review`);
}

/** Mark the chart Reviewed (reviewers, admins) or clear the mark (admins, or whoever
 * marked it). */
export function setChartReview(folderId: string, reviewed: boolean): Promise<ChartReview> {
  return api(`/api/folders/${encodeURIComponent(folderId)}/review`, {
    method: "PUT",
    body: JSON.stringify({ reviewed }),
  });
}

/** One ground-truth save (or a chart marked Reviewed: pageNumber null). ``fields`` are the
 * page_ground_truth columns the save changed. */
export type ReviewLogEntry = {
  chartName: string;
  pageNumber: number | null;
  at: string;
  user: string | null;
  /** edit: a page save. The rest are chart-level (pageNumber null): Reviewed marked or
   * cleared, the member decision, the encounters. */
  action: "edit" | "reviewed" | "review_cleared" | "member_decision" | "encounters";
  fields: { field: string; before: string | null; after: string | null }[];
};

export type ReviewLogResponse = {
  items: ReviewLogEntry[];
  total: number;
  /** Admins asking for everyone's log: the users to pick from. */
  users: { id: number; name: string }[];
};

/** The signed-in user's review log; admins may ask for one user's or everyone's. */
export function getReviewLog(opts: { userId?: number | null; allUsers?: boolean; limit?: number; offset?: number } = {}): Promise<ReviewLogResponse> {
  const q = new URLSearchParams();
  if (opts.userId != null) q.set("user_id", String(opts.userId));
  if (opts.allUsers) q.set("all_users", "true");
  q.set("limit", String(opts.limit ?? 500));
  if (opts.offset) q.set("offset", String(opts.offset));
  return api(`/api/review-log?${q.toString()}`);
}


/** Admins (2026-12-20): chart_llm_cost, one row per chart's last run (cost by type as `<type>_cost`). */
export type LlmCostResponse = {
  types: string[];
  items: Record<string, string | number | string[] | null>[];
  missing_table?: boolean;
  docintel_per_page?: number;
  pages_per_chart?: number;
};

export function getLlmCost(): Promise<LlmCostResponse> {
  return api(`/api/llm-cost`);
}


/** Admins (2026-12-16): every chart tag, its chart count and whether it is archived. */
export type AdminTag = { tag: string; charts: number; archived: boolean };

export function getAdminTags(): Promise<{ tags: AdminTag[] }> {
  return api("/api/admin/tags");
}

/** Archive a tag (its charts are hidden) or bring it back. */
export function setTagArchived(tag: string, archived: boolean): Promise<{ archived: string[] }> {
  return api("/api/admin/tags/archive", { method: "PUT", body: JSON.stringify({ tag, archived }) });
}
