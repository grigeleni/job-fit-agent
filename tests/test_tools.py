"""Offline tests: guardrails and scoring work without calling the API."""
import importlib
import shutil
import sys
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture
def tools(tmp_path, monkeypatch):
    cv_dir = tmp_path / "cv"
    cv_dir.mkdir()
    (cv_dir / "cv.html").write_text("<html><body><h1>Jane Doe</h1><p>Product manager</p><li>Scrum</li></body></html>")
    (cv_dir / "cv-data.html").write_text("<p>Data CV</p>")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Applications"
    ws.append(["Company", "Role", "Fit", "Status"] + [""] * 14)
    ws.append(["Acme", "Product Manager", "Good", "Applied"])
    wb.save(cv_dir / "tracker.xlsx")
    monkeypatch.setenv("JOBFIT_CV_DIR", str(cv_dir))
    monkeypatch.setenv("JOBFIT_TRACKER", str(cv_dir / "tracker.xlsx"))
    import jobfit.tools as t
    t = importlib.reload(t)
    return t


def call(tool, **kw):
    return tool.call(kw) if hasattr(tool, "call") else tool(**kw)


def rows(t):
    return [r for r in openpyxl.load_workbook(t.TRACKER).active.iter_rows(values_only=True) if r[0]]


def test_cv_is_plain_text(tools):
    text = call(tools.read_cv)
    assert "Jane Doe" in text and "<" not in text
    assert "data" in call(tools.list_cv_variants)


def test_dry_run_never_writes(tools):
    tools.STATE = tools.RunState(allow_write=False)
    msg = call(tools.add_to_tracker, company="Beta", role="PM", fit="good", location="Geneva",
               gaps="-", strengths="-", next_step="-")
    assert "NOT written" in msg and len(rows(tools)) == 2


def test_write_appends_once_and_backs_up(tools):
    tools.STATE = tools.RunState(allow_write=True)
    args = dict(company="Beta", role="PM", fit="good", location="Geneva", gaps="-", strengths="-", next_step="-")
    assert "Added" in call(tools.add_to_tracker, **args)
    assert "Already" in call(tools.add_to_tracker, **args)
    assert len(rows(tools)) == 3
    assert list(tools.TRACKER.parent.glob("tracker.backup-*.xlsx"))


def test_invalid_fit_rejected(tools):
    tools.STATE = tools.RunState(allow_write=True)
    assert "must be one of" in call(tools.add_to_tracker, company="X", role="Y", fit="great", location="",
                                    gaps="", strengths="", next_step="")


def test_find_in_tracker(tools):
    assert "Product Manager" in call(tools.find_in_tracker, company="acme")
    assert "No rows" in call(tools.find_in_tracker, company="Zeta")


def test_scoring():
    sys.path.insert(0, str(ROOT / "evals"))
    import run_evals
    cases = [{"id": "a", "fit": "high", "decision": "apply"}, {"id": "b", "fit": "low", "decision": "skip"},
             {"id": "c", "fit": "good", "decision": "apply"}]
    results = {"a": {"fit": "good", "decision": "apply"}, "b": {"fit": "low", "decision": "skip"},
               "c": {"fit": "low", "decision": "skip"}}
    m = run_evals.score(cases, results)
    assert m["fit_exact"] == 33 and m["fit_within_one"] == 67
    assert m["decision_agreement"] == 67 and m["missed_good_jobs"] == 1


def test_telemetry_logs_numbers_not_text(tmp_path, monkeypatch):
    from jobfit import telemetry
    log = tmp_path / "runs.jsonl"
    monkeypatch.setattr(telemetry, "LOG", log)
    fake = lambda ad: {"fit": "good", "decision": "apply", "requirements_met": ["a", "b"], "gaps": ["c"],
                       "cv_variant": "main", "turns": 3, "meta": {"cost_usd": 0.1}}
    telemetry.tracked(fake, "Secret Corp is hiring a PM", backend="test", source="cli",
                      label={"fit": "medium", "decision": "apply"})
    line = log.read_text()
    assert "Secret Corp" not in line
    import json
    e = json.loads(line)
    assert e["status"] == "ok" and e["agrees_decision"] is True and e["fit_distance"] == 1


def test_telemetry_logs_failures_and_reraises(tmp_path, monkeypatch):
    import json
    import pytest
    from jobfit import telemetry
    log = tmp_path / "runs.jsonl"
    monkeypatch.setattr(telemetry, "LOG", log)
    def boom(ad):
        raise RuntimeError("claude exited 1: rate limit reached")
    with pytest.raises(RuntimeError):
        telemetry.tracked(boom, "ad", backend="test", source="cli")
    e = json.loads(log.read_text())
    assert e["status"] == "error" and e["error_type"] == "rate_limit"
