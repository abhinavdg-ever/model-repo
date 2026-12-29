"""2026-12-29 (user): a second name with rule score > 0.70 and model > 0.50 goes to the LLM and costs 15 points."""
from modules.member import stage


class Staged:
    def __init__(self, rows):
        self._rows = rows

    def rows(self, field):
        return self._rows if field == "name" else []


def _row(value, score, model, key="near:DOB"):
    return {"value": value, "score": score, "model_score": model, "key": key, "accepted": True}


def test_weak_second_name_cut():
    assert stage.weak_second_name(_row("Fred Roe", 0.84, 0.60))
    assert not stage.weak_second_name(_row("Fred Roe", 0.84, 0.30))   # model under 0.50
    assert not stage.weak_second_name(_row("Fred Roe", 0.65, 0.60))   # rule score under 0.70
    assert not stage.weak_second_name(_row("Fred Roe", 0.84, 0.90))   # the strong route already has it


def test_a_weak_second_person_is_an_llm_contender_but_not_extracted():
    rows = [_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.60)]
    people, _ = stage.contenders("Jane Roe", None, "Jane Roe", None, rows, [])
    assert len(people) == 2
    people, _ = stage.contenders("Jane Roe", None, "Jane Roe", None, rows, [], above=stage.extracted_cut())
    assert len(people) == 1


def test_a_weak_second_person_lowers_the_name_confidence_by_15():
    staged = Staged([_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.60)])
    assert stage._weak_other({"other_names": []}, staged, "Jane Roe")
    staged = Staged([_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.90)])
    assert not stage._weak_other({"other_names": []}, staged, "Jane Roe")
