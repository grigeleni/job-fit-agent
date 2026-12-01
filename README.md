# Job-fit agent

An AI agent that reads a job ad, checks it against my CV and tells me whether to apply, which CV to send and what to write in the application form. I built it to run my own job search, and I measure it against the decisions I made by hand.

## Why

During my search I read hundreds of job ads. For each one I asked the same questions. Does my CV actually cover the must-haves? Is there a hard blocker, such as fluent French? Have I already applied there? Which of my tailored CVs fits best? The answers were consistent enough to automate, and judgement-heavy enough that a plain script could not do it.

## How it works

```
job ad ──▶ agent (Claude, tool use) ──▶ read_cv / list_cv_variants
                     │                  find_in_tracker
                     │                  add_to_tracker   (only with --write)
                     ▼
             submit_assessment ──▶ fit level, apply or skip, CV to send,
                                   covered requirements with evidence, gaps,
                                   a short note for the application form
```

The agent decides which tools to call and in which order. It always ends by calling `submit_assessment`, which validates the result before accepting it.

### Two backends, one set of rules

- **Claude Code** (default). Runs the agent through `claude -p` on a Claude subscription, so it costs nothing extra. The session gets a single tool, Read, confined to the CV folder, and the answer is forced into a JSON schema. The same instructions are packaged as a Claude Code skill in `.claude/skills/job-fit/`, so I can also paste an ad into any Claude Code session.
- **Claude API**. The same agent built on the Anthropic SDK tool runner with custom tools, including the tracker tools. Needs an API key.

## Guardrails

The rules that matter are in code, not only in the prompt.

- **Dry run by default.** The only tool that changes anything, `add_to_tracker`, refuses to write unless the run was started with `--write`.
- **Backup before the first write.** The tracker is copied before the agent touches it.
- **No duplicates.** A company and role already in the tracker is never added again.
- **Validated output.** A fit level or decision outside the allowed values is sent back to the agent to fix.
- **Evidence only.** The prompt tells the agent to count only experience that is in the CV text, and to treat anything unclear as a gap.
- **Evals never write.** The eval runner gives the agent a reduced tool set without tracker access.
- **Private data stays private.** The real job ads, my labels and the run logs are in `evals/private/`, which is git-ignored. The published report contains totals only.

## Evaluation

The labels come from my own tracker: about 50 real job ads I screened in November and December 2026, each with the fit level and the apply or skip decision I recorded at the time. The eval runner asks the agent to judge each ad again, without seeing my label, and compares.

It reports how often the fit level matches exactly or within one step, how often the apply or skip decision matches, and two error types that matter in different ways. Missing a good job costs more than one wasted application, so the eval counts them separately.

Latest results are in [evals/results.md](evals/results.md).

## Monitoring in production

Passing the evals once does not mean the agent keeps working. Every run, from the command line or the eval runner, writes one line to a private log (`~/.jobfit/runs.jsonl`): time, status, failure kind, duration, turns, tokens, the fit and decision, and, when I had already labelled the ad, whether the agent agreed with me. The ad, the company and the role are never logged.

[`jobfit/monitor.py`](jobfit/monitor.py) turns the log into a daily page with checks and targets:

| Check | Target |
|---|---|
| Runs that finish with a valid result | 95% or more |
| Slowest 5% of runs | under 120 s |
| Same apply or skip decision as mine, on ads the prompt was not tuned on | 80% or more |
| Good jobs it would have skipped | 0 |
| Apply rate close to mine (drift) | within 15 points |
| Each scheduled job ran on time | daily |

Failures are grouped by kind (timeout, login, rate limit, invalid output) because each needs a different fix. A source the monitor cannot reach shows as "No data", never as OK. The live page is [grigeleni.github.io/agent-monitor.html](https://grigeleni.github.io/agent-monitor.html).

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python evals/run_evals.py --limit 5     # Claude Code backend, uses your Claude login
.venv/bin/python -m pytest -q                      # offline tests for the guardrails, scoring and run log
.venv/bin/python -m jobfit ad.txt                  # assess one ad on the Claude Code backend (logged)
.venv/bin/python -m jobfit.monitor page.html       # build the monitoring page from the run log

# API backend (pay per use)
export ANTHROPIC_API_KEY=...
.venv/bin/python evals/run_evals.py --backend api
.venv/bin/python -m jobfit ad.txt --backend api    # assess one ad, dry run
.venv/bin/python -m jobfit ad.txt --backend api --write   # and add it to the tracker
```

The CV folder and tracker path are set with `JOBFIT_CV_DIR` and `JOBFIT_TRACKER`.

## Built with

Python, the Anthropic SDK tool runner, Claude Opus 5.5 with adaptive thinking, openpyxl. The model runs at medium effort, and if a safety classifier declines a request the API retries it on a fallback model.

## What I learned

First full run, 1 December 2026, on 47 real ads I had already screened by hand (Claude Code backend).

| Metric | Result |
|---|---|
| Fit level exactly the same as mine | 70% |
| Fit level within one step | 98% |
| Same apply or skip decision | 78% of 37 |
| Good jobs the agent would have skipped | 7 |
| Poor fits the agent would have applied to | 1 |

- **The fit judgement is close to mine.** Only one ad in 47 was more than one level away. The agent and I read a job ad the same way.
- **The decisions differ because our rules differ, not our reading.** Six of the seven "missed" jobs were rated medium by both of us. I applied to stretch roles anyway, while the prompt told the agent to skip a medium fit with a missing must-have. Most of those must-haves were years of experience (7+ or 8+ asked, about 6 shown) or a specific domain. The eval made an unwritten rule of mine visible: during a job search I treat years and domain as negotiable, and only language, licence or location as real blockers.
- **The eval also tested my data.** Three cases were removed because the text I had extracted was not the job ad I had labelled. The agent said so in its gaps ("this is not a job ad"), instead of inventing an assessment.
- **Time matters.** One ad was skipped because its deadline had passed by the time the eval ran. Evals on old ads need the date the ad was read, not today.

### Tuning the decision rule

I split the 47 ads into two fixed halves. I changed the prompt only by looking at the tuning half, then scored the final version once on the test half.

- **v2** said only real blockers (language, legal licence, location or permit) justify a skip. It stopped missing good jobs, but overcorrected and applied to roles whose core job I have never done, such as CAD engineering or Big Four consulting.
- **v3** added one rule first: if the CV shows no experience of the role's core daily function, the fit is low, however much else matches. Then the negotiable-gap rule applies.

| Test half (26 ads, never used for tuning) | v1 | v3 |
|---|---|---|
| Same apply or skip decision | 81% | 86% |
| Good jobs the agent would have skipped | 4 | 0 |
| Poor fits the agent would have applied to | 0 | 3 |
| Fit level within one step | 100% | 100% |
| Fit level exactly the same | 69% | 65% |

The trade is deliberate. During a search a missed good job costs more than an application that goes nowhere, so v3 errs towards applying. On the tuning half v3 reached 94% decision agreement, and the gap to 86% on the test half is the honest measure of how much tuning helped. One caveat: I had read the v1 disagreements on all 47 ads before writing the new rule, so the test half is held out from tuning runs but not from my first reading of the results.
