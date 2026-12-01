"""Run the agent on labelled job ads and compare it with the candidate's own decisions.

    python evals/run_evals.py              # private set if present, else the public samples (Claude Code backend)
    python evals/run_evals.py --backend api   # same agent through the API, needs ANTHROPIC_API_KEY
    python evals/run_evals.py --limit 5    # quick check on the first 5 cases
    python evals/run_evals.py --rescore    # recompute metrics from saved runs, no API calls

Each case is run once and its result saved, so a rerun only pays for cases not run yet.
The report (evals/results.md) contains aggregate numbers only: no company names.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

import anthropic  # noqa: E402

from jobfit import tools  # noqa: E402
from jobfit import claude_code, telemetry  # noqa: E402
from jobfit.agent import PROMPT_VERSION, assess  # noqa: E402
import hashlib  # noqa: E402


def split_of(case_id: str) -> str:
    """Fixed, random-looking half split, so the test half never changes between runs."""
    return "tune" if int(hashlib.sha256(case_id.encode()).hexdigest(), 16) % 2 == 0 else "test"

LEVELS = tools.FIT_LEVELS
PRIVATE = ROOT / "private" / "cases.jsonl"
PUBLIC = ROOT / "cases" / "samples.jsonl"


def load_cases() -> tuple[list[dict], str]:
    path = PRIVATE if PRIVATE.exists() else PUBLIC
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()], path.parent.name


def score(cases: list[dict], results: dict[str, dict]) -> dict:
    done = [c for c in cases if c["id"] in results and "error" not in results[c["id"]]]
    fit_cases = [c for c in done if c.get("fit")]
    dec_cases = [c for c in done if c.get("decision")]
    dist = lambda c: abs(LEVELS.index(c["fit"]) - LEVELS.index(results[c["id"]]["fit"]))
    confusion = Counter((c["fit"], results[c["id"]]["fit"]) for c in fit_cases)
    missed_good = [c for c in dec_cases if c["decision"] == "apply" and results[c["id"]]["decision"] == "skip"]
    wasted = [c for c in dec_cases if c["decision"] == "skip" and results[c["id"]]["decision"] == "apply"]
    pct = lambda n, d: round(100 * n / d) if d else 0
    return {
        "cases_run": len(done),
        "errors": sum(1 for c in cases if "error" in results.get(c["id"], {})),
        "fit_exact": pct(sum(dist(c) == 0 for c in fit_cases), len(fit_cases)),
        "fit_within_one": pct(sum(dist(c) <= 1 for c in fit_cases), len(fit_cases)),
        "decision_agreement": pct(len(dec_cases) - len(missed_good) - len(wasted), len(dec_cases)),
        "decision_cases": len(dec_cases),
        "missed_good_jobs": len(missed_good),
        "would_have_wasted_an_application": len(wasted),
        "confusion": confusion,
    }


def write_report(m: dict, set_name: str):
    grid = "| label \\ agent | " + " | ".join(LEVELS) + " |\n|---|" + "---|" * len(LEVELS) + "\n"
    for real in LEVELS:
        grid += f"| **{real}** | " + " | ".join(str(m["confusion"].get((real, got), 0)) for got in LEVELS) + " |\n"
    (ROOT / "results.md").write_text(f"""# Eval results

Run on {dt.date.today():%d.%m.%Y} · {m['cases_run']} job ads ({set_name}) · {m['errors']} errors

| Metric | Result |
|---|---|
| Fit level exactly the same as mine | {m['fit_exact']}% |
| Fit level within one step | {m['fit_within_one']}% |
| Same apply or skip decision | {m['decision_agreement']}% of {m['decision_cases']} |
| Good jobs the agent would have skipped | {m['missed_good_jobs']} |
| Poor fits the agent would have applied to | {m['would_have_wasted_an_application']} |

## Fit level, my label against the agent

{grid}
Missing a good job costs more than one wasted application, so the second-to-last row is the one to watch.
""", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    ap.add_argument("--rescore", action="store_true")
    ap.add_argument("--split", choices=["all", "tune", "test"], default="all",
                    help="tune: the half used to improve the prompt; test: the held-out half, scored once")
    ap.add_argument("--tag", default=PROMPT_VERSION, help="which prompt version's saved runs to use")
    ap.add_argument("--backend", choices=["claude-code", "api"], default="claude-code",
                    help="claude-code runs on a Claude subscription (no extra cost); api needs ANTHROPIC_API_KEY")
    a = ap.parse_args()
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not a.rescore and a.backend == "api" and not key.startswith("sk-ant-"):
        sys.exit("ANTHROPIC_API_KEY is missing or is not a real key (real keys start with sk-ant-). "
                 "Create one at console.anthropic.com and export it.")
    cases, set_name = load_cases()
    if a.split != "all":
        cases = [c for c in cases if split_of(c["id"]) == a.split]
    if a.limit:
        cases = cases[: a.limit]
    runs_dir = ROOT / "private" / f"runs-{a.tag}"
    runs_dir.mkdir(parents=True, exist_ok=True)
    results = {p.stem: json.loads(p.read_text()) for p in runs_dir.glob("*.json")}
    if not a.rescore:
        for i, c in enumerate(cases, 1):
            if c["id"] in results and "error" not in results[c["id"]]:
                continue
            print(f"[{i}/{len(cases)}] {c['id']} ...", flush=True)
            try:
                label = {"fit": c.get("fit"), "decision": c.get("decision")}
                if a.backend == "api":
                    r = telemetry.tracked(assess, c["ad"], backend="api", source="eval", label=label,
                                          extra={"split": split_of(c["id"]), "prompt_version": a.tag},
                                          tool_set=tools.EVAL_TOOLS)
                else:
                    r = telemetry.tracked(claude_code.assess, c["ad"], backend="claude-code", source="eval", label=label,
                                          extra={"split": split_of(c["id"]), "prompt_version": a.tag})
                r["backend"] = a.backend
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
                sys.exit(f"Stopped: the API rejected the credentials, so no case was scored.\n{e}\n"
                         "Check ANTHROPIC_API_KEY, and unset ANTHROPIC_AUTH_TOKEN and ANTHROPIC_BASE_URL if they are set.")
            except Exception as e:  # keep going, record the failure
                r = {"error": str(e)}
            results[c["id"]] = r
            (runs_dir / f"{c['id']}.json").write_text(json.dumps(r, indent=1))
    m = score(cases, results)
    write_report(m, f"{set_name} set, {a.split} split, prompt {a.tag}")
    print(json.dumps({k: v for k, v in m.items() if k != "confusion"}, indent=1))
    print("Report written to evals/results.md")


if __name__ == "__main__":
    main()
