"""Keep planning reserves separate from actual priced items."""

import re
from datetime import date
from decimal import Decimal


def audit_budget(choice, trip, prompt, evidence):
    currency = trip["currency"]
    ledger = choice["costs"]
    total = Decimal(0)
    for line in ledger:
        row = evidence[line["evidence"]]
        amount = row.amount * (trip["adults"] if row.basis == "per traveler" else 1)
        if row.currency != currency:
            rate = next(
                r
                for r in reversed(list(evidence.values()))
                if r.kind == "fx"
                and r.details["base"] == row.currency
                and r.details["target"] == currency
            )
            amount *= Decimal(str(rate.details["rate"]))
        total += amount.quantize(Decimal(".01"))
    if (str(total.quantize(Decimal(".01"))) if ledger else None) != choice[
        "known_total"
    ]:
        choice["issues"].append("Ledger failed independent recalculation")
    days = (
        date.fromisoformat(trip["end"]) - date.fromisoformat(trip["start"])
    ).days + 1
    unpriced = [
        i
        for i in choice["items"]
        if i["kind"] in {"route", "place"} and evidence[i["evidence"]].amount is None
    ]
    reserves = []
    for label, units in [
        ("per person per day for food", days * trip["adults"]),
        ("per ride", sum(i["kind"] == "route" for i in unpriced)),
        ("per visit", sum(i["kind"] == "place" for i in unpriced) * trip["adults"]),
        ("for contingency", 1),
    ]:
        matches = list(
            re.finditer(
                rf"\b{currency}\s+(\d+(?:\.\d{{1,2}})?)\s+{label}\b",
                prompt,
                re.IGNORECASE,
            )
        )
        if matches and units:
            match = matches[-1]
            amount = Decimal(match[1]) * units
            reserves.append(
                {
                    "assumption": match[0],
                    "units": units,
                    "status": "traveler reserve",
                    "amount": str(amount),
                }
            )
    if reserves:
        planned = total + sum(Decimal(r["amount"]) for r in reserves)
        choice.update(reserves=reserves, planning_subtotal=f"{planned:.2f}")
        if (
            trip["budget"] is not None
            and planned > Decimal(trip["budget"])
            and "Priced items plus requested reserves exceed budget"
            not in choice["issues"]
        ):
            choice["issues"].append(
                "Priced items plus requested reserves exceed budget"
            )
    if (
        trip["budget"]
        and total > Decimal(trip["budget"])
        and not any(
            issue.startswith("Conflict in this candidate") for issue in choice["issues"]
        )
    ):
        choice["issues"].append(
            f"Conflict in this candidate: {currency} {total:.2f} already exceeds the {currency} {trip['budget']} ceiling before missing prices. No claim about other inventory."
        )
