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
  // 2026-12-13 (user): a page the LLM made Main again takes the previous Main page's values on these too.
  specialty: "unjunked", encounter: "unjunked",
};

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
  if (llm.specialty !== undefined || llm.encounterType !== undefined) out.add("unjunked");
  return out;
}

/** The page's last Blank / Junk word (2026-12-13, user: "Still not totally fixed on Blank Junk"): Final (LLM)'s
 * answer when the LLM gave one, else Final's, else the stage's. */
export function lastBlankOrJunk(page: ImagingPageResult | null | undefined): string {
  return String(page?.finalLlm?.blankOrJunk ?? page?.finalBlankOrJunk ?? page?.blankOrJunk ?? "");
}
