"""Reproduce the original independent schedule and budget checks on a saved run."""

import argparse
import json
import re
from decimal import Decimal
from pathlib import Path
from statistics import median

from tests.audit_m2 import audit
from tests.evaluate_m2 import CASES


def score(report, code, model):
    assert report["request"] == CASES[code], "Request differs from the original case"
    facts = audit(report, model)
    origin, destination = re.findall(r"\(([A-Z]{3})\)", CASES[code])
    assert facts["route"] == [(origin, destination), (destination, origin)]
    issues = report["selected"]["issues"]
    if code.startswith("F"):
        assert not issues, "; ".join(issues)
        assert Decimal(facts["planning_USD"]) <= Decimal(report["trip"]["budget"])
    else:
        assert Decimal(facts["published_USD"]) > Decimal(report["trip"]["budget"])
        assert any(issue.startswith("Conflict in this candidate") for issue in issues)
        assert all(
            "budget" in issue or issue.startswith("Conflict in this candidate")
            for issue in issues
        )
    return facts


def summarize(folder, model):
    passed = {"F": 0, "C": 0}
    timing = {"agent": [], "baseline": []}
    for code, prompt in CASES.items():
        captures = {}
        for mode, durations in timing.items():
            path = folder / mode / f"{code}.json"
            if path.exists():
                capture = json.loads(path.read_text(encoding="utf8"))
                assert capture["request"] == prompt
                durations.append(capture["elapsed_seconds"])
                captures[mode] = capture
        try:
            facts = score(captures["agent"], code, model)
        except (
            AssertionError,
            KeyError,
            TypeError,
            ValueError,
            ArithmeticError,
        ) as exc:
            print(code, "FAIL", str(exc) or "Independent check failed")
        else:
            passed[code[0]] += 1
            print(code, "PASS", facts)
        if "baseline" in captures:
            response = captures["baseline"]
            if "text" in response:
                assert response["model"] == model and response["tools"] == []
    print(f"Itineraries {passed['F']}/8; priced conflicts {passed['C']}/4")
    for mode, values in timing.items():
        if values:
            print(f"{mode} median {median(values):.2f}s ({len(values)}/12 captured)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--model", default="gpt-5.4-mini-2026-03-17")
    args = parser.parse_args()
    summarize(args.directory, args.model)
