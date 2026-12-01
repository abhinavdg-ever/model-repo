"""Strict word rules: is this page an ID card or a US health insurance card?

The blank / junk rule R3 (method.decide; both passes since 2026-11-01, user): on a page the page-tag
model calls printed or visual, a card found here is Junk / Cards. Near misses (card words
with form / letter / clinical words) are not junk; the ladder goes on. The rules are the user's
card_rules.py of 2026-11-03 (the 2026-10-31 visit-heading exclusions are gone).

A page is a card only when words from two different card groups are on it, and no
form / letter words are on it. A name is needed (a label, or the name kv_extract found on the
page) unless the card words alone are strong evidence (STRONG_*: the back of a card has no name);
section headers do not block a card (2026-11-10, user). 2026-11-05 (user): clinical is the section headers alone (no
clinical word list), and the answer is binary -- a card or not (no strong / medium).
A card photocopied on an A4 sheet still
counts: the rules read the words, not the page size. When unsure the answer is no.
2026-11-05 (user), against false positives: the word "card" must be on it, at most 150 words, its text over at most 75% of the page (2026-11-07; was half). The section
header check (2026-11-05) was removed on 2026-11-10 (user).

    detect(text) -> CardResult(is_card, card_type, matched, blocked_by, words)

card_type: insurance, medicare, drivers_license, state_id, drivers_license_or_id
           (back of a licence or ID), ssn_card, passport, green_card, military_id
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Longest page a card can be (2026-11-05, user: 150, was 300).
MAX_WORDS = 150
# 2026-11-05 (user), to cut false positives -- a card also needs all of:
#   the word "card" on the page, and a name on it (a name label: Name, Cardholder, LN / FN, or
#   the name kv_extract found) -- waived on strong evidence (2026-11-10, user, below);
#   its text over at most 75% of the page (the box round every OCR word, share of the page;
#   2026-11-07, user: was half).
NAME_WORD = re.compile(r"\bname\b|\bcard\s*holder\b|\bLN\b|\bFN\b", re.I)
MAX_TEXT_AREA = 0.75
# Enough evidence to need no name (2026-11-10, user: a card's back carries none): this many
# insurance card groups (the "Document: ID" stamp counts as one), or this many back-of-card
# lines, or a Medicare / SSN / passport / green card / military ID found by its own lines.
STRONG_GROUPS = 3
STRONG_BACK_LINES = 3
# Form phrases that block strong card evidence (2026-11-28, user): one is enough.
STRONG_FORM_HITS = 1
def _rx(*patterns: str) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns]


# ---------------------------------------------------------------------------
# Insurance card groups. Each group counts once, however many of its words match.
# ---------------------------------------------------------------------------
# Insurance card words (2026-12-01, user: canon only, English and Spanish in the same groups):
# resources/canon/card_words_canon.json -- per group its "terms" (literal, whole words) and its
# "patterns" (regexes), all matched on the folded text (accents and case ignored).


def fold(text: str) -> str:
    """Lower case, accents off ("Núm. Contrato" -> "num. contrato"); same length as far as it can."""
    import unicodedata

    return "".join(ch for ch in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(ch)).lower()


def _term_rx(term: str) -> re.Pattern:
    """A literal term as a whole-word regex on folded text: spaces match any spacing, '.' is optional."""
    words = [re.escape(w).replace(r"\.", r"\.?") for w in fold(term).split()]
    return re.compile(r"(?<![a-z0-9])" + r"\s*".join(words) + r"(?![a-z0-9])")


def _build_card_words(raw: dict) -> dict:
    groups = {}
    for name, entry in (raw.get("groups") or {}).items():
        pats = [_term_rx(t) for t in entry.get("terms") or () if str(t).strip()]
        pats += [re.compile(p, re.I) for p in entry.get("patterns") or ()]
        groups[name] = pats
    card_terms = (raw.get("card_word") or {}).get("terms") or ["card", "cards"]
    spec = raw.get("card_specific") or {}
    copay = spec.get("copay_table") or {}
    words = sorted((fold(w) for w in copay.get("service_words") or () if str(w).strip()), key=len, reverse=True)
    copay_rx = re.compile(
        r"(?<![a-z0-9])(?:" + "|".join(r"\s*".join(re.escape(p) for p in w.split()) for w in words)
        + r")(?![a-z0-9])[^\n$]{0,24}\$\s*\d") if words else None
    specific = {name: [re.compile(p, re.I) for p in pats] for name, pats in (spec.get("patterns") or {}).items()}
    return {"groups": groups, "card_word": [_term_rx(t) for t in card_terms],
            "logic": str(raw.get("card_logic") or "v1").strip().lower(),
            "copay_rx": copay_rx, "copay_min": int(copay.get("min_lines", 3)), "specific": specific,
            "counts_as": {k: v for k, v in (spec.get("counts_as") or {}).items() if k != "note"},
            "shape": {k: v for k, v in (raw.get("card_shape") or {}).items() if k != "note"}}


def _card_canon():
    from modules.canon_store import CANON_DIR, CanonFile

    global _CARD_CANON
    if _CARD_CANON is None:
        _CARD_CANON = CanonFile(CANON_DIR / "card_words_canon.json", _build_card_words)
    return _CARD_CANON.get()


_CARD_CANON = None


def insurance_groups() -> dict[str, list[re.Pattern]]:
    return _card_canon()["groups"]


def card_logic() -> str:
    """canon card_logic (2026-12-01, user): v1 | shadow | v2."""
    value = _card_canon()["logic"]
    return value if value in ("v1", "shadow", "v2") else "v1"


def card_specific(text: str) -> list[str]:
    """The card-specific kinds on the page (2026-12-01, user, step 2): a copay table (3+ service lines
    with a $ amount), a Medicare number, an RxBIN, RxPCN / RxGrp, a member ID with a letter prefix, a
    plan type, a Puerto Rico payer. Names only."""
    canon = _card_canon()
    folded = fold(text)
    found = []
    if canon["copay_rx"] is not None and len(canon["copay_rx"].findall(folded)) >= canon["copay_min"]:
        found.append("copay table")
    found += [name for name, pats in canon["specific"].items() if any(p.search(folded) for p in pats)]
    return found


def card_word(text: str) -> bool:
    folded = fold(text)
    return any(p.search(folded) for p in _card_canon()["card_word"])


# Red, white and blue Medicare card: its own words are enough with one more group.
MEDICARE_GROUP = _rx(
    r"medicare\s*health\s*insurance",
    r"\bmedicare\s*number\b",
    r"\bentitled\s*to\b",
    r"hospital\s*\(?\s*part\s*a",
    r"medical\s*\(?\s*part\s*b",
)

# ---------------------------------------------------------------------------
# Driver licence / state ID.
# ---------------------------------------------------------------------------
LICENSE_TITLE = _rx(
    r"driver'?s?\s*licen[cs]e",
    r"commercial\s*driver",
    r"(?:learner|instruction)'?s?\s*permit",
)
STATE_ID_TITLE = _rx(r"identification\s*card", r"real\s*id\b")
# Fields printed on a licence. Vitals pages share some (height, weight), so fields
# never decide a page alone: they need a title or a back-of-card line.
LICENSE_FIELDS: dict[str, re.Pattern] = {
    "dln": re.compile(r"\bdln\b|\bdl\s*#|\bdl\s*no\b|\blic(?:ense)?\s*#", re.I),
    "class": re.compile(r"\bclass\s*:?\s*(?:[a-z]\b|\S{0,3}\s*-\s*operator)", re.I),
    "endorsements": re.compile(r"\bendorsements?\b|\bend\s*:?\s*none\b", re.I),
    "restrictions": re.compile(r"\brestrictions?\b|\brestr?\s*:?\s*none\b", re.I),
    "exp": re.compile(r"\bexp(?:ires)?\b", re.I),
    "iss": re.compile(r"\biss(?:ued)?\b", re.I),
    "hgt": re.compile(r"\bhgt\b|\bheight\b", re.I),
    "wgt": re.compile(r"\bwgt\b|\bweight\b", re.I),
    "eyes": re.compile(r"\beyes\b", re.I),
    "sex": re.compile(r"\bsex\b", re.I),
    "donor": re.compile(r"\bdonor\b", re.I),
    "dd": re.compile(r"\bdd\s*:?\s*\d{5,}", re.I),
    "corrective lenses": re.compile(r"corrective\s*lens", re.I),
}
LICENSE_BACK = _rx(
    r"for\s*identification\s*purposes\s*only",
    r"change\s*of\s*address\s*within",
    r"this\s*identification\s*card\s*is\s*not",
    r"is\s*not\s*a\s*(?:driver'?s?\s*)?licen[cs]e",
    r"this\s*card\s*is\s*provided\s*for",
    r"class\s*\S{0,3}\s*-?\s*operator",
)

# ---------------------------------------------------------------------------
# Other IDs: one strong line each.
# ---------------------------------------------------------------------------
OTHER_ID: dict[str, list[re.Pattern]] = {
    "ssn_card": _rx(r"this\s*number\s*has\s*been\s*established\s*for"),
    # A UHC card can say "PASSPORT" (its network), so a passport needs its own lines.
    "passport": _rx(r"p<usa", r"passport\s*(?:no|number)\b.{0,200}\bnationality\b"),
    "green_card": _rx(r"permanent\s*resident\s*card", r"\buscis\s*#"),
    "military_id": _rx(
        r"uniformed\s*services\s*(?:id|identification)",
        r"veteran\s*health\s*identification\s*card",
        r"department\s*of\s*defense\s*(?:id|identification)",
    ),
}

# EHR stamp seen on scanned card pages ("Document: ID"). Adds a group, never decides alone.
DOCUMENT_STAMP = re.compile(
    r"\bdocument\s*:\s*(?:id|identification|insurance(?:\s*card)?|ins\s*card|driver'?s?\s*licen[cs]e)\b", re.I
)

# ---------------------------------------------------------------------------
# Words that mean the page is a form, letter or clinical note, not a card.
# ---------------------------------------------------------------------------
BLOCKERS: dict[str, list[re.Pattern]] = {
    "form": _rx(
        r"_{4,}",
        r"[☐□]",
        r"please\s*(?:complete|print|fill|list|check)",
        r"relationship\s*to\s*(?:patient|insured|subscriber)",
        r"emergency\s*contact",
        r"\bemployer\b",
        r"\binsured'?s?\s*name\b",
        r"\bpolicy\s*holder'?s?\s*name\b",
        r"(?:patient|insured|guarantor|responsible\s*party)'?s?\s*signature",
        r"signature\s*of\s*(?:patient|insured|guarantor|parent)",
        r"\bsign\s*here\b",
        r"\bdate\s*signed\b",
        r"\bmarital\s*status\b",
        r"\bpatient\s*registration\b",
        r"\bi\s*(?:hereby\s*)?(?:authorize|consent|agree|acknowledge)\b",
    ),
    "letter / statement": _rx(
        r"\bdear\b",
        r"\bsincerely\b",
        r"explanation\s*of\s*benefits",
        r"this\s*is\s*not\s*a\s*bill",
        r"\bclaim\s*(?:number|#)\b",
        r"amount\s*billed",
        r"patient\s*responsibility",
        r"\bdates?\s*of\s*service\b",
        r"\brecords?\s*request",
        r"\brequest(?:or|ed)\b",
        r"send\s*(?:the\s*)?records",
        r"\bprior\s*authorization\s*(?:request|form)",
        r"\bfax\s*(?:cover|number|#)",
    ),
}


@dataclass
class CardResult:
    is_card: bool
    card_type: str = ""
    matched: list[str] = field(default_factory=list)
    blocked_by: list[str] = field(default_factory=list)
    words: int = 0
    # Strong card evidence (a licence, 3+ insurance groups, a card back, a Medicare / other ID, a
    # barcode with card words): method.decide decides such a card before the keeps (2026-11-21).
    strong: bool = False
    # 2026-12-01 (user, near-miss report): what the rule saw, in names and numbers only -- never
    # page text. {"groups", "n_groups", "kind", "strong", "gates", "card_word", "name", "barcode",
    # "stamp", "back_lines", "words", "text_area_pct"}; empty when no card word of any kind is on it.
    profile: dict = field(default_factory=dict)


# Gate / blocker codes of the profile (2026-12-01): the blocked_by entries by their start.
GATE_CODES = (("form:", "form_words"), ("letter / statement:", "letter_words"), ("too long", "too_long"),
              ("no word 'card'", "no_card_word"), ("no name", "no_name"), ("text over", "text_area"))


def _gate_codes(blocked: list[str]) -> list[str]:
    return [code for entry in blocked for start, code in GATE_CODES if entry.startswith(start)]


def _hits(patterns: list[re.Pattern], text: str) -> list[str]:
    out: list[str] = []
    for p in patterns:
        m = p.search(text)
        if m:
            out.append(" ".join(m.group(0).split())[:40])
    return out


def word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]{2,}", text or ""))


# A licence or state ID prints neither the word "card" nor a "Name" label (its fields are
# numbered), so on a visual page its title + two licence fields decide alone (2026-11-07, user:
# visual + driver's licence is junk). Form and letter words still block it.
LICENSE_KINDS = ("drivers_license", "state_id", "drivers_license_or_id")


LICENSE_BACK_FIELDS = frozenset({"class", "endorsements", "restrictions", "corrective lenses", "donor", "dln"})
LICENSE_BACK_MIN = 3


MAX_CARDS_PER_PAGE = 4


def cards_on_page(text: str, kind: str, n_ins: int, back_lines: int) -> int:
    """How many cards the page holds (1-4), for the per-card word limit: each licence / ID
    title printed on it, plus an insurance card (its front groups, its back lines)."""
    titles = sum(len(list(p.finditer(text))) for p in LICENSE_TITLE + STATE_ID_TITLE)
    insurance = (1 if n_ins >= 2 else 0) + (1 if back_lines >= 3 else 0)
    found = titles + insurance or (1 if kind else 0)
    return max(1, min(MAX_CARDS_PER_PAGE, found))


def detect(text: str, *, max_words: int = MAX_WORDS, headings: tuple[str, ...] = (),
           text_area: float | None = None, visual: bool = False, name_found: bool = False,
           barcode: str | None = None, specific: bool = False) -> CardResult:
    """``headings``: the page's section headers (stage 6; no longer read, kept for callers);
    ``text_area``: the share of the page
    the text covers (None = not measured, the rule is then off); ``visual``: the page-tag model
    calls the page visual (a licence / state ID then needs only its own words)."""
    text = text or ""
    words = word_count(text)
    stamp = DOCUMENT_STAMP.search(text)

    # Card words, by kind.
    folded = fold(text)
    ins = {name: _hits(pats, folded) for name, pats in insurance_groups().items()}
    ins = {name: h for name, h in ins.items() if h}
    spec = card_specific(text)
    if specific:
        # v2 (2026-12-01, user): each card-specific kind is one more card group.
        # A kind that belongs to a group fills that group when it is missing -- never a second count.
        counts_as = _card_canon()["counts_as"]
        for kind_ in spec:
            group = counts_as.get(kind_)
            if group:
                ins.setdefault(group, [kind_])
            else:
                ins[f"card-specific: {kind_}"] = [kind_]
    medicare = _hits(MEDICARE_GROUP, text)
    lic_title = _hits(LICENSE_TITLE, text)
    id_title = _hits(STATE_ID_TITLE, text)
    fields = [name for name, p in LICENSE_FIELDS.items() if p.search(text)]
    back = _hits(LICENSE_BACK, text)
    other = {name: _hits(pats, text) for name, pats in OTHER_ID.items()}
    other = {name: h for name, h in other.items() if h}

    candidates: list[tuple[str, list[str]]] = []  # (type, matched)

    # Insurance: two groups, or three back-of-card lines (the back has little else).
    n_ins = len(ins) + (1 if stamp else 0)
    back_lines = len(ins.get("card back", []))
    if n_ins >= 2 or back_lines >= 3:
        candidates.append(("insurance", [f"{g}: {', '.join(h)}" for g, h in ins.items()]))

    # Medicare card: two of its own lines, or one plus an insurance group.
    if len(medicare) >= 2 or (medicare and n_ins >= 1):
        candidates.append(("medicare", [f"medicare: {', '.join(medicare)}"]))

    # Licence / state ID: a title or a back-of-card line, plus licence fields.
    # The back of an ID can be mostly sentences: a title and two back lines are enough then.
    if (lic_title or id_title or back) and (len(fields) >= 2 or ((lic_title or id_title) and len(back) >= 2)):
        # The back of a state ID says it is "not a driver's license", so the ID title wins.
        if id_title or any("identification" in b.lower() for b in back):
            kind = "state_id"
        elif lic_title:
            kind = "drivers_license"
        else:
            kind = "drivers_license_or_id"
        matched = [f"title: {', '.join(lic_title + id_title)}"] if lic_title or id_title else []
        matched += [f"back: {', '.join(back)}"] if back else []
        matched.append(f"fields: {', '.join(fields)}")
        candidates.append((kind, matched))

    # The back of a licence (2026-11-19, user): Class / Restrictions / Endorsements / Corrective
    # Lenses / Donor / DLN with no title -- three of these are a licence's back on their own.
    back_fields = [f for f in fields if f in LICENSE_BACK_FIELDS]
    if not any(c[0] in LICENSE_KINDS for c in candidates) and len(back_fields) >= LICENSE_BACK_MIN:
        candidates.append(("drivers_license_or_id", [f"licence back fields: {', '.join(back_fields)}"]))

    # A barcode on the page (2026-11-19, user; PDF417 on licences, codes on card backs), read
    # from the image by the stage: with any card word or licence field it is a card.
    if barcode and (n_ins or fields or back or medicare) and not candidates:
        candidates.append(("insurance" if n_ins else "drivers_license_or_id",
                           [f"barcode: {barcode}"] + [f"{g}: {', '.join(h)}" for g, h in ins.items()]))
    elif barcode and candidates:
        candidates = [(k, m + [f"barcode: {barcode}"]) for k, m in candidates]

    for kind, h in other.items():
        candidates.append((kind, [f"{kind}: {', '.join(h)}"]))

    def profile(kind_: str, strong_: bool, gates: list[str]) -> dict:
        groups = sorted(ins) + (["stamp"] if stamp else [])
        any_word = bool(groups or spec or medicare or lic_title or id_title or fields or back or other)
        if not any_word:
            return {}
        return {
            "groups": groups, "n_groups": len(ins) + (1 if stamp else 0), "kind": kind_, "strong": strong_,
            "specific": spec,
            "gates": gates, "card_word": card_word(text), "name": bool(NAME_WORD.search(text)) or name_found,
            "barcode": bool(barcode), "stamp": bool(stamp), "back_lines": len(ins.get("card back", [])),
            "medicare_lines": len(medicare), "licence_fields": len(fields), "words": words,
            "text_area_pct": None if text_area is None else round(100 * float(text_area), 1),
        }

    if not candidates:
        return CardResult(False, words=words, profile=profile("", False, ["under_2_groups"]))

    kind, matched = max(candidates, key=lambda c: len(c[1]))
    if stamp:
        matched = matched + [f"stamp: {stamp.group(0)}"]

    # Strong evidence (2026-11-10 / 11-19, user) needs neither a name nor the word "card": three
    # insurance groups ("UCard", RxBIN / RxPCN, Member ID, Group, Payer ID), three back-of-card
    # lines, a Medicare / other ID card, a licence (it prints neither), or a barcode with card words.
    strong = (n_ins >= STRONG_GROUPS or back_lines >= STRONG_BACK_LINES
              or kind == "medicare" or kind in OTHER_ID or kind in LICENSE_KINDS or bool(barcode))
    hits = {name: h for name, pats in BLOCKERS.items() if (h := _hits(pats, text))}
    if strong:
        # 2026-11-28 (user: strengthen the card logic): a card's back prints claims addresses,
        # "Prior Authorization ... requested", "Referral ... Required" -- letter / statement words
        # do not block strong card evidence. Form words (Emergency Contact, Relationship to
        # Insured, Please complete ...) still do.
        hits = {name: h for name, h in hits.items() if name == "form" and len(h) >= STRONG_FORM_HITS}
    blocked = [f"{name}: {', '.join(h)}" for name, h in hits.items()]
    if visual and kind in LICENSE_KINDS:
        return CardResult(not blocked, kind, matched, blocked, words, strong=True,
                          profile=profile(kind, True, _gate_codes(blocked)))
    # 2026-11-21 (user): a page of several cards (two licences and an insurance card's front and
    # back) -- the word limit is per card.
    cards = cards_on_page(text, kind, n_ins, back_lines)
    if words > max_words * cards:
        blocked.append(f"too long: {words} words" + (f" for {cards} cards" if cards > 1 else ""))
    if not strong and not card_word(text):
        blocked.append("no word 'card'")
    # A name must be on it (2026-11-05, user): a name label, or the member name kv_extract found
    # on the page -- unless the card words alone are strong evidence (2026-11-10, user).
    if not strong and not NAME_WORD.search(text) and not name_found:
        blocked.append("no name on it")
    # No section-header check (removed 2026-11-10, user: a card's own lines read as headers kept
    # blocking real cards; the form / letter words, the word count and the text area guard it).
    # 2026-11-21 (user): not on a visual page -- a card photographed to fill the page is still a
    # card; nor with strong evidence -- a card scanned into an EHR print measures the box round
    # every word, the running header and footer included, at 85%+ of the page.
    if text_area is not None and text_area > MAX_TEXT_AREA and not visual and not strong:
        blocked.append(f"text over {text_area:.0%} of the page (> {MAX_TEXT_AREA:.0%})")
    if blocked:
        return CardResult(False, kind, matched, blocked, words, strong=strong,
                          profile=profile(kind, strong, _gate_codes(blocked)))
    return CardResult(True, kind, matched, [], words, strong=strong, profile=profile(kind, strong, []))
