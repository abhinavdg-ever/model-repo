"""The combined OCR JSON is written a page at a time (2026-12-26, user: large charts must not hold every page in
memory to write it) -- byte for byte what json.dumps(doc, indent=2) wrote."""
from __future__ import annotations

import json
from datetime import date

import pytest

from common.db.paths import write_pages_json

PAGES = [
    {"pageNumber": 1, "fileName": "1.jpg", "content": "Caf\u00e9 \u2014 \"quoted\"\nnext", "words": [{"t": "a", "box": [1, 2.5]}],
     "empty": {}, "none": None, "flag": True, "when": date(2026, 1, 2)},
    {"pageNumber": 2, "fileName": "2.jpg", "content": "", "section_headers": [], "nested": {"a": [[], [{}], {"b": []}]}},
]


@pytest.mark.parametrize("pages", [PAGES, [], PAGES[:1]])
@pytest.mark.parametrize("default", [str, None])
def test_streamed_json_is_byte_identical(tmp_path, pages, default):
    if default is None:
        pages = [{k: v for k, v in p.items() if k != "when"} for p in pages]
    header = {"recordId": "C1", "model": "docling+rapidocr", "pageCount": len(pages)}
    out = tmp_path / "x.json"
    write_pages_json(out, header, iter(pages), default=default)
    expected = json.dumps({**header, "pages": pages}, indent=2, default=default)
    assert out.read_text(encoding="utf-8") == expected


# --------------------------------------------------------------------------- page text without the OCR JSON

def _store_with_rows():
    from common.db.memory_store import MemoryStore

    store = MemoryStore()
    chart_id = store.upsert_chart(chart_name="C1")["id"]
    rows = {
        "a.png": '{"content": "Page text", "words": [1, 2, 3], "document": {"big": "x"}}',
        "b.png": '{"content": "", "markdown": "From markdown"}',
        "c.png": "plain text row",
        "d.png": '{"content": "{\\"looks\\": \\"like json\\"}"}',
        "e.png": "",
    }
    ids = {}
    for page_id, (name, raw) in enumerate(rows.items(), 1):
        store.upsert_ocr_result(chart_id=chart_id, page_id=page_id, ocr_type="docling", raw_text=raw)
        ids[name] = page_id
    return store, chart_id, ids


def test_ocr_contents_read_exactly_as_the_full_rows():
    from apps.worker.stages._support import best_page_text, unwrap_ocr_content
    from common.db import get_ocr_contents, get_ocr_text, get_ocr_texts

    store, chart_id, ids = _store_with_rows()
    full = get_ocr_texts(store, chart_id, "docling")
    slim = get_ocr_contents(store, chart_id, "docling")
    assert set(full) == set(slim)
    for page_id in full:
        assert unwrap_ocr_content(slim[page_id]) == unwrap_ocr_content(full[page_id])
        assert best_page_text(final1=slim[page_id]) == best_page_text(final1=full[page_id])
        assert get_ocr_text(store, chart_id, page_id, "docling") == full[page_id]
    # a text that is itself JSON is not unwrapped a second time
    assert unwrap_ocr_content(slim[ids["d.png"]]) == '{"looks": "like json"}'
    assert get_ocr_text(store, chart_id, 999999, "docling") is None
