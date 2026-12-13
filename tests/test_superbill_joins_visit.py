"""2026-12-13 (user: "why is superbill separate encounter?"; 52759284_47616517 page 4): a superbill
after the signed note it bills joins that visit when the date of service is the same."""
from modules.continuity import engine
from modules.continuity.engine import PageInput, text_lines


def _page(pid, text, dos, page_type, signed=False, names=()):
    return PageInput(page_id=pid, page_name=f"{pid}.png", page_number=pid, text=text, lines=text_lines(text),
                     kind="main", dos_from=dos, page_type=page_type, signed=signed, signed_in_tail=signed,
                     names=tuple(names))


NOTE = "Assessment and Plan\n1. Hypertension, continue lisinopril.\nElectronically signed by Jane Roe, MD"
BILL = "SUPERBILL\nDate of Service 11/05/2024\nCPT 99214 Office visit\nICD-10 I10"


def test_a_superbill_joins_the_signed_visit_it_bills():
    rules = engine.load_rules()
    rows = engine.assign([_page(3, NOTE, "2024-11-05", "Progress Note", signed=True),
                          _page(4, BILL, "2024-11-05", "Administrative", names=("Administrative > Superbill",))], rules)
    assert rows[0]["document_seq"] == rows[1]["document_seq"]


def test_a_superbill_of_another_day_does_not():
    rules = engine.load_rules()
    rows = engine.assign([_page(3, NOTE, "2024-08-16", "Progress Note", signed=True),
                          _page(4, BILL, "2024-11-05", "Administrative", names=("Administrative > Superbill",))], rules)
    assert rows[0]["document_seq"] != rows[1]["document_seq"]


def test_is_superbill_reads_the_title_too():
    assert engine.is_superbill(_page(4, BILL, "", "Progress Note"))
    assert not engine.is_superbill(_page(3, NOTE, "", "Progress Note"))
