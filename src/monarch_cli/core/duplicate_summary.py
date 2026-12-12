"""Count-only coverage and candidate multiplicity; no financial values or descriptions."""

from collections import defaultdict
from typing import Any


def summarize(rows: list[dict[str, Any]], groups: list[dict[str, Any]]) -> dict[str, Any]:
    membership = {
        identity: index
        for index, group in enumerate(groups)
        for identity in group["transaction_ids"]
    }
    result: dict[str, Any] = {}
    for dimension, field in (
        ("account", "account_id"),
        ("category", "category_id"),
        ("year", "date"),
    ):
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            key = row[field] or "unknown"
            buckets[key[:4] if dimension == "year" else key].append(row)
        result[f"by_{dimension}"] = {}
        for key, bucket in sorted(buckets.items()):
            candidates = [row for row in bucket if row["id"] in membership]
            count = len({membership[row["id"]] for row in candidates})
            result[f"by_{dimension}"][key] = {
                "rows": len(bucket),
                "candidate_rows": len(candidates),
                "candidate_groups": count,
                "possible_extra_rows": len(candidates) - count,
            }
    result["by_evidence"] = {
        "verified_identity": {"candidate_groups": 0, "candidate_rows": 0, "possible_extra_rows": 0},
        "source_backed": {"candidate_groups": 0, "candidate_rows": 0, "possible_extra_rows": 0},
        "lookalike": {
            "candidate_groups": len(groups),
            "candidate_rows": len(membership),
            "possible_extra_rows": len(membership) - len(groups),
        },
    }
    return result
