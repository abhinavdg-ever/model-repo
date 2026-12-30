"""2026-12-30 (user: "Same as member name same logic"): the page's other strong DOBs (above the Extracted cut) are kept
beside its own and shown "a; b". Placeholder values only."""
from modules.member.stage import with_dob_contenders


class Staged:
    def __init__(self, dobs):
        self._dobs = dobs

    def rows(self, field):
        return self._dobs if field == "dob" else []


def test_a_second_strong_dob_is_kept():
    staged = Staged([{"value": "01/02/1960", "key": "", "model_score": 0.99},
                     {"value": "03/04/1970", "key": "", "model_score": 0.99}])
    assert with_dob_contenders("1960-01-02", "Jane Placeholder", "Jane Placeholder", "1960-01-02", staged) == ["1970-03-04"]


def test_a_dob_under_the_cut_only_goes_to_the_llm():
    staged = Staged([{"value": "03/04/1970", "key": "", "model_score": 0.97}])
    assert with_dob_contenders("1960-01-02", "Jane Placeholder", "Jane Placeholder", "1960-01-02", staged) == []


def test_no_staging_no_dobs():
    assert with_dob_contenders("1960-01-02", None, None, None, None) == []
