"""v9: the trained model's classes, the evidence it reads, and the order it gives.

1. **Evidence** -- P(b directly follows a) from what the pages say. It never sees where a page was
   scanned.
2. **Gate** -- P(the document is out of order), from document-level signs. It picks the *move margin*:
   the extra cost of any link that is not the scan order's. Likely out of order -> the low margin.
3. **Solver** -- the cheapest order under evidence + margin, with unambiguous page-number links forced.
"""
from __future__ import annotations

import sys
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Optional, Sequence

import numpy as np

from .chart import Chart
from .content import date_trend, item_successors, page_contents
from .evidence import extra_matrix, feature_names, find_anchors, v1_jumps
from .facts import chart_facts
from .features import FEATURES, START, candidates, chart_features, pair_matrix
from .markers import dates_disagree, marker_anchors, marker_successors, page_markers
from .seam import SeamScorer, seam_for_pairs
from .solver import cost_matrix, decode_v3, path_cost

# Inputs that say where a page was scanned: left out of the evidence model.
SCAN_FEATURES = frozenset({"scan_delta", "abs_scan_delta", "is_scan_next", "is_scan_prev", "a_rel_pos", "b_rel_pos"})
EVIDENCE = tuple(f for f in FEATURES if f not in SCAN_FEATURES)
_EVIDENCE_IDX = [FEATURES.index(f) for f in EVIDENCE]


# --- the trained classes (the saved file holds these; see load_model) ----------------------


@dataclass
class V3Settings:
    """Saved with the model. A default here applies to a setting the saved model is older than."""

    version: str = "v3"
    groups: tuple[str, ...] = ()
    anchors: bool = False
    banner_anchors: bool = True
    window: int = 8  # scan neighbours each side that are candidates
    top_k: int = 10  # most similar text continuations that are candidates
    solver: str = "search"
    reverse_share: float = 1.0  # share of the margin paid by a link to the page scanned just before
    swaps: bool = False
    marker_anchor_kinds: tuple[str, ...] = ("of", "page", "bare")
    marker_anchor_min_run: int = 2
    anchor_date_guard: bool = False
    anchor_date_days: int = 1

    @property
    def feature_names(self) -> tuple[str, ...]:
        return EVIDENCE + feature_names(self.groups)


class EvidenceModel:
    active: list[int]  # the columns it was fitted on
    model: object  # HistGradientBoostingClassifier

    def predict(self, X: np.ndarray) -> np.ndarray:
        if len(X) == 0:
            return np.zeros(0)
        return self.model.predict_proba(X[:, self.active])[:, 1]


class GateModel:
    active: list[int]
    model: object

    def predict(self, X: np.ndarray) -> np.ndarray:
        return self.model.predict_proba(X[:, self.active])[:, 1]


@dataclass
class V7Model:
    evidence: EvidenceModel
    gate: Optional[GateModel]  # None: every document gets margin_high
    threshold: float
    margin_low: float
    margin_high: float
    settings: V3Settings
    features: tuple[str, ...] = ()
    report: dict = field(default_factory=dict)

    def gate_prob(self, x: np.ndarray) -> float:
        return 0.0 if self.gate is None else float(self.gate.predict(x.reshape(1, -1))[0])

    def margin_for(self, p: float) -> float:
        return self.margin_low if p >= self.threshold else self.margin_high


_SAVED_AS = {"seqlib": (), "seqlib.v3": (), "seqlib.v3.model": (V3Settings, EvidenceModel),
             "seqlib.v7": (), "seqlib.v7.model": (V7Model, GateModel)}
_load_lock = threading.Lock()


def load_model(path: Path) -> V7Model:
    """The trained v9. The file was saved by the research repo, so it names its classes
    ``seqlib.v7.model.V7Model`` and so on; while it loads, those names point at this module's classes."""
    import joblib

    with _load_lock:
        before = {name: sys.modules.get(name) for name in _SAVED_AS}
        try:
            for name, classes in _SAVED_AS.items():
                module = ModuleType(name)
                module.__path__ = []
                for cls in classes:
                    setattr(module, cls.__name__, cls)
                sys.modules[name] = module
            model = joblib.load(Path(path))
        finally:
            for name, module in before.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
    if not isinstance(model, V7Model):
        raise ValueError(f"{path} is not a v9 model")
    if tuple(model.features) != model.settings.feature_names:
        raise ValueError(f"{path} was trained on other features than this code reads")
    return model


