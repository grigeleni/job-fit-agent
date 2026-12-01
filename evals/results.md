# Eval results

Run on 01.12.2026 · 26 job ads (private set, test split, prompt v3) · 0 errors

| Metric | Result |
|---|---|
| Fit level exactly the same as mine | 65% |
| Fit level within one step | 100% |
| Same apply or skip decision | 86% of 21 |
| Good jobs the agent would have skipped | 0 |
| Poor fits the agent would have applied to | 3 |

## Fit level, my label against the agent

| label \ agent | high | good | medium | low |
|---|---|---|---|---|
| **high** | 1 | 2 | 0 | 0 |
| **good** | 1 | 2 | 0 | 0 |
| **medium** | 0 | 0 | 5 | 1 |
| **low** | 0 | 0 | 5 | 9 |

Missing a good job costs more than one wasted application, so the second-to-last row is the one to watch.
