"""The job-fit agent: reads a job ad, checks it against the CV, and returns an assessment."""
from __future__ import annotations

import anthropic

from . import tools

MODEL = "claude-opus-5-5"
PROMPT_VERSION = "v3"
# v1: skipped medium fits with any missing must-have.
# v2: only real blockers skip (overcorrected: applied to roles whose core function she never did).
# v3: v2 plus a core-function check that sets fit to low.

SYSTEM = """You screen job ads for one candidate, a product manager based in Geneva.

Work like this:
1. Read the main CV with read_cv. Read a tailored variant only if it is clearly closer to the role.
2. If a company is named, call find_in_tracker to see if she already applied there.
3. Compare the ad's real requirements with what the CV shows. Count only evidence that is in the CV text.
4. If the ad looks worth tracking and writing is allowed, call add_to_tracker once.
5. Finish by calling submit_assessment exactly once.

Fit levels:
- high: most must-have requirements are clearly met, seniority matches.
- good: the core of the role matches, with one or two learnable gaps.
- medium: a stretch, such as a different function, a hard requirement missing, or a big level jump.
- low: little overlap, or a hard blocker such as a required language she lacks or a required licence.

Decide the way she does during an active job search:
- "skip" when the fit is low, or when there is a hard blocker. Otherwise "apply".
- Hard blockers are only these: a language she does not speak at the level the ad requires (her French is beginner and her German intermediate), a licence or certification legally required to do the job, or a location or work permit she cannot meet.
- First check the core of the role, the main thing the person does every day. If the CV shows no experience of that core function (for example CAD or PLM engineering, client consulting delivery, sales quotas, or a specialist field she never worked in), the fit is low, however much else matches.
- When the core of the role matches, years of experience, industry or domain knowledge and seniority gaps are not blockers. List them as gaps, and still decide "apply" when the fit is medium or better.
- Do not skip because an application deadline seems to have passed, since the ad may have been read earlier. Mention it in the gaps instead.
Never invent experience. If something is unclear, treat it as a gap.
Write the summary and note in plain, warm English, without em dashes or semicolons."""


def assess(ad_text: str, *, allow_write: bool = False, tool_set=None, client=None) -> dict:
    """Run the agent on one ad. Returns the submitted assessment plus run metadata."""
    tools.STATE = tools.RunState(allow_write=allow_write)
    client = client or anthropic.Anthropic()
    runner = client.beta.messages.tool_runner(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        output_config={"effort": "medium"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # if a safety classifier declines, the API retries on a fallback model
        tools=tool_set or tools.ALL_TOOLS,
        max_iterations=12,
        messages=[{"role": "user", "content": f"<job_ad>\n{ad_text.strip()}\n</job_ad>"}],
    )
    final = runner.until_done()
    if final.stop_reason == "refusal":
        raise RuntimeError("The model declined this request.")
    if tools.STATE.assessment is None:
        raise RuntimeError(f"No assessment was submitted (stop reason: {final.stop_reason}).")
    usage = final.usage
    return {**tools.STATE.assessment, "actions": tools.STATE.actions,
            "output_tokens_last_turn": getattr(usage, "output_tokens", None)}
