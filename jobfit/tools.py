"""Tools the job-fit agent can call.

Guardrails live here, in code, not in the prompt:
- reading is free; the only write tool appends one row and only when the run
  was started with --write;
- the tracker is backed up before the first write of a run;
- an application already in the tracker is never added twice.
"""
from __future__ import annotations

import datetime as dt
import html
import os
import re
import shutil
from copy import copy
from pathlib import Path

import openpyxl
from anthropic import beta_tool

CV_DIR = Path(os.environ.get("JOBFIT_CV_DIR", Path.home() / "Desktop" / "CV-Switzerland"))
TRACKER = Path(os.environ.get("JOBFIT_TRACKER", CV_DIR / "Job_Search_Tracker.xlsx"))
SHEET = "Applications"
FIT_LEVELS = ["high", "good", "medium", "low"]


class RunState:
    """Per-run state the tools share: write permission, backup flag, final result."""

    def __init__(self, allow_write: bool = False):
        self.allow_write = allow_write
        self.backed_up = False
        self.assessment: dict | None = None
        self.actions: list[str] = []


STATE = RunState()


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr)>", "\n", raw)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


@beta_tool
def read_cv(variant: str = "main") -> str:
    """Read the candidate's CV as plain text.

    Args:
        variant: Which CV to read. "main" for the general CV, or a variant name returned by list_cv_variants.
    """
    name = "cv.html" if variant == "main" else f"cv-{variant}.html"
    path = CV_DIR / name
    if not path.exists():
        return f"No CV named '{variant}'. Call list_cv_variants to see the options."
    return html_to_text(path.read_text(encoding="utf-8"))


@beta_tool
def list_cv_variants() -> str:
    """List the tailored CV versions available, so the right one can be recommended."""
    names = sorted(p.stem.removeprefix("cv-") for p in CV_DIR.glob("cv-*.html"))
    return "main (general product CV)\n" + "\n".join(names)


def _rows():
    wb = openpyxl.load_workbook(TRACKER, read_only=True, data_only=True)
    for row in wb[SHEET].iter_rows(min_row=2, values_only=True):
        if row[0]:
            yield row


@beta_tool
def find_in_tracker(company: str) -> str:
    """Look up whether this company already appears in the application tracker, and with which roles and statuses.

    Args:
        company: Company name, or part of it.
    """
    needle = company.strip().lower()
    if len(needle) < 3:
        return "Give at least 3 characters of the company name."
    hits = [f"- {r[1]} | status: {r[3]} | fit: {r[2]}" for r in _rows() if needle in str(r[0]).lower()]
    return "\n".join(hits) if hits else f"No rows for '{company}' in the tracker."


@beta_tool
def add_to_tracker(company: str, role: str, fit: str, location: str, gaps: str, strengths: str, next_step: str) -> str:
    """Append this job as a new row with status "To review". Only works when the run allows writing.

    Args:
        company: Company name as written in the ad.
        role: Job title as written in the ad.
        fit: One of high, good, medium, low.
        location: City and work model, e.g. "Geneva, hybrid".
        gaps: Main gaps, one short sentence.
        strengths: Why it fits, one short sentence.
        next_step: What the candidate should do next.
    """
    if fit not in FIT_LEVELS:
        return f"fit must be one of {FIT_LEVELS}."
    if not STATE.allow_write:
        STATE.actions.append(f"would add: {company} / {role}")
        return "Dry run: the row was NOT written. The user must rerun with --write to save it."
    for r in _rows():
        if str(r[0]).strip().lower() == company.strip().lower() and str(r[1]).strip().lower() == role.strip().lower():
            return "Already in the tracker. Nothing written."
    if not STATE.backed_up:
        backup = TRACKER.with_name(f"{TRACKER.stem}.backup-{dt.datetime.now():%Y%m%d-%H%M%S}{TRACKER.suffix}")
        shutil.copy2(TRACKER, backup)
        STATE.backed_up = True
    wb = openpyxl.load_workbook(TRACKER)
    ws = wb[SHEET]
    r = ws.max_row
    while r > 1 and not ws.cell(r, 1).value:
        r -= 1
    template, r = r, r + 1
    for c in range(1, 19):
        src, dst = ws.cell(template, c), ws.cell(r, c)
        dst.font, dst.fill, dst.border = copy(src.font), copy(src.fill), copy(src.border)
        dst.alignment, dst.number_format = copy(src.alignment), src.number_format
    values = {1: company, 2: role, 3: fit.capitalize(), 4: "To review", 5: dt.date.today(),
              10: next_step, 11: location, 14: gaps, 15: strengths, 17: "job-fit agent"}
    for c, v in values.items():
        ws.cell(r, c).value = v
    wb.save(TRACKER)
    STATE.actions.append(f"added row {r}: {company} / {role}")
    return f"Added as row {r} with status To review."


@beta_tool
def submit_assessment(fit: str, decision: str, requirements_met: list[str], gaps: list[str],
                      cv_variant: str, summary: str, application_note: str) -> str:
    """Submit the final assessment. Call this exactly once, as the last step.

    Args:
        fit: One of high, good, medium, low.
        decision: "apply" or "skip".
        requirements_met: Requirements from the ad the CV clearly covers, each with the CV evidence.
        gaps: Requirements the CV does not cover.
        cv_variant: Which CV version to send, from list_cv_variants.
        summary: Two or three sentences for the candidate, plain language.
        application_note: A short note for the application form, in the candidate's voice, no em dashes.
    """
    if fit not in FIT_LEVELS or decision not in ("apply", "skip"):
        return f"Invalid: fit must be one of {FIT_LEVELS} and decision 'apply' or 'skip'. Submit again."
    STATE.assessment = {"fit": fit, "decision": decision, "requirements_met": requirements_met, "gaps": gaps,
                        "cv_variant": cv_variant, "summary": summary, "application_note": application_note}
    return "Assessment recorded."


ALL_TOOLS = [read_cv, list_cv_variants, find_in_tracker, add_to_tracker, submit_assessment]
EVAL_TOOLS = [read_cv, list_cv_variants, submit_assessment]  # evals never touch the tracker
