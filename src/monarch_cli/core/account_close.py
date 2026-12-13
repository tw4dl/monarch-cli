"""Guard manual account closure, including recovery from an interrupted correction."""

import json
import os
from datetime import date
from typing import Any
from uuid import uuid4

from .balance_batch import _accounts, _amount, _day, _points, cutoff
from .close_api import operations
from .config import get_config_dir
from .exceptions import APIError, ValidationError

SETTINGS = (
    "displayName",
    "isHidden",
    "hideFromList",
    "hideTransactionsFromReports",
    "includeInNetWorth",
    "includeBalanceInNetWorth",
    "includeInGoalBalance",
    "type",
    "subtype",
    "manualInvestmentsTrackingMethod",
    "mask",
    "order",
    "isAsset",
)


def validate_dates(key: str, target: str, old: str | None) -> None:
    if not key.isascii() or not key.isdecimal() or key.startswith("0"):
        raise ValidationError("Provide a numeric account ID.")
    try:
        for day in (target, old):
            if day is not None and _day(day) > date.today().isoformat():
                raise ValueError
    except ValueError as exc:
        raise ValidationError("Use YYYY-MM-DD, no later than today.") from exc


def _snapshot(client: Any, key: str) -> dict[str, Any]:
    row = _accounts(client).get(key, {})
    if (
        row.get("isManual") is not True
        or not row.get("displayName")
        or any(type(row.get(flag)) is not bool for flag in SETTINGS[1:5])
    ):
        raise APIError("Expected a manual account with known visibility settings.")
    return {
        "date": cutoff(row),
        "balance": str(_amount(row.get("currentBalance"))),
        "settings": {name: row[name] for name in SETTINGS if name in row},
        "points": {day: str(value) for day, value in _points(client, key).items()},
    }


def _check(before: dict[str, Any], now: dict[str, Any], target: str, *, final: bool) -> None:
    if now["settings"] != before["settings"]:
        raise APIError("Account settings changed.")
    prior = {d: v for d, v in before["points"].items() if d < target}
    if any(
        d not in now["points"] or _amount(now["points"][d]) != _amount(v) for d, v in prior.items()
    ):
        raise APIError("Prior balance history changed.")
    if final:
        if (
            now["date"] != target
            or _amount(now["balance"]) != 0
            or target not in now["points"]
            or any(_amount(v) != 0 for d, v in now["points"].items() if d >= target)
        ):
            raise APIError("Closure date or zero balance could not be verified.")
    elif now["date"] is not None:
        raise APIError("Reopening could not be verified.")


def close_manual(
    client: Any, key: str, target: str, old: str | None, *, apply: bool, resume: bool
) -> dict[str, Any]:
    folder = get_config_dir() / "account-close"
    journal = folder / f"{key}.pending"
    archive = folder / f"{key}-{uuid4().hex}.verified"
    request = {"account_id": key, "date": target, "expected_old_date": old}
    now = _snapshot(client, key)
    if resume:
        if not journal.is_file():
            raise APIError("No pending closure to resume.")
        entries = [json.loads(line) for line in journal.read_text().splitlines()]
        saved = entries[0]
        if saved["request"] != request:
            raise APIError("Resume must match the journaled account and dates.")
        before = saved["before"]
        if (
            now["date"] != target
            and (len(entries) > 1 or old is None)
            and now != entries[-1]["before"]
        ):
            raise APIError("Account changed since the last recorded step. Inspect before resuming.")
    else:
        if journal.exists():
            raise APIError("Pending closure. Inspect the account and use --resume.")
        before = now
    already = now["date"] == target
    if not resume and old is not None and now["date"] != old:
        raise APIError("Unexpected closure date. Check --expected-old-date.")
    if not already and now["date"] != old and not (resume and now["date"] is None):
        raise APIError("Unexpected closure date. Check --expected-old-date.")
    if already:
        _check(before, now, target, final=True)
        if resume and apply:
            journal.rename(archive)
        return {**request, "status": "unchanged", "verified": True}
    reopen = now["date"] is not None
    if reopen:
        if now != before:
            raise APIError("Account changed since the saved preflight.")
    else:
        _check(before, now, target, final=False)
    actions = operations(client, key, target, reopen)
    if not apply:
        return {
            **request,
            "status": "dry_run",
            "reopen_required": reopen,
            "points_at_or_after_cutoff": sum(d >= target for d in now["points"]),
        }
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not resume:
        with os.fdopen(
            os.open(journal, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
        ) as handle:
            json.dump({"request": request, "before": before}, handle)
            handle.flush()
            os.fsync(handle.fileno())
    try:
        if _snapshot(client, key) != now:
            raise APIError("Account changed after preflight.")
        if reopen:
            actions["reopen"]()
            opened = _snapshot(client, key)
            _check(before, opened, target, final=False)
            with journal.open("a") as handle:
                handle.write("\n")
                json.dump({"step": "reopened", "before": opened}, handle)
                handle.flush()
                os.fsync(handle.fileno())
        actions["close"]()
        _check(before, _snapshot(client, key), target, final=True)
    except Exception as exc:
        raise APIError(
            f"Closure unverified. Inspect account and {journal} before explicit --resume."
        ) from exc
    journal.rename(archive)
    return {**request, "status": "closed", "verified": True}
