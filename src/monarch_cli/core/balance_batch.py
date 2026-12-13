"""Additive, serial balance imports with full readback and ambiguous-write guards."""

import hashlib
import json
import os
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import partial
from pathlib import Path
from typing import Any

from .adapter import BalanceHistoryRow
from .async_utils import run_api_call
from .config import get_config_dir
from .exceptions import APIError, ValidationError
from .responses import complete_ids

Points = dict[str, Decimal]


def _amount(value: Any) -> Decimal:
    number = Decimal(str(value))
    if not number.is_finite() or Decimal(str(float(number))) != number:
        raise ValueError
    return number


def _day(value: Any) -> str:
    day = date.fromisoformat(value).isoformat()
    if day != value:
        raise ValueError
    return day


def read_manifest(path: Path) -> dict[str, Points]:
    result: dict[str, Points] = {}
    try:
        rows = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
        if not isinstance(rows, list) or not rows:
            raise ValueError
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"account_id", "date", "amount"}:
                raise ValueError
            key = row["account_id"]
            if (
                not isinstance(key, str)
                or not key.isascii()
                or not key.isdecimal()
                or key.startswith("0")
            ):
                raise ValueError
            day = _day(row["date"])
            points = result.setdefault(key, {})
            if day in points:
                raise ValueError
            points[day] = _amount(row["amount"])
    except (OSError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
        raise ValidationError(
            "Expected a nonempty JSON array of unique account_id (numeric string), "
            "date (YYYY-MM-DD) and finite amount rows.",
            field="manifest",
        ) from exc
    return result


def _accounts(client: Any) -> dict[str, dict[str, Any]]:
    raw = run_api_call(client.get_accounts)
    ids = complete_ids(raw, "accounts")
    if any(not key.isascii() or not key.isdecimal() or key.startswith("0") for key in ids):
        raise APIError("Invalid account ID in inventory")
    return {row["id"]: row for row in raw["accounts"]}


def _history(client: Any, key: str) -> list[dict[str, Any]]:
    raw: Any = run_api_call(partial(client.get_account_history, int(key)))
    if not isinstance(raw, list) or any(
        not isinstance(point, dict) or point.get("accountId") != key for point in raw
    ):
        raise APIError("Invalid balance history or account mismatch")
    return raw


def export_all(client: Any) -> list[dict[str, Any]]:
    return [{"account_id": key, "snapshots": _history(client, key)} for key in _accounts(client)]


def _points(client: Any, key: str) -> Points:
    result: Points = {}
    for row in _history(client, key):
        try:
            day = _day(row["date"])
            if day in result:
                raise ValueError
            result[day] = _amount(row["signedBalance"])
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise APIError("Invalid or repeated balance snapshot") from exc
    return result


def _state(account: dict[str, Any]) -> tuple[str, Decimal]:
    try:
        name = account["displayName"]
        if account["deactivatedAt"] is not None or not isinstance(name, str) or not name:
            raise ValueError
        return name, _amount(account["currentBalance"])
    except (KeyError, ValueError, InvalidOperation, OverflowError) as exc:
        raise APIError("An active account with a known current balance is required") from exc


def _pending(key: str) -> Path:
    return (
        get_config_dir()
        / "balance-history"
        / (hashlib.sha256(key.encode()).hexdigest() + ".pending")
    )


def _upload(
    client: Any, key: str, account: dict[str, Any], before: Points, missing: Points
) -> None:
    state = _state(account)
    rows = [
        BalanceHistoryRow(
            date=datetime.fromisoformat(day), amount=float(amount), account_name=state[0]
        )
        for day, amount in sorted(missing.items())
    ]
    pending = _pending(key)
    pending.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with os.fdopen(
            os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as handle:
            json.dump(
                {"account_id": key, "balance": str(state[1]), "before": before, "planned": missing},
                handle,
                default=str,
            )
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        raise APIError(f"Unresolved upload. Reconcile before retrying. Inspect {pending}") from exc
    try:
        if _state(_accounts(client).get(key, {})) != state or _points(client, key) != before:
            raise APIError("Account changed after preflight. Review balance history again.")
    except Exception:
        pending.unlink()
        raise
    try:
        done = run_api_call(
            lambda: client.upload_account_balance_history(account_id=key, csv_content=rows),
            timeout_seconds=310,
            max_retries=0,
        )
        after = _points(client, key)
        current = _state(_accounts(client).get(key, {}))
        if done is not True or current != state or after != before | missing:
            raise APIError("Balance history readback failed")
    except Exception as exc:
        raise APIError(f"Upload unverified. Do not retry. Inspect {pending}") from exc
    pending.unlink()


def reconcile(
    client: Any, targets: dict[str, Points], *, apply: bool, verify: bool
) -> dict[str, Any]:
    accounts = _accounts(client)
    if not targets.keys() <= accounts.keys():
        raise APIError("Unknown account in manifest")
    plans = {}
    ready = present = conflicts = 0
    for key, wanted in targets.items():
        if not verify and _pending(key).exists():
            raise APIError(f"Unresolved upload. Reconcile before retrying. Inspect {_pending(key)}")
        if not verify:
            check_cutoff(accounts[key], list(wanted))
        before = _points(client, key)
        missing = {day: value for day, value in wanted.items() if day not in before}
        for day in wanted.keys() & before.keys():
            if wanted[day] == before[day]:
                present += 1
            else:
                conflicts += 1
        if missing and not verify:
            _state(accounts[key])
            if not before or max(missing) >= min(max(before), date.today().isoformat()):
                raise APIError("Only dates before today and the latest snapshot can be added")
        if missing:
            plans[key] = before, missing
            ready += len(missing)
    counts = {"already_present": present, "missing": ready, "conflicts": conflicts}
    if conflicts or (verify and ready):
        raise APIError(
            f"Balance history mismatch: {ready} missing, {conflicts} conflicting", details=counts
        )
    if verify:
        return {"status": "verified", **counts}
    if apply:
        for key, (before, missing) in plans.items():
            _upload(client, key, accounts[key], before, missing)
    return {
        "status": "completed" if apply else "dry_run",
        "already_present": present,
        "ready": 0 if apply else ready,
        "updated": ready if apply else 0,
    }


def cutoff(row: dict[str, Any]) -> str | None:
    if "deactivatedAt" not in row:
        raise APIError("Account closure date unavailable.")
    raw = row["deactivatedAt"]
    if raw is None:
        return None
    try:
        return datetime.fromisoformat(raw).date().isoformat()
    except (TypeError, ValueError) as exc:
        raise APIError("Invalid account closure date.") from exc


def check_cutoff(row: dict[str, Any], days: list[str]) -> None:
    end = cutoff(row)
    if end:
        blocked = sum(day >= end for day in days)
        if blocked:
            raise APIError(
                f"Monarch may omit {blocked} balance rows on or after deactivatedAt {end}. "
                "No upload attempted.",
                details={"cutoff": end, "blocked": blocked},
            )


def check_upload(client: Any, key: str, rows: list[BalanceHistoryRow]) -> None:
    check_cutoff(_accounts(client).get(key, {}), [r.date.date().isoformat() for r in rows])


def verify_upload(client: Any, key: str, rows: list[BalanceHistoryRow]) -> None:
    try:
        actual = _points(client, key)
    except Exception as exc:
        raise APIError("Balance upload readback unavailable. Inspect before retrying.") from exc
    days = [r.date.date().isoformat() for r in rows]
    missing = [d for d in days if d not in actual]
    changed = sum(
        d in actual and actual[d] != _amount(r.amount) for d, r in zip(days, rows, strict=True)
    )
    if missing or changed:
        raise APIError(
            f"Upload readback: {len(missing)} omitted dates, {changed} mismatches. "
            "Inspect before retrying.",
            details={"omitted_dates": missing, "mismatches": changed},
        )
