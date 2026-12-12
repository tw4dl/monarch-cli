"""Exact selection with durable preflight evidence and no mutation retries."""

import json
import math
import os
import tempfile
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

from graphql import parse

from .async_utils import run_api_call
from .config import get_config_dir
from .exceptions import APIError
from .responses import complete_ids

QUERY = parse("""mutation DeleteExact($input: BulkTransactionDataParams!) {
  bulkDeleteTransactions(input: $input) { success affectedCount errors { message code } }
}""")


def _detail(client: Any, key: str) -> Any:
    raw = run_api_call(
        lambda: client.get_transaction_details(transaction_id=key, redirect_posted=False)
    )
    if not isinstance(raw, dict) or raw.get("errors") or "getTransaction" not in raw:
        raise APIError("Cannot verify transaction identity")
    row = raw["getTransaction"]
    if row is not None and (not isinstance(row, dict) or row.get("id") != key):
        raise APIError("Unexpected transaction identity")
    return row


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _snapshot(client: Any, accounts: set[str]) -> dict[str, Any]:
    raw = run_api_call(client.get_accounts)
    if not accounts <= complete_ids(raw, "accounts"):
        raise APIError("Cannot verify every affected account")
    result = {}
    for row in raw["accounts"]:
        key = row["id"]
        if key not in accounts:
            continue
        if (
            row.get("isManual") is not True
            or row.get("deactivatedAt", True) is not None
            or (row.get("type") or {}).get("name") != "depository"
            or (row.get("subtype") or {}).get("name") != "checking"
            or not _number(row.get("currentBalance"))
        ):
            raise APIError("Balance preservation requires an active manual checking account")
        history = run_api_call(partial(client.get_account_history, int(key)))
        if not isinstance(history, list):
            raise APIError("Missing account history")
        points = []
        for point in history:
            if (
                not isinstance(point, dict)
                or point.get("accountId") != key
                or not _number(point.get("signedBalance"))
                or not isinstance(point.get("date"), str)
            ):
                raise APIError("Invalid account history")
            date.fromisoformat(point["date"])
            points.append((point["date"], point["signedBalance"]))
        result[key] = {"balance": row["currentBalance"], "history": sorted(points)}
    return result


def _record(folder: Path, name: str, data: Any) -> None:
    with (folder / name).open("x", encoding="utf-8") as stream:
        json.dump(data, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())


def bulk_delete(client: Any, ids: list[str], preview: bool) -> dict[str, Any]:
    rows = [_detail(client, key) for key in ids]
    if all(row is None for row in rows):
        return {"status": "unchanged", "ids": ids, "verified": True, "affected_count": 0}
    accounts = set()
    for row in rows:
        if row is None:
            raise APIError("Some IDs are already absent. Review the entire selection again.")
        account = (row.get("account") or {}).get("id")
        if (
            not isinstance(account, str)
            or not account.isdecimal()
            or any(
                row.get(flag) is not False
                for flag in ("pending", "isSplitTransaction", "hasSplitTransactions")
            )
            or row.get("splitTransactions")
            or row.get("originalTransaction")
        ):
            raise APIError("Cannot verify a posted, unsplit transaction and its account")
        accounts.add(account)
    before = _snapshot(client, accounts)
    if preview:
        return {
            "status": "dry_run",
            "ids": ids,
            "account_count": len(accounts),
            "expected_count": len(ids),
        }
    root = get_config_dir() / "bulk-delete"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=root))
    _record(folder, "before.json", {"transactions": rows, "accounts": before})
    variables = {
        "input": {
            "selectedTransactionIds": ids,
            "isAllSelected": False,
            "expectedAffectedTransactionCount": len(ids),
        }
    }
    confirmed = False
    try:
        raw = run_api_call(
            lambda: client.gql_call(
                operation="DeleteExact", graphql_query=QUERY, variables=variables
            ),
            max_retries=0,
        )
        payload = raw.get("bulkDeleteTransactions") or {}
        confirmed = (
            not raw.get("errors")
            and not payload.get("errors")
            and payload.get("success") is True
            and type(payload.get("affectedCount")) is int
            and payload["affectedCount"] == len(ids)
        )
    except Exception:
        # A lost acknowledgement can follow a committed write. Reconcile without replay.
        pass
    absent = []
    for key in ids:
        try:
            if _detail(client, key) is None:
                absent.append(key)
        except Exception:
            continue
    after = None
    try:
        after = _snapshot(client, accounts)
        _record(folder, "after.json", {"accounts": after, "absent": absent, "confirmed": confirmed})
    except Exception as exc:
        raise APIError(
            f"Deletion may have completed. Readback incomplete. Do not retry. Inspect {folder}"
        ) from exc
    if not confirmed or absent != ids or before != after:
        raise APIError(
            f"Deletion or balance preservation unverified. Do not retry. Inspect {folder}",
            details={
                "confirmed": confirmed,
                "absent_count": len(absent),
                "balances_and_history_unchanged": before == after,
                "fix": "monarch accounts list --json",
            },
        )
    return {
        "status": "deleted",
        "ids": ids,
        "verified": True,
        "affected_count": len(ids),
        "balances_and_history_unchanged": True,
        "archive": str(folder),
    }
