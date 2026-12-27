"""A page as Final shows it (review-ui/frontend/src/finalView.ts finalView)."""
from __future__ import annotations

_FINAL_FIELDS = {
    "memberName": "finalMemberName",
    "memberDob": "finalMemberDob",
    "memberId": "finalMemberId",
    "encounterType": "finalEncounterType",
    "providerName": "finalProviderName",
    "providerCredentials": "finalProviderCredentials",
    "providerSigners": "finalProviderSigners",
    "providerSignature": "finalProviderSignature",
    "providerSignatureConfidence": "finalProviderSignatureConfidence",
}


def final_view(page: dict) -> dict:
    """2026-12-09 (user): member, encounter type and provider from the page's imaging_final row.
    2026-12-10 (user): a page with no imaging_final row keeps its own values."""
    if page.get("hasFinal") is not True:
        return page
    update = {own: page.get(final) for own, final in _FINAL_FIELDS.items()}
    if all(page.get(own) == value for own, value in update.items()):
        return page  # already its Final view: the same page (score.py caches per page)
    return {**page, **update}
