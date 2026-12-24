"""What changed between two graded runs: one line for each grade that moved.

    .venv/bin/python grading/compare.py <older run> <newer run>

Grade both runs first (grade.py). A photo that is only in one of the runs is named and skipped.
"""
import json
import sys

from grade import ROOT


def flat(result):
    if "failed" in result:
        return {}
    return {**result["grades"], "exact notes": result.get("exact"), "perfect bars": result.get("perfect_bars")}


if __name__ == "__main__":
    old, new = (json.loads((ROOT / ".data" / "grading" / name / "grades.json").read_text()) for name in sys.argv[1:3])
    worse = 0
    for photo in sorted(old.keys() | new.keys()):
        if photo not in old or photo not in new:
            print(f"{photo}: only in one run")
            continue
        a, b = flat(old[photo]), flat(new[photo])
        moved = []
        for check in a.keys() | b.keys():
            x, y = a.get(check), b.get(check)
            if x != y:
                down = y is None or (x is not None and y < x)
                worse += down
                moved.append(f"{'  WORSE ' if down else '  better'} {check}: {x} -> {y}")
        print(f"{photo}  ({old[photo].get('seconds') or 0:.0f} s -> {new[photo].get('seconds') or 0:.0f} s)" + ("" if moved else "  no change"))
        print("\n".join(sorted(moved)), end="\n" if moved else "")
    print(f"\n{worse} grade(s) went down")
