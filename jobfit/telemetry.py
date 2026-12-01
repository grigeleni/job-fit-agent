"""Run log: one JSON line per assessment, so the agent can be watched in production.

The log holds numbers and labels only: never the job ad, the company or the role.
It lives outside the repository (default ~/.jobfit/runs.jsonl, or $JOBFIT_LOG).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import time
from pathlib import Path

from .agent import MODEL, PROMPT_VERSION

LOG = Path(os.environ.get("JOBFIT_LOG", "~/.jobfit/runs.jsonl")).expanduser()


def error_type(e: BaseException) -> str:
    """Group failures into a few kinds that need different fixes."""
    text = str(e).lower()
    if isinstance(e, subprocess.TimeoutExpired) or "timed out" in text or "timeout" in text:
        return "timeout"
    if any(w in text for w in ("auth", "credential", "401", "403", "login")):
        return "auth"
    if any(w in text for w in ("rate limit", "429", "usage limit", "overloaded", "529")):
        return "rate_limit"
    if "no structured result" in text or "invalid result" in text or isinstance(e, json.JSONDecodeError):
        return "invalid_output"
    return "other"


def record(entry: dict, log: Path | None = None) -> None:
    path = log or LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def tracked(fn, ad_text: str, *, backend: str, source: str, label: dict | None = None,
            extra: dict | None = None, **kwargs) -> dict:
    """Run one assessment through fn and log how it went. Re-raises any error after logging it.

    label: optional {"fit": ..., "decision": ...} from my own screening, used to log agreement.
    extra: optional fields to log as they are, such as the eval split.
    """
    from .tools import FIT_LEVELS

    start = time.monotonic()
    entry = {"ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "source": source,
             "backend": backend, "model": MODEL, "prompt_version": PROMPT_VERSION, **(extra or {})}
    try:
        r = fn(ad_text, **kwargs)
    except BaseException as e:
        entry.update(status="error", error_type=error_type(e), duration_s=round(time.monotonic() - start, 1))
        record(entry)
        raise
    meta = r.get("meta") or {}
    entry.update(
        status="ok", duration_s=round(time.monotonic() - start, 1), turns=r.get("turns"),
        fit=r["fit"], decision=r["decision"], cv_variant_is_main=r.get("cv_variant") == "main",
        n_requirements=len(r.get("requirements_met", [])), n_gaps=len(r.get("gaps", [])),
        input_tokens=meta.get("input_tokens"), output_tokens=meta.get("output_tokens"),
        api_equivalent_cost_usd=meta.get("cost_usd"),
    )
    if label and label.get("decision"):
        entry["agrees_decision"] = label["decision"] == r["decision"]
        entry["label_decision"] = label["decision"]
    if label and label.get("fit") in FIT_LEVELS:
        entry["fit_distance"] = abs(FIT_LEVELS.index(label["fit"]) - FIT_LEVELS.index(r["fit"]))
    record(entry)
    return r