# --- one chart's evidence ------------------------------------------------------------------


@dataclass
class ChartPairs:
    pages: list[int]  # page numbers in scan order
    pairs: list[tuple[int, int]]  # candidate links, as page numbers (START = -1)
    X: np.ndarray  # one evidence row per pair
    anchors: list[tuple[int, int]]  # forced links
    jumps: list[tuple[int, int]]  # links the frozen rules make against the scan order
    markers: dict  # page -> the page number it prints


def chart_pairs(chart: Chart, pages: Sequence[int], settings: V3Settings, seam: Optional[SeamScorer]) -> ChartPairs:
    cf = chart_features(chart, pages)
    numbers = [p.page_number for p in cf.pages]
    keep = set(numbers)
    texts = {p.page_number: p.inp.text for p in cf.pages}
    pairs = set(candidates(cf, settings.window, settings.top_k))

    facts = chart_facts(chart)
    facts.dos = {k: v for k, v in facts.dos.items() if k in keep}
    facts.banner = {k: v for k, v in facts.banner.items() if k in keep}
    facts.header_hash = {k: v for k, v in facts.header_hash.items() if k in keep}
    markers = page_markers(texts)
    contents = page_contents(texts)
    trend = date_trend(facts.dos, numbers)
    pairs |= set(marker_successors(markers)) | set(item_successors(contents))

    anchors: list[tuple[int, int]] = []
    if settings.anchors:
        printed = {p.page_number: p.printed for p in cf.pages if p.printed}
        numbered = marker_anchors(markers, settings.marker_anchor_kinds, settings.marker_anchor_min_run)
        anchors = find_anchors(printed, facts, settings.banner_anchors, markers=numbered)
        pairs |= set(anchors)  # a link the date guard drops stays a candidate
        if settings.anchor_date_guard:
            anchors = [(a, b) for a, b in anchors if not dates_disagree(facts.dos, a, b, settings.anchor_date_days)]

    jumps = v1_jumps(chart, numbers)
    pairs |= set(jumps)
    ordered = sorted(pairs)
    X = np.hstack([
        pair_matrix(cf, ordered)[:, _EVIDENCE_IDX],
        extra_matrix(ordered, facts, settings.groups, seam_for_pairs(seam, cf, ordered) if seam is not None else None,
                     set(jumps), markers=markers, contents=contents, trend=trend),
    ])
    return ChartPairs(numbers, ordered, X, anchors, jumps, markers)


# --- the gate ------------------------------------------------------------------------------

GATE_FEATURES = (
    "log_pages",
    "anchors",                # printed "n of m" / fax-counter links found
    "anchors_broken",         # ... that the scan order does not follow
    "anchors_broken_share",
    "scan_cost_per_link",     # mean -log P(evidence) along the scan order
    "gain_per_link",          # how much cheaper the best order (no margin) is than the scan order
    "moved_share",            # share of links the best order (no margin) changes
    "weak_scan_share",        # scan links the evidence gives P < 0.1
    "min_scan_p",
    "strong_alternatives",    # pages whose scan successor is weak (< 0.2) and another is strong (> 0.8)
    "strong_alternative_share",
    "date_back_jumps",        # scan neighbours whose own dates go back more than 30 days
    "banner_breaks",          # scan neighbours in one fax transmission whose counter does not step by 1
    "v1_jumps",               # links the frozen rules make against the scan order
    "marker_breaks",          # scan neighbours printing numbers in one style that do not step by 1
)


