"""2026-12-31 (user: "taking a little longer"): an Accuracy report older than the TTL is shown at once and rebuilt in
the background; Refresh still waits for a new build."""
import time

from app.core.config import get_settings
from app.services import accuracy_cache as ac


def test_stale_report_is_served_and_rebuilt_in_background(monkeypatch):
    built = []

    def fake_build(settings, source):
        built.append(time.monotonic())
        return f"report-{len(built)}"

    monkeypatch.setattr(ac, "_build_report", fake_build)
    monkeypatch.setattr(ac, "_scored_postgres", lambda report, basis: report)
    monkeypatch.setattr(ac, "_slim", lambda report, with_document: report)
    monkeypatch.setattr(ac, "_data_version", lambda settings: None)
    ac.clear_report_cache()
    settings = get_settings()
    first = ac.load_report(settings)
    assert first == "report-1"
    # Age the cached report past the TTL: the old one comes back at once, a rebuild starts.
    with ac._reports_lock:
        key = next(iter(ac._reports))
        ac._reports[key] = (time.monotonic() - ac.REPORT_TTL_SEC - 1, ac._reports[key][1])
    assert ac.load_report(settings) == "report-1"
    for _ in range(100):
        if len(built) == 2 and not ac._rebuilding:
            break
        time.sleep(0.01)
    assert ac.load_report(settings) == "report-2"
    # Refresh waits for a new build.
    assert ac.load_report(settings, fresh=True) == "report-3"
    ac.clear_report_cache()


def test_a_data_change_rebuilds_before_answering(monkeypatch):
    """2027-01-01 (user: "I am having to signout and sign in to refresh"): a chart re-run or ground-truth save since
    the report was built makes the next open wait for a new build, not serve the old one."""
    built = []
    version = ["v1"]

    def fake_build(settings, source):
        built.append(1)
        return f"report-{len(built)}"

    monkeypatch.setattr(ac, "_build_report", fake_build)
    monkeypatch.setattr(ac, "_scored_postgres", lambda report, basis: report)
    monkeypatch.setattr(ac, "_slim", lambda report, with_document: report)
    monkeypatch.setattr(ac, "_data_version", lambda settings: version[0])
    ac.clear_report_cache()
    settings = get_settings()
    assert ac.load_report(settings) == "report-1"
    assert ac.load_report(settings) == "report-1"
    version[0] = "v2"
    assert ac.load_report(settings) == "report-2"
    ac.clear_report_cache()
