"""Command line: python -m jobfit ad.txt [--write]   (or pipe an ad on stdin)."""
import argparse
import sys

from .agent import assess


def main():
    p = argparse.ArgumentParser(prog="jobfit", description="Assess one job ad against the CV.")
    p.add_argument("ad", nargs="?", help="Path to a text file with the job ad. Reads stdin if omitted.")
    p.add_argument("--write", action="store_true", help="Allow the agent to add the job to the tracker.")
    a = p.parse_args()
    text = open(a.ad, encoding="utf-8").read() if a.ad else sys.stdin.read()
    if len(text.strip()) < 200:
        sys.exit("That looks too short to be a job ad.")
    r = assess(text, allow_write=a.write)
    print(f"\nFit: {r['fit'].upper()}   Decision: {r['decision'].upper()}   CV: {r['cv_variant']}\n")
    print(r["summary"], "\n")
    print("Covered:")
    for x in r["requirements_met"]:
        print("  +", x)
    print("Gaps:")
    for x in r["gaps"]:
        print("  -", x)
    print("\nNote for the form:\n ", r["application_note"])
    for x in r["actions"]:
        print("\nTracker:", x)


if __name__ == "__main__":
    main()
