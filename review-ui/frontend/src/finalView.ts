import type { ImagingPageResult } from "./api";

/** A page as Final shows it (2026-12-09, user): member, encounter type and provider from its
 * imaging_final row. 2026-12-10 (user: "fallback at previous stage if they don't exist"): a page
 * with no imaging_final row keeps its own values (Extracted (LLM), else Extracted). Every other value
 * is the page's own (DOS, page type, codability and specialty already have their own final* fields). */
export function finalView(page: ImagingPageResult): ImagingPageResult {
  const has = page.hasFinal === true;
  if (!has) return page;
  return {
    ...page,
    memberName: has ? page.finalMemberName ?? null : null,
    memberDob: has ? page.finalMemberDob ?? null : null,
    memberId: has ? page.finalMemberId ?? null : null,
    encounterType: has ? page.finalEncounterType ?? null : null,
    providerName: has ? page.finalProviderName ?? null : null,
    providerCredentials: has ? page.finalProviderCredentials ?? null : null,
    providerSigners: has ? page.finalProviderSigners ?? null : null,
    providerSignature: has ? page.finalProviderSignature ?? null : null,
    providerSignatureConfidence: has ? page.finalProviderSignatureConfidence ?? null : null,
  };
}

/** The Page Details rows each Final (LLM) answer stands for (2026-12-12, overhaul). */
export const FINAL_LLM_ROWS: Record<string, string> = {
  page_type: "page_type", page_subtype: "page_type", codeable: "page_type",
  dos_from: "dos", dos_to: "dos",
  electronic_signature: "signature", provider_name: "signature", provider_credentials: "signature",
  name: "member", dob: "member",
  blank_junk: "blank_junk", visibility: "readability",
  // 2026-12-20 (user): the rotation LLM's turn.
  orientation: "rotation", mirrored: "rotation",
  // 2026-12-13 (user): a page the LLM made Main again takes the previous Main page's values on these too.
  specialty: "unjunked", encounter: "unjunked",
};

/** 2026-12-20 (user: "I just want the fields LLM was asked about the page in grey. not anything random"): the rows each
 * LLM question answers -- the only rows greyed. Codability, specialty, encounter type and mirrored are never asked. */
export const LLM_ASKED_ROWS: Record<string, string> = {
  page_type: "page_type", page_subtype: "page_type",
  dos_from: "dos", dos_to: "dos",
  electronic_signature: "signature", provider_name: "signature", provider_credentials: "signature",
  name: "member", dob: "member",
  blank_junk: "blank_junk", visibility: "readability", orientation: "rotation",
};

/** The questions the LLM answered on the page and Final (LLM) used; in Client only DOS and Blank / Junk (the answers
 * Client takes). */
export function llmUsed(page: ImagingPageResult, client = false): Set<string> {
  const used = page.finalLlm?.used ?? [];
  return new Set(client ? used.filter((kind) => kind === "dos" || kind === "blank_junk") : used);
}

/** A page as Final (LLM) shows it (2026-12-12, overhaul): its Final view with the LLM's answers on top;
 * a field the LLM did not answer keeps its Final value. */
export function finalLlmView(page: ImagingPageResult): ImagingPageResult {
  const base = finalView(page);
  const llm = page.finalLlm;
  if (!llm) return base;
  return {
    ...base,
    ...(llm.pageType ? { finalPageType: llm.pageType } : {}),
    ...(llm.codeable ? { finalCodeable: llm.codeable } : {}),
    ...(llm.blankOrJunk !== undefined ? { finalBlankOrJunk: llm.blankOrJunk } : {}),
    ...(llm.readable !== undefined ? { finalReadable: llm.readable } : {}),
    ...(llm.orientationAngle != null
      ? {
          orientationAngle: llm.orientationAngle,
          mirrored: llm.mirrored ?? false,
          measuredConfidences: {
            ...(base.measuredConfidences ?? {}),
            ...(llm.confidences?.rotation != null
              ? { orientation: llm.confidences.rotation, mirrored: llm.confidences.rotation } : {}),
          },
        }
      : {}),
    ...(llm.memberName !== undefined ? { memberName: llm.memberName ?? null, memberDob: llm.memberDob ?? null } : {}),
    ...(llm.memberMatch !== undefined ? { finalMemberMatch: llm.memberMatch ?? null } : {}),
    // 2026-12-15 (user): the LLM's list replaces Final's, empty too (two sent, one answered -> one).
    ...(llm.memberOtherNames !== undefined ? { memberOtherNames: llm.memberOtherNames } : {}),
    ...(llm.dosFrom !== undefined ? { finalDosFrom: llm.dosFrom, finalDosTo: llm.dosTo } : {}),
    ...(llm.specialty !== undefined ? { finalSpecialty: llm.specialty } : {}),
    ...(llm.encounterType !== undefined ? { encounterType: llm.encounterType ?? null } : {}),
    ...(llm.providerSignature !== undefined
      ? {
          providerSignature: llm.providerSignature,
          providerName: llm.providerName ?? null,
          providerCredentials: llm.providerCredentials ?? null,
          providerSigners: llm.providerName ? [{ name: llm.providerName, credentials: llm.providerCredentials ?? null }] : null,
        }
      : {}),
  };
}

