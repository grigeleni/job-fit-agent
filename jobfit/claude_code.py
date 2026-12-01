"""Claude Code backend: runs the same agent through `claude -p`, on a Claude subscription.

No API key and no extra cost: each assessment counts against the subscription's usage
limits. The session gets one tool, Read, confined to the CV folder, so it can read the
CVs and nothing else. Structured output is enforced with --json-schema.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import tools
from .agent import SYSTEM

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["fit", "decision", "requirements_met", "gaps", "cv_variant", "summary", "application_note"],
    "properties": {
        "fit": {"type": "string", "enum": tools.FIT_LEVELS},
        "decision": {"type": "string", "enum": ["apply", "skip"]},
        "requirements_met": {"type": "array", "items": {"type": "string"}},
        "gaps": {"type": "array", "items": {"type": "string"}},
        "cv_variant": {"type": "string"},
        "summary": {"type": "string"},
        "application_note": {"type": "string"},
    },
}


def system_prompt() -> str:
    """Same rules as the API agent, with the steps rewritten for Claude Code's Read tool."""
    rules = SYSTEM.split("Fit levels:", 1)[1]
    variants = ", ".join(sorted(p.name for p in tools.CV_DIR.glob("cv-*.html")))
    return f"""You screen job ads for one candidate, a product manager based in Geneva.

Work like this:
1. Read her main CV at {tools.CV_DIR / 'cv.html'} with the Read tool.
2. Tailored CVs in the same folder: {variants}. Read one only if it is clearly closer to the role.
3. Compare the ad's real requirements with what the CV shows. Count only evidence that is in the CV text.
4. Answer with the structured result. cv_variant is "main" or the part of the file name after "cv-".

Fit levels:{rules}"""


def find_claude() -> str:
    """The claude CLI: $JOBFIT_CLAUDE, then PATH, then the copy bundled with the Claude desktop app."""
    found = os.environ.get("JOBFIT_CLAUDE") or shutil.which("claude")
    if not found:
        bundled = sorted(glob.glob(os.path.expanduser(
            "~/Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude")))
        found = bundled[-1] if bundled else None
    if not found:
        raise RuntimeError("Claude Code CLI not found. Install it, or set JOBFIT_CLAUDE to its path.")
    return found


def assess(ad_text: str, timeout: int = 600) -> dict:
    with tempfile.TemporaryDirectory() as work:
        prompt_file = Path(work) / "system.md"
        prompt_file.write_text(system_prompt(), encoding="utf-8")
        cmd = [
            find_claude(), "-p",
            "--output-format", "json",
            "--json-schema", json.dumps(SCHEMA),
            "--system-prompt-file", str(prompt_file),
            "--tools", "Read", "--allowedTools", "Read",
            "--add-dir", str(tools.CV_DIR),
            "--strict-mcp-config", "--setting-sources", "",
            "--no-session-persistence",
            "--effort", "medium",
            f"<job_ad>\n{ad_text.strip()}\n</job_ad>",
        ]
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY",)}  # use the subscription login
        proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=timeout, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"claude exited {proc.returncode}: {(proc.stderr or proc.stdout)[-400:]}")
    out = json.loads(proc.stdout)
    result = out.get("structured_output")
    if isinstance(result, str):
        result = json.loads(result)
    if not isinstance(result, dict):
        raise RuntimeError(f"No structured result. Claude said: {str(out.get('result'))[:300]}")
    if result.get("fit") not in tools.FIT_LEVELS or result.get("decision") not in ("apply", "skip"):
        raise RuntimeError(f"Invalid result: {result}")
    usage = out.get("usage") or {}
    meta = {
        "input_tokens": sum(usage.get(k) or 0 for k in
                            ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")) or None,
        "output_tokens": usage.get("output_tokens"),
        "cost_usd": out.get("total_cost_usd"),  # what the run would cost on the API; on a subscription nothing is billed
    }
    return {**result, "actions": [], "turns": out.get("num_turns"), "meta": meta}
