"""The Accuracy download as an .xlsx (2026-11-19, user): two tabs, percents as numbers."""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))


def test_two_sheets_and_percent_cells():
    from openpyxl import load_workbook

    from app.routers.accuracy import XlsxSheet, build_xlsx

    data = build_xlsx([
        XlsxSheet(name="Pages", header=["Chart Name", "Page Number", "Page Confidence %"], rows=[["c1", 1, "85%"]]),
        XlsxSheet(name="Charts", header=["Chart Name", "Overall Accuracy"], rows=[["c1", "70%"]]),
    ])
    book = load_workbook(io.BytesIO(data))
    assert book.sheetnames == ["Pages", "Charts"]
    assert book["Pages"]["C2"].value == 0.85 and book["Pages"]["C2"].number_format == "0%"
    assert book["Charts"]["A1"].value == "Chart Name" and book["Charts"].freeze_panes == "A2"


def test_the_download_streams_with_its_length():
    """2026-11-29 (user): the .xlsx comes back in chunks with a Content-Length (browser progress)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from openpyxl import load_workbook

    from app.routers import accuracy

    app = FastAPI()
    app.include_router(accuracy.router, prefix="/api")
    rows = [[f"c{i}", i, "50%"] for i in range(3000)]
    res = TestClient(app).post("/api/accuracy/xlsx", json={"sheets": [
        {"name": "Pages", "header": ["Chart Name", "Page Number", "Page Confidence %"], "rows": rows}]})
    assert res.status_code == 200 and int(res.headers["content-length"]) == len(res.content)
    sheet = load_workbook(io.BytesIO(res.content))["Pages"]
    assert sheet.max_row == 3001 and sheet["C3001"].value == 0.5 and sheet.auto_filter.ref == "A1:C3001"
