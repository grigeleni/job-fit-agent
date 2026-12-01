"""One-off: turn the eval runs saved before the run log existed into run-log entries.

    python evals/backfill_telemetry.py

Times come from the saved files. Durations are estimated from the gap between one saved
result and the next in the same batch (the runs were sequential), and marked as estimated.
Safe to rerun: earlier backfilled entries are replaced, live entries are kept.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from jobfit import telemetry  # noqa: E402
from jobfit.agent import MODEL  # noqa: E402
from jobfit.tools import FIT_LEVELS  # noqa: E402
from run_evals import split_of  # noqa: E402

PRIVATE = ROOT / "private"
MAX_GAP_S = 900  # a longer gap means a new batch, so no duration estimate


def main():
    cases = {}
    for line in (PRIVATE / "cases.jsonl").read_text().splitlines():
        if line.strip():
            c = json.loads(line)
            cases[c["id"]] = c
    entries = []
    for run_dir in sorted(PRIVATE.glob("runs-*")):
        version = run_dir.name.removeprefix("runs-")
        files = sorted(run_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
        prev = None
        for p in files:
            mtime = p.stat().st_mtime
            gap = None if prev is None else mtime - prev
            prev = mtime
            case = cases.get(p.stem)
            if case is None:  # removed from the eval set as an extraction error
                continue
            r = json.loads(p.read_text())
            e = {"ts": dt.datetime.fromtimestamp(mtime).astimezone().isoformat(timespec="seconds"),
                 "source": "eval-backfill", "backend": r.get("backend", "claude-code"), "model": MODEL,
                 "prompt_version": version, "split": split_of(p.stem),
                 "duration_s": round(gap, 1) if gap and gap <= MAX_GAP_S else None, "duration_estimated": True}
            if "error" in r:
                e.update(status="error", error_type=telemetry.error_type(RuntimeError(r["error"])))
            else:
                e.update(status="ok", turns=r.get("turns"), fit=r["fit"], decision=r["decision"],
                         cv_variant_is_main=r.get("cv_variant") == "main",
                         n_requirements=len(r.get("requirements_met", [])), n_gaps=len(r.get("gaps", [])))
                if case.get("decision"):
                    e["agrees_decision"] = case["decision"] == r["decision"]
                    e["label_decision"] = case["decision"]
                if case.get("fit") in FIT_LEVELS:
                    e["fit_distance"] = abs(FIT_LEVELS.index(case["fit"]) - FIT_LEVELS.index(r["fit"]))
            entries.append(e)
    kept = []
    if telemetry.LOG.exists():
        kept = [line for line in telemetry.LOG.read_text().splitlines()
                if line.strip() and json.loads(line).get("source") != "eval-backfill"]
    telemetry.LOG.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted([json.loads(k) for k in kept] + entries, key=lambda x: x["ts"])
    telemetry.LOG.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8")
    print(f"{len(entries)} backfilled entries, {len(kept)} live entries kept -> {telemetry.LOG}")


if __name__ == "__main__":
    main()
