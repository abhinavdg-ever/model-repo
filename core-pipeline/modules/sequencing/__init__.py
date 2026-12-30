"""Page sequencing: the stage (stage.py) and the trained v9 model that puts a chart's Main pages in reading order
(one folder since 2026-12-31, user: "sequencing and sequencing v9 single folder"; was modules/sequencing).

    from modules.sequencing import Page, load

    result = load("models/sequencing/v9").order_pages(pages)   # pages: [Page(...)], every page of the chart
    result.order      # scan page numbers, first to last
"""
from .chart import Chart, Page
from .engine import Order, Sequencer, load, missing_files

__all__ = ["Chart", "Order", "Page", "Sequencer", "load", "missing_files"]
