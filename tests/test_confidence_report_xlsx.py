"""2026-12-14 (user): the Confidence Report's Excel -- one tab per tag, each band's charts grouped under it."""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))


def test_outlined_rows_are_grouped_and_hidden():
    from openpyxl import load_workbook

    from app.routers.accuracy import XlsxSheet, build_xlsx

    sheets = [XlsxSheet(name=name, header=["Chart confidence", "Charts", "Member"],
                        rows=[["95-100%", 2, "90%"], ["   chart_a", 1, "100%"], ["   chart_b", 1, "80%"], ["Total", 2, "90%"]],
                        outline=[0, 1, 1, 0]) for name in ("Original Ground Truth", "Manual")]
    book = load_workbook(io.BytesIO(build_xlsx(sheets)))
    assert book.sheetnames == ["Original Ground Truth", "Manual"]
    ws = book["Manual"]
    assert ws.row_dimensions[3].outlineLevel == 1 and ws.row_dimensions[3].hidden
    assert not ws.row_dimensions[2].outlineLevel
    assert ws["C2"].value == 0.9 and ws["C2"].number_format == "0%"


def test_header_colours_and_accuracy_colours():
    from openpyxl import load_workbook

    from app.routers.accuracy import XlsxSheet, build_xlsx

    sheet = XlsxSheet(name="All charts", header=["Page confidence", "Charts", "Pages", "Member"],
                      rows=[["95-100%", 2, 10, "95%"], ["   (No cluster)", 2, 10, "60%"]], outline=[0, 1],
                      header_colors=["", "", "", "#dbeafe"])
    ws = load_workbook(io.BytesIO(build_xlsx([sheet])))["All charts"]
    assert ws["D1"].fill.start_color.rgb.endswith("DBEAFE")
    assert ws["D2"].font.color.rgb.endswith("166534") and ws["D3"].font.color.rgb.endswith("B91C1C")
