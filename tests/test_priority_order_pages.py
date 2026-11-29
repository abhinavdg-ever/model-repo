"""2026-11-29 (user): a Follow Up Orders page ('Diagnoses:' + 'Follow Up') is not forced into
Progress Note: (a) an order title in the title zone stops the note-headers rule; (b) the rule yields
to a sure model for Order and Requisition."""
from modules.page_classify import priority as pr

ORDER = "Arrowhead Gastroenterology\nFollow Up Orders\nDate: 3/11/2026\nFollow Up\nDiagnoses: Diarrhea K52.9"
NOTE = ORDER.replace("Follow Up Orders", "Office Visit")


def _rule():
    return next(r for r in pr.settings()["rules"] if r["name"] == "progress_note_headers")


def test_an_order_title_stops_the_note_headers_rule():
    assert pr.rule_fires(_rule(), ORDER, ()) is None
    assert pr.rule_fires(_rule(), NOTE, ()) == {"note_groups": ["assessment", "plan"]}  # near-miss: no order title
    assert pr.order_title("lab requisition\npatient name", _rule()["not_when"], 6) == "lab requisition"
    assert pr.order_title("follow up order s follow up in 6 month", _rule()["not_when"], 6) is None


def test_the_rule_yields_to_a_sure_order_model():
    order = ("Order and Requisition > Physician Order", 1.0)
    fired = pr.decide(NOTE, (), {order[0]: 1.0}, order, 0.9)
    assert fired.family is None and "yielded to model 1.00 Order and Requisition" in fired.yielded[0]
    unsure = ("Order and Requisition > Physician Order", 0.6)
    assert pr.decide(NOTE, (), {unsure[0]: 0.6}, unsure, 0.9).family == "Progress Note"
