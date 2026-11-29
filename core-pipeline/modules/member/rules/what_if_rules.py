from __future__ import annotations

import math

PAGE_VERIFIED = "Verified"
PAGE_WRONG_MEMBER = "Wrong_Member"
PAGE_NOT_VERIFIED = "Not_Verified"

ACCEPT = "Accept"
REJECT = "Reject"

SPLIT = "Split"

# The client's Member Verification workbook (2026-11-29, user; replaces the 2026-10-28 x2 buffer):
# wrong-member pages are tolerated up to 5 pages in a chart of 50 or more pages, or 10% of the pages
# (rounded up) in a smaller chart; one page more rejects. Only pages naming another person count.
MAX_WRONG_PAGES = 5
LARGE_CHART_PAGES = 50
WRONG_PAGE_RATIO = 0.10
# Split: the other member's pages all sit in the chart's first or last SPLIT_EDGE_PAGES pages.
SPLIT_EDGE_PAGES = 5


def page_status(*, verified: bool, wrong_member: bool) -> str:
    """Bucket one page from its verification result and name evidence."""
    if verified:
        return PAGE_VERIFIED
    if wrong_member:
        return PAGE_WRONG_MEMBER
    return PAGE_NOT_VERIFIED


def allowed_wrong_pages(total_pages: int) -> int:
    """Wrong-member pages a chart may have and still be processed: 5 (50+ pages), else 10% rounded up."""
    if total_pages >= LARGE_CHART_PAGES:
        return MAX_WRONG_PAGES
    return math.ceil(max(0, total_pages) * WRONG_PAGE_RATIO)


def reject_threshold(total_pages: int) -> int:
    """The wrong-member page count that rejects the chart (one more than allowed)."""
    return allowed_wrong_pages(total_pages) + 1


def count_wrong_member(page_statuses: list[str]) -> int:
    return sum(1 for status in page_statuses if status == PAGE_WRONG_MEMBER)


def at_edges(page_numbers: list[int], total_pages: int, edge: int = SPLIT_EDGE_PAGES) -> bool:
    """Every page number is in the chart's first ``edge`` or last ``edge`` pages."""
    return bool(page_numbers) and all(n <= edge or n > total_pages - edge for n in page_numbers)


def apply_what_if(page_statuses: list[str], total_pages: int,
                  wrong_page_numbers: list[int] | None = None) -> str:
    """The chart's decision (Accept / Reject / Split) from its page buckets.

    * no page checked, or no page names the requested member -> Reject;
    * wrong-member pages within the allowance -> Accept;
    * over it, every wrong-member page in the first or last 5 pages -> Split (the order goes to
      the splitting queue); otherwise Reject.
    """
    if not page_statuses:
        return REJECT
    total = total_pages if total_pages > 0 else len(page_statuses)
    if PAGE_VERIFIED not in page_statuses:
        return REJECT  # 2026-11-29 (user): no information for the requested member
    wrong = count_wrong_member(page_statuses)
    if wrong < reject_threshold(total):
        return ACCEPT
    if wrong_page_numbers is not None and at_edges(wrong_page_numbers, total):
        return SPLIT
    return REJECT
