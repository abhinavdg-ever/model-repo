"""The public calls: :func:`load` the trained model, then :meth:`Sequencer.order_pages`."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from .chart import EXCLUDE, Chart, Page
from .model import V7Model, decide, load_model
from .seam import SeamScorer

logger = logging.getLogger(__name__)


@dataclass
class Order:
    order: list[int]  # the Main pages' scan page numbers, first to last
    set_aside: list[int]  # blank / junk / duplicate pages, scan order
    p_out_of_order: Optional[float] = None  # None: fewer than two Main pages, nothing to order
    margin: Optional[float] = None
    # Main page -> 0 to 1, how well it fits where v9 put it (model.page_confidence). Not calibrated.
    confidence: dict[int, float] = field(default_factory=dict)

    @property
    def position(self) -> dict[int, int]:
        """scan page number -> its place among the Main pages (1, 2, 3 ...)."""
        return {page: k for k, page in enumerate(self.order, start=1)}

    @property
    def moved(self) -> list[int]:
        """The pages whose place is not their scan place."""
        return [page for page, scan in zip(self.order, sorted(self.order)) if page != scan]


@dataclass
class Sequencer:
    model: V7Model
    seam: SeamScorer

    def order_pages(self, pages: Iterable[Page], chart_name: str = "") -> Order:
        """Order one chart. Pass **every** page, the set-aside ones too: they are not ordered, but
        the rules read where they sit."""
        chart = Chart(chart_name, list(pages))
        main = [p.page_number for p in chart.pages if p.group not in EXCLUDE]
        aside = [p.page_number for p in chart.pages if p.group in EXCLUDE]
        if len(main) < 2:
            return Order(main, aside)
        found = decide(chart, main, self.model, self.seam)
        if sorted(found.order) != main:
            raise RuntimeError("v9 did not return every page exactly once")
        return Order(found.order, aside, found.p_out_of_order, found.margin, found.confidence)


def model_files(folder: Path) -> tuple[Path, Path]:
    """(model.joblib, the seam folder) under ``folder``: ``model.joblib`` + ``seam/``, or the
    training machine's layout ``v9/model.joblib`` + ``seam/``."""
    folder = Path(folder)
    nested = folder / "v9" / "model.joblib"
    return (nested if nested.is_file() else folder / "model.joblib"), folder / "seam"


def missing_files(folder: Path) -> list[str]:
    model, seam = model_files(folder)
    return [str(p) for p in (model, seam / "config.json") if not p.is_file()]


_lock = threading.Lock()
_loaded: dict[Path, Sequencer] = {}


def load(folder: Path | str) -> Sequencer:
    """The trained v9 under ``folder``, loaded once per process. Raises when a file is missing."""
    folder = Path(folder).resolve()
    with _lock:
        if folder not in _loaded:
            missing = missing_files(folder)
            if missing:
                raise FileNotFoundError(f"v9 model files missing: {', '.join(missing)}")
            model_path, seam_path = model_files(folder)
            model = load_model(model_path)
            _loaded[folder] = Sequencer(model, SeamScorer(seam_path))
            logger.info("sequencing v9 loaded: gate threshold %s, margins %s / %s", model.threshold,
                        model.margin_low, model.margin_high)
        return _loaded[folder]