/** The kinds sent to the LLM whose answer was not used (2026-12-12, user: lighter gray). */
export function finalLlmSent(page: ImagingPageResult): Set<string> {
  return new Set(page.finalLlm?.sent ?? []);
}

/** The Final (LLM) answer kinds a page holds ("page_type", "dos", "signature", "member"). */
export function finalLlmAnswered(page: ImagingPageResult): Set<string> {
  const llm = page.finalLlm;
  const out = new Set<string>();
  if (!llm) return out;
  if (llm.pageType) out.add("page_type");
  if (llm.dosFrom !== undefined) out.add("dos");
  if (llm.providerSignature !== undefined) out.add("signature");
  if (llm.memberMatch !== undefined) out.add("member");
  if (llm.blankOrJunk !== undefined) out.add("blank_junk");
  if (llm.readable !== undefined) out.add("readability");
  if (llm.orientationAngle != null) out.add("rotation");
  // 2026-12-20 (user: "why only speciality was sent?"): Final (LLM) always carries the page's specialty (a rule may set
  // it), so it counts as an LLM answer only when the LLM made a junk page Main again.
  if (llm.blankOrJunk !== undefined && (llm.specialty !== undefined || llm.encounterType !== undefined)) out.add("unjunked");
  return out;
}

/** 2026-12-16 (user): Client -- the page's Final (LLM) answers cut to DOS and Blank / Junk (and, when the LLM changed
 * the Blank / Junk verdict, the values that go with it), as services/final_source.py's client mode reads them. */
export function clientLlm(page: ImagingPageResult): ImagingPageResult {
  const llm = page.finalLlm;
  if (!llm) return page;
  const ownJunk = /^\s*yes/i.test(String(page.finalBlankOrJunk ?? page.blankOrJunk ?? ""));
  const changed = llm.blankOrJunk !== undefined && /^\s*yes/i.test(String(llm.blankOrJunk ?? "")) !== ownJunk;
  const kept: NonNullable<ImagingPageResult["finalLlm"]> = {};
  const keep = (key: keyof NonNullable<ImagingPageResult["finalLlm"]>) => {
    if (Object.prototype.hasOwnProperty.call(llm, key)) (kept as Record<string, unknown>)[key] = llm[key];
  };
  (["blankOrJunk", "dosFrom", "dosTo"] as const).forEach(keep);
  if (changed) (["pageType", "codeable", "specialty", "encounterType"] as const).forEach(keep);
  // 2026-12-20 (user: "in client mode for the ones where LLM output is used"): Client greys only the answers it used.
  const used = (llm.used ?? []).filter((kind) => kind === "dos" || kind === "blank_junk");
  return { ...page, finalLlm: { ...kept, ...(llm.used ? { used } : {}) } };
}

/** The page's last Blank / Junk word (2026-12-13, user: "Still not totally fixed on Blank Junk"): Final (LLM)'s
 * answer when the LLM gave one, else Final's, else the stage's. */
export function lastBlankOrJunk(page: ImagingPageResult | null | undefined): string {
  return String(page?.finalLlm?.blankOrJunk ?? page?.finalBlankOrJunk ?? page?.blankOrJunk ?? "");
}
