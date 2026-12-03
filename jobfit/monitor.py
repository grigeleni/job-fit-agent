"""Builds a public monitoring page for the agent from the run log and the scheduled jobs.

    python -m jobfit.monitor [output.html]

The page shows aggregates only: run counts, timings, agreement with my own decisions,
and the health of the scheduled jobs. No job ad, company or role ever reaches it.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import statistics
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path

import os

DAYS = 30
TARGETS = {"success": 95, "p95_s": 120, "agreement": 80, "missed": 0, "drift_pts": 15}

# The scheduled jobs to watch. Names are generic on purpose: this list is published.
JOBS = [
    {"name": "Job search page", "where": "Mac, launchd", "schedule": "daily 08:30", "max_age_h": 26,
     "log": Path.home() / "Library" / "Logs" / "jobdashboard.log",
     "ok": r"dashboard built", "fail": r"FAILED"},
    {"name": "Site traffic report", "where": "GitHub Actions", "schedule": "daily 06:15", "max_age_h": 26,
     "github": ("grigeleni/grigeleni.github.io", "traffic.yml")},
]


LOG = Path(os.environ.get("JOBFIT_LOG", "~/.jobfit/runs.jsonl")).expanduser()  # same file telemetry writes


def load_runs(log: Path | None = None) -> list[dict]:
    path = log or LOG
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            r["_t"] = dt.datetime.fromisoformat(r["ts"])
            rows.append(r)
    return rows


def check_job(job: dict, now: dt.datetime) -> dict:
    """Last run time and status of one scheduled job. Never raises: unknown is a status too."""
    out = {**{k: job[k] for k in ("name", "where", "schedule")}, "last": None, "status": "unknown", "detail": ""}
    try:
        if "log" in job:
            stamp = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d) (.*)$")
            last = None
            for line in job["log"].read_text(errors="replace").splitlines():
                m = stamp.match(line)
                if m and (re.search(job["ok"], m.group(2)) or re.search(job["fail"], m.group(2))):
                    last = (dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").astimezone(), m.group(2))
            if last:
                out["last"] = last[0]
                out["status"] = "failed" if re.search(job["fail"], last[1]) else "ok"
        else:
            repo, wf = job["github"]
            url = f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/runs?per_page=1"
            req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                       "User-Agent": "jobfit-monitor"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                runs = json.load(resp).get("workflow_runs", [])
            if runs:
                r = runs[0]
                out["last"] = dt.datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00")).astimezone()
                out["status"] = {"success": "ok", None: "running"}.get(r.get("conclusion"), "failed")
        if out["last"] and out["status"] == "ok" and now - out["last"] > dt.timedelta(hours=job["max_age_h"]):
            out["status"], out["detail"] = "late", f"no run in the last {job['max_age_h']} h"
    except Exception as e:  # the monitor must not die because one source is down
        out["detail"] = f"could not check ({type(e).__name__})"
    return out


def pct(n, d):
    return round(100 * n / d) if d else None


def p95(xs):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))] if xs else None


def summarise(rows: list[dict], now: dt.datetime) -> dict:
    recent = [r for r in rows if now - r["_t"] <= dt.timedelta(days=DAYS)]
    ok = [r for r in recent if r["status"] == "ok"]
    durs = [r["duration_s"] for r in recent if r.get("duration_s")]
    versions = defaultdict(lambda: {"tune": [], "test": []})
    for r in rows:
        if r["status"] == "ok" and "agrees_decision" in r and r.get("split") in ("tune", "test"):
            versions[r["prompt_version"]][r["split"]].append(r)
    quality = []
    for v in sorted(versions):
        test = versions[v]["test"]
        quality.append({"version": v, "n_test": len(test),
                        "agreement": pct(sum(r["agrees_decision"] for r in test), len(test)),
                        "missed": sum(r["label_decision"] == "apply" and r["decision"] == "skip" for r in test),
                        "wasted": sum(r["label_decision"] == "skip" and r["decision"] == "apply" for r in test),
                        "tune_agreement": pct(sum(r["agrees_decision"] for r in versions[v]["tune"]),
                                              len(versions[v]["tune"]))})
    current = next((q for q in reversed(quality) if q["n_test"]), None)
    # drift: live runs if there are enough, else the current prompt's eval runs
    live = [r for r in ok if r["source"] == "cli"]
    if len(live) >= 10:
        basis, agent_runs, own = "live runs, last 30 days", live, None
    else:
        v = current["version"] if current else None
        agent_runs = [r for r in rows if r["status"] == "ok" and r["prompt_version"] == v and "label_decision" in r]
        basis, own = "eval runs of the current prompt", agent_runs
    labelled = [r for r in rows if "label_decision" in r and (own is None or r in own)]
    days = [(now.date() - dt.timedelta(days=i)) for i in range(DAYS - 1, -1, -1)]
    per_day = {d: [0, 0] for d in days}
    for r in recent:
        d = r["_t"].astimezone(now.tzinfo).date()
        if d in per_day:
            per_day[d][0 if r["status"] == "ok" else 1] += 1
    return {
        "runs": len(recent), "ok": len(ok), "errors": len(recent) - len(ok),
        "success": pct(len(ok), len(recent)), "median_s": statistics.median(durs) if durs else None,
        "p95_s": p95(durs), "estimated": any(r.get("duration_estimated") for r in recent if r.get("duration_s")),
        "turns": statistics.median([r["turns"] for r in ok if r.get("turns")]) if ok else None,
        "costs": [r["api_equivalent_cost_usd"] for r in ok if r.get("api_equivalent_cost_usd")],
        "error_types": sorted({r.get("error_type", "other") for r in recent if r["status"] != "ok"}),
        "quality": quality, "current": current, "per_day": per_day,
        "agent_apply": pct(sum(r["decision"] == "apply" for r in agent_runs), len(agent_runs)),
        "own_apply": pct(sum(r["label_decision"] == "apply" for r in labelled), len(labelled)),
        "drift_basis": basis, "live_runs": len(live),
    }


def checks(s: dict, jobs: list[dict]) -> list[tuple[str, str, str, str]]:
    """(check, target, now, status) where status is ok, watch or none."""
    T, out = TARGETS, []
    out.append(("Runs that finish with a valid result", f"{T['success']}% or more",
                f"{s['success']}%" if s["success"] is not None else "no runs",
                "none" if s["success"] is None else "ok" if s["success"] >= T["success"] else "watch"))
    out.append(("Slowest 5% of runs", f"under {T['p95_s']} s", f"{s['p95_s']:.0f} s" if s["p95_s"] else "no data",
                "none" if not s["p95_s"] else "ok" if s["p95_s"] < T["p95_s"] else "watch"))
    c = s["current"]
    out.append(("Same apply or skip decision as mine, on ads it never saw", f"{T['agreement']}% or more",
                f"{c['agreement']}% ({c['version']})" if c else "not measured",
                "none" if not c else "ok" if c["agreement"] >= T["agreement"] else "watch"))
    out.append(("Good jobs it would have skipped, same ads", "0", str(c["missed"]) if c else "not measured",
                "none" if not c else "ok" if c["missed"] <= T["missed"] else "watch"))
    if s["agent_apply"] is not None and s["own_apply"] is not None:
        gap = abs(s["agent_apply"] - s["own_apply"])
        out.append(("Apply rate close to mine (drift)", f"within {T['drift_pts']} points",
                    f"{s['agent_apply']}% vs {s['own_apply']}%", "ok" if gap <= T["drift_pts"] else "watch"))
    for j in jobs:
        out.append((f"{j['name']} ran on schedule", j["schedule"], j["status"] if not j["detail"] else j["detail"],
                    "ok" if j["status"] == "ok" else "none" if j["status"] == "unknown" else "watch"))
    return out


def render(s: dict, jobs: list[dict], now: dt.datetime) -> str:
    esc = lambda v: html.escape(str(v))
    rules = checks(s, jobs)
    watch = sum(r[3] == "watch" for r in rules)
    status = ("All checks passing" if not watch else f"{watch} check{'s need' if watch > 1 else ' needs'} attention")
    dot = "#8cc5a6" if not watch else "#e3b04b"

    # runs per day, stacked ok / error
    h, bw, gap = 110, 14, 4
    vmax = max([a + b for a, b in s["per_day"].values()] + [1])
    bars = []
    for i, (d, (okn, errn)) in enumerate(s["per_day"].items()):
        x = i * (bw + gap)
        tip = f"{d:%a %d.%m}: {okn} ok, {errn} failed" if okn + errn else f"{d:%a %d.%m}: no runs"
        g = [f'<rect x="{x}" y="0" width="{bw}" height="{h + 4}" fill="transparent"/>']
        y = h
        for n, cls in ((okn, "ok"), (errn, "err")):
            if n:
                bh = max(3, round(h * n / vmax))
                g.append(f'<rect class="{cls}" x="{x}" y="{y - bh}" width="{bw}" height="{bh - (2 if y != h else 0)}" rx="3"/>')
                y -= bh
        if i % 7 == 0 or (i == len(s["per_day"]) - 1 and i % 7 > 3):
            g.append(f'<text x="{x + bw / 2}" y="{h + 16}" text-anchor="middle">{d:%d.%m}</text>')
        bars.append(f'<g class="b"><title>{tip}</title>{"".join(g)}</g>')
    w = len(s["per_day"]) * (bw + gap) - gap
    chart = (f'<svg viewBox="0 0 {w} {h + 22}" role="img" aria-label="Runs per day, last {DAYS} days">'
             f'<line x1="0" x2="{w}" y1="{h}" y2="{h}" stroke="#d9d2c4"/>{"".join(bars)}</svg>')

    qrows = "".join(
        f'<div class="mrow"><span>Prompt {esc(q["version"])}</span>'
        + (f'<div class="mtrack"><div style="width:{q["agreement"]}%"></div></div><b>{q["agreement"]}%</b>'
           f'<small>{q["n_test"]} unseen ads · {q["missed"]} good jobs missed · {q["wasted"]} poor fits applied to</small>'
           if q["n_test"] else
           f'<div class="mtrack"></div><b>n/a</b><small>Only run on the tuning half ({q["tune_agreement"]}%), so not comparable</small>')
        + "</div>" for q in s["quality"]) or '<p class="muted">No labelled runs yet.</p>'

    pill = {"ok": ("ok", "OK"), "watch": ("watch", "Watch"), "none": ("none", "No data")}
    rule_rows = "".join(f'<tr><td>{esc(a)}</td><td>{esc(b)}</td><td>{esc(c)}</td>'
                        f'<td><span class="pill {pill[d][0]}">{pill[d][1]}</span></td></tr>' for a, b, c, d in rules)
    job_rows = "".join(
        f'<tr><td>{esc(j["name"])}</td><td>{esc(j["where"])}</td><td>{esc(j["schedule"])}</td>'
        f'<td>{j["last"].strftime("%d.%m %H:%M") if j["last"] else "-"}</td>'
        f'<td><span class="pill {"ok" if j["status"] == "ok" else "none" if j["status"] in ("unknown", "running") else "watch"}">'
        f'{esc(j["status"])}</span></td></tr>' for j in jobs)
    cost = (f"API-equivalent cost per run: about ${statistics.median(s['costs']):.2f}. It runs on a Claude subscription, so nothing is billed per run."
            if s["costs"] else "It runs on a Claude subscription, so nothing is billed per run. Cost per run is logged from 1 December.")
    med = f"{s['median_s']:.0f} s" if s["median_s"] else "-"

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<!-- Google tag (gtag.js) -->
<script async src="https://www.googletagmanager.com/gtag/js?id=G-DQGB65PWVB"></script>
<script>window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments);}}gtag('js',new Date());gtag('config','G-DQGB65PWVB');</script>
<title>Eleni Grigoriou · Agent monitoring</title>
<meta name="description" content="How my job-fit agent performs in production: runs, failures, speed, agreement with my own decisions and scheduled job health.">
<link rel="canonical" href="https://grigeleni.github.io/agent-monitor.html">
<link href="https://fonts.googleapis.com/css2?family=Source+Sans+3:ital,wght@0,400;0,600;0,700;1,400&display=swap" rel="stylesheet">
<style>
:root{{--text:#26324a;--muted:#667085;--line:#ebe4d7;--soft:#f5f1e8;--bg:#fbf8f2;--card:#fffdf9;--accent:#2B3A55;--rose:#c9677c;--powder:#A9C6EA}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--text);font:16px/1.6 'Source Sans 3',system-ui,-apple-system,'Segoe UI',sans-serif}}
a{{color:var(--accent);text-decoration-color:var(--powder);text-underline-offset:3px}}
.wrap{{max-width:900px;margin:0 auto;padding:0 20px}}
.bar{{position:sticky;top:0;z-index:5;background:rgba(251,248,242,.92);backdrop-filter:blur(8px);border-bottom:1px solid var(--line)}}
.bar .wrap{{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px 16px;min-height:56px;padding-top:8px;padding-bottom:8px}}
.bar .me{{display:flex;align-items:center;gap:10px;font-weight:600;color:var(--text);text-decoration:none;white-space:nowrap}}
.bar .me img{{width:30px;height:30px;border-radius:50%;object-fit:cover}}
.bar nav a{{color:var(--muted);font-size:.92rem;padding:0;text-decoration:none;white-space:nowrap}}
.bar nav{{display:flex;flex-wrap:wrap;gap:4px 20px}}
.eyebrow{{font-size:.92rem;font-weight:600;color:var(--muted);margin:48px 0 8px}}
h1{{font-family:'Source Sans 3',system-ui,-apple-system,'Segoe UI',sans-serif;font-weight:600;font-size:2.2rem;line-height:1.15;margin:0 0 12px}}
h2{{font-family:'Source Sans 3',system-ui,-apple-system,'Segoe UI',sans-serif;font-weight:600;font-size:1.2rem;margin:0 0 12px}}
.live{{display:inline-flex;align-items:center;gap:8px;font-size:.9rem;margin:4px 0 22px}}
.live i{{width:9px;height:9px;border-radius:50%;background:{dot};box-shadow:0 0 0 4px {dot}33}}
.live span{{color:var(--muted)}}
.tiles{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:14px}}
.tile{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}}
.tile small{{display:block;font-size:.7rem;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}}
.tile b{{display:block;font-family:'Source Sans 3',system-ui,-apple-system,'Segoe UI',sans-serif;font-size:1.8rem;font-weight:600;line-height:1.25;margin-top:4px}}
.tile span{{font-size:.8rem;color:var(--muted)}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:14px}} .grid>*{{min-width:0}} .card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px}} .full{{grid-column:1/-1}}
svg{{display:block;width:100%;height:auto;max-height:200px;overflow:visible}}
svg rect.ok{{fill:#86A9D6}} svg rect.err{{fill:#c9677c}} svg .b:hover rect.ok{{fill:#2B3A55}}
svg text{{font:10px 'Source Sans 3',system-ui,-apple-system,'Segoe UI',sans-serif;fill:var(--muted)}}
.legend{{display:flex;gap:16px;font-size:.82rem;color:var(--muted);margin:0 0 10px}}
.legend i{{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;vertical-align:-1px}}
.mrow{{display:grid;grid-template-columns:90px 1fr 44px;gap:4px 10px;align-items:center;font-size:.9rem;margin-bottom:12px}}
.mrow small{{grid-column:2/-1;color:var(--muted);font-size:.8rem}}
.mtrack{{height:8px;border-radius:5px;background:#f1ece2}} .mtrack div{{height:100%;border-radius:5px;background:var(--accent)}} .mrow b{{text-align:right}}
.duo{{display:grid;grid-template-columns:1fr 1fr;gap:10px;text-align:center}}
.duo b{{display:block;font-family:'Source Sans 3',system-ui,-apple-system,'Segoe UI',sans-serif;font-size:1.6rem;font-weight:600}} .duo span{{font-size:.82rem;color:var(--muted)}}
table{{width:100%;border-collapse:collapse;font-size:.88rem}} th{{text-align:left;font-size:.72rem;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);font-weight:700;padding:0 8px 8px 0}}
td{{padding:8px 8px 8px 0;border-top:1px solid var(--line);vertical-align:top}}
.pill{{display:inline-block;font-size:.75rem;font-weight:700;padding:2px 9px;border-radius:999px;white-space:nowrap}}
.pill.ok{{background:#e3f2ea;color:#2e6b4c}} .pill.watch{{background:#fbeccd;color:#7a5a12}} .pill.none{{background:var(--soft);color:var(--muted)}}
.muted{{color:var(--muted)}} .note{{font-size:.84rem;color:var(--muted);margin:10px 0 0}} ul{{margin:0;padding-left:20px}} li{{margin-bottom:5px}}
.scroll{{overflow-x:auto}}
footer{{color:var(--muted);font-size:.85rem;padding:28px 0 40px}}
@media (max-width:700px){{.tiles{{grid-template-columns:1fr 1fr}}.grid{{grid-template-columns:1fr}}h1{{font-size:1.8rem}}.bar nav a.hide-m{{display:none}}table{{min-width:520px}}}}
</style></head><body>
<div class="bar"><div class="wrap"><a class="me" href="index.html"><img src="photo.jpg" alt="">Eleni Grigoriou</a>
<nav><a href="index.html">Profile</a><a href="portfolio.html">Portfolio</a><a href="agents.html">AI agents</a><a href="index.html#contact">Contact</a></nav></div></div>
<main class="wrap">
<p class="eyebrow">Live side project</p>
<h1>Watching my job-fit agent in production</h1>
<p>An agent that passes its evals once can still break later: a model update, a slow day, a prompt change that shifts its judgement. Every run of my <a href="https://github.com/grigeleni/job-fit-agent">job-fit agent</a> writes one line to a log, and this page is rebuilt from that log every morning, together with the health of the scheduled jobs around it.</p>
<p class="live"><i></i><b>{status}</b><span>· rebuilt {now:%A %d %B %Y, %H:%M}</span></p>
<div class="tiles">
  <div class="tile"><small>Runs, {DAYS} days</small><b>{s['runs']}</b><span>{s['live_runs']} real ads, the rest evals</span></div>
  <div class="tile"><small>Finished OK</small><b>{s['success'] if s['success'] is not None else '-'}%</b><span>{s['errors']} failed</span></div>
  <div class="tile"><small>Time per run</small><b>{med}</b><span>slowest 5%: {f"{s['p95_s']:.0f} s" if s['p95_s'] else '-'}</span></div>
  <div class="tile"><small>Agrees with me</small><b>{s['current']['agreement'] if s['current'] else '-'}%</b><span>on ads it never saw</span></div>
</div>
<div class="grid">
  <div class="card full"><h2>Runs per day</h2>
    <div class="legend"><span><i style="background:#86A9D6"></i>Finished OK</span><span><i style="background:#c9677c"></i>Failed</span></div>
    {chart}
    <p class="note">{cost}{" Times before 1 December are estimated from when each result was saved." if s['estimated'] else ""}</p></div>
  <div class="card"><h2>Quality by prompt version</h2>{qrows}
    <p class="note">Each prompt version is scored on the same held-out half of my labelled ads.</p></div>
  <div class="card"><h2>Drift check: how often it says apply</h2>
    <div class="duo"><div><b>{s['agent_apply'] if s['agent_apply'] is not None else '-'}%</b><span>the agent</span></div><div><b>{s['own_apply'] if s['own_apply'] is not None else '-'}%</b><span>me, same ads</span></div></div>
    <p class="note">Based on {esc(s['drift_basis'])}. A large gap means the agent's judgement has moved away from mine.</p></div>
  <div class="card full"><h2>Checks</h2><div class="scroll"><table><thead><tr><th>Check</th><th>Target</th><th>Now</th><th></th></tr></thead><tbody>{rule_rows}</tbody></table></div></div>
  <div class="card full"><h2>Scheduled jobs</h2><div class="scroll"><table><thead><tr><th>Job</th><th>Runs on</th><th>Schedule</th><th>Last run</th><th>Status</th></tr></thead><tbody>{job_rows}</tbody></table></div></div>
  <div class="card full"><h2>How it works</h2><ul>
    <li><b>One log line per run.</b> Time, status, failure kind, duration, turns, tokens and the decision. Never the ad, the company or the role.</li>
    <li><b>Labelled runs measure quality.</b> When the agent screens an ad I already decided on, the log records whether it agreed with me.</li>
    <li><b>Failures are grouped by kind,</b> such as timeout, login, rate limit or invalid output, because each needs a different fix.</li>
    <li><b>The monitor cannot crash on a bad source.</b> A job it cannot check shows as "No data", never as OK.</li>
    <li><b>Aggregates only.</b> The page is built from counts and rates, and a leak check refuses to publish it if any company name from my tracker appears.</li>
  </ul></div>
</div>
<footer>Eleni Grigoriou · Geneva, Switzerland · <a href="agents.html">How I build agents</a> · <a href="https://github.com/grigeleni/job-fit-agent">Code on GitHub</a></footer>
</main></body></html>"""


def build(out: Path, log: Path | None = None) -> dict:
    now = dt.datetime.now().astimezone()
    s = summarise(load_runs(log), now)
    jobs = [check_job(j, now) for j in JOBS]
    page = render(s, jobs, now)
    return {"page": page, "summary": s, "jobs": jobs, "out": out}


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("agent-monitor.html")
    r = build(target)
    target.write_text(r["page"], encoding="utf-8")
    print(f"monitor page written: {target}")