def gate_features(r: ChartPairs, edge: dict, anchors: list, settings: V3Settings, order0: Sequence[int]) -> np.ndarray:
    """Document-level signs that the scan order is wrong (GATE_FEATURES). ``edge`` / ``anchors``: the
    evidence and forced links between nodes (0 = START, k = the k-th page scanned). ``order0``: the
    order decoded with no margin."""
    pages = r.pages
    n = len(pages)
    node = {p: k + 1 for k, p in enumerate(pages)}
    links = n + 1

    def nxt(k: int) -> int:  # the scan successor of node k (n -> START)
        return (k + 1) % links

    cost = cost_matrix(n, edge)
    scan_p = np.array([edge.get((k, nxt(k)), 1e-6) for k in range(links)])
    scan_cost = path_cost(list(range(1, n + 1)), cost)
    dec = [node[p] for p in order0]
    best_cost = path_cost(dec, cost)
    succ0 = dict(zip([0, *dec], [*dec, 0]))
    broken = sum(1 for a, b in anchors if b != nxt(a))
    best_alt: dict[int, float] = defaultdict(float)
    for (a, b), p in edge.items():
        if b != nxt(a):
            best_alt[a] = max(best_alt[a], p)
    strong = sum(1 for k in range(links) if best_alt.get(k, 0.0) > 0.8 and scan_p[k] < 0.2)

    names = settings.feature_names
    row_of = {pair: i for i, pair in enumerate(r.pairs)}
    scan_rows = [row_of[(a, b)] for a, b in zip(pages, pages[1:]) if (a, b) in row_of]
    days, same_tx, step = (r.X[scan_rows, names.index(c)] for c in ("dt_days", "bn_same_tx", "bn_step"))
    date_back = float(np.sum(np.nan_to_num(days, nan=0.0) < -30))
    banner = float(np.sum((np.nan_to_num(same_tx, nan=0.0) == 1) & (np.nan_to_num(step, nan=1.0) != 1)))
    marks = r.markers
    marker_breaks = float(sum(1 for a, b in zip(pages, pages[1:]) if a in marks and b in marks
                              and marks[a].style == marks[b].style and marks[b].number != marks[a].number + 1))
    return np.array([
        np.log1p(n), len(anchors), broken, broken / len(anchors) if anchors else 0.0,
        scan_cost / links, (scan_cost - best_cost) / links,
        sum(succ0[k] != nxt(k) for k in range(links)) / links,
        float(np.mean(scan_p < 0.1)), float(scan_p.min()), strong, strong / links,
        date_back, banner, float(len(r.jumps)), marker_breaks,
    ], dtype=np.float64)


# --- the order -----------------------------------------------------------------------------


@dataclass
class Decision:
    order: list[int]  # the pages, first to last
    p_out_of_order: float  # the gate
    margin: float  # the move margin it picked
    confidence: dict[int, float]  # page -> page_confidence


def page_confidence(order: Sequence[int], link: dict[tuple[int, int], float]) -> dict[int, float]:
    """How well each page fits where it was put: the evidence for the link from the page before it or
    for the link to the page after it, whichever is weaker. The first and last page have one link.
    A link the candidate step never proposed counts as 0. Not calibrated: a ranking, not a percentage.

    The evidence alone, without the move margin and the forced page-number links, so a page kept or
    forced in place against the evidence scores low. The pages on either
    side of a document boundary score lower too: the link between two documents is always weak."""
    p = [link.get(pair, 0.0) for pair in zip(order, order[1:])]
    return {page: min(p[max(0, k - 1):k + 1]) for k, page in enumerate(order)} if p else {}


def decide(chart: Chart, pages: Sequence[int], model: V7Model, seam: Optional[SeamScorer]) -> Decision:
    settings = model.settings
    rows = chart_pairs(chart, pages, settings, seam)
    node = {p: k + 1 for k, p in enumerate(rows.pages)}
    node[START] = 0
    link = {pair: float(p) for pair, p in zip(rows.pairs, model.evidence.predict(rows.X))}
    edge = {(node[a], node[b]): p for (a, b), p in link.items()}
    anchors = [(node[a], node[b]) for a, b in rows.anchors]

    def decode(margin: float) -> list[int]:
        found = decode_v3(len(rows.pages), edge, margin, settings.solver, anchors=anchors,
                          reverse_share=settings.reverse_share, swaps=settings.swaps)
        return [rows.pages[k - 1] for k in found]

    free = decode(0.0)
    p = model.gate_prob(gate_features(rows, edge, anchors, settings, free))
    margin = model.margin_for(p)
    order = free if margin == 0 else decode(margin)
    return Decision(order, p, margin, page_confidence(order, link))
