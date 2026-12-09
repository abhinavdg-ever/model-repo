import type { ImagingPageResult } from "./api";

/** A page as Final shows it (2026-12-09, user): member, encounter type and provider from its
 * imaging_final row only -- none on a page without one. Every other value is the page's own
 * (DOS, page type, codability and specialty already have their own final* fields). */
export function finalView(page: ImagingPageResult): ImagingPageResult {
  const has = page.hasFinal === true;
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
