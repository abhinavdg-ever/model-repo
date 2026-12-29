"""2026-12-29 (user: "that 75 i want to make it 50% simple"): a second name above model 0.50 goes to the LLM; one at
or under 0.75 costs the name 15 points, not 10."""
from modules.member import stage


class Staged:
    def __init__(self, rows):
        self._rows = rows

    def rows(self, field):
        return self._rows if field == "name" else []


def _row(value, score, model, key="near:DOB"):
    return {"value": value, "score": score, "model_score": model, "key": key, "accepted": True}


def test_weak_second_name_band():
    assert stage.weak_second_name(_row("Fred Roe", 0.84, 0.60))
    assert stage.weak_second_name(_row("Fred Roe", 0.84, 0.30))       # under 0.50: not asked, 5 points
    assert not stage.weak_second_name(_row("Fred Roe", 0.84, 0.90))   # a strong second name: 10 points


def test_a_second_person_above_half_is_an_llm_contender_but_not_extracted():
    rows = [_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.60)]
    assert len(stage.contenders("Jane Roe", None, "Jane Roe", None, rows, [])[0]) == 2
    assert len(stage.contenders("Jane Roe", None, "Jane Roe", None, rows, [], above=stage.extracted_cut())[0]) == 1
    rows = [_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.30)]
    assert len(stage.contenders("Jane Roe", None, "Jane Roe", None, rows, [])[0]) == 1


def test_a_weak_second_person_costs_15_points():
    assert stage._weak_other({"other_names": []}, Staged([_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.60)]), "Jane Roe")
    assert not stage._weak_other({"other_names": []}, Staged([_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.90)]), "Jane Roe")


def test_an_accepted_second_name_under_half_costs_5_points():
    """2026-12-29 (user: "even for <50% second name - penalize confidence"; "<50 - take 5% off")."""
    staged = Staged([_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.30)])
    assert stage._name_drop({"other_names": []}, staged, "Jane Roe") == 0.05
    assert stage._name_drop({"other_names": []}, Staged([_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.60)]), "Jane Roe") == 0.15
    assert stage._name_drop({"other_names": []}, Staged([_row("Jane Roe", 0.95, 1.0), _row("Fred Roe", 0.84, 0.90)]), "Jane Roe") == 0.10
    assert stage._other_names({"other_names": []}, staged, "Jane Roe")
    not_accepted = Staged([_row("Jane Roe", 0.95, 1.0), {**_row("Fred Roe", 0.84, 0.30), "accepted": False}])
    assert not stage._other_names({"other_names": []}, not_accepted, "Jane Roe")
