"""Page-bounded, read-only lookalike scans with atomic private checkpoints."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

from ..transformers.transactions import transform_transaction
from .async_utils import run_api_call
from .duplicate_summary import summarize
from .exceptions import APIError, MonarchCLIError, ValidationError
from .responses import complete_ids, transaction_page


def _encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _compact(raw: dict[str, Any]) -> dict[str, Any]:
    value = transform_transaction(raw)
    if (
        not all(isinstance(value[k], str) and value[k] for k in ("id", "account_id", "date"))
        or type(value["amount"]) not in (float, int)
        or not math.isfinite(value["amount"])
        or not isinstance(value["description"], str)
    ):
        raise APIError("Incomplete transaction data; scan cannot establish candidate groups")
    return {
        k: value[k] for k in ("id", "account_id", "date", "amount", "description", "category_id")
    }


def _fetch(
    client: Any, scope: dict[str, Any], offset: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    # Each page gets its own configured timeout/retry budget. Never wrap the whole scan.
    raw = run_api_call(
        lambda: client.get_transactions(
            limit=limit,
            offset=offset,
            start_date=scope["start"] or ("0001-01-01" if scope["end"] else None),
            end_date=scope["end"] or ("9999-12-31" if scope["start"] else None),
            transaction_visibility="all_transactions",
            account_ids=scope["accounts"],
            category_ids=scope["categories"],
            search=scope["search"] or "",
            tag_ids=[],
        )
    )
    rows, total = transaction_page(raw)
    complete_ids(raw, "allTransactions.results")
    return [_compact(row) for row in rows], total


def scan_duplicates(
    client: Any, *, scope: dict[str, Any], page_size: int, checkpoint: Path | None, resume: bool
) -> dict[str, Any]:
    """Resume only matching scopes; reject count drift, overlap, and changed boundary pages."""
    with tempfile.TemporaryDirectory(prefix="monarch-scan-") as temporary:
        path = checkpoint or Path(temporary) / "scan.sqlite"
        if path.is_symlink():
            raise ValidationError("Checkpoint must not be a symlink")
        if resume and not path.is_file():
            raise ValidationError("Checkpoint does not exist; start without --resume")
        if not resume:
            try:
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(descriptor)
            except FileExistsError as exc:
                raise ValidationError(
                    "Checkpoint already exists; use --resume or a new path"
                ) from exc
        try:
            with closing(sqlite3.connect(path)) as db:
                if not resume:
                    db.executescript(
                        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                        "CREATE TABLE rows (id TEXT PRIMARY KEY, value TEXT);"
                    )
                    db.execute("INSERT INTO meta VALUES ('scope', ?)", (_encoded(scope),))
                    db.execute("INSERT INTO meta VALUES ('offset', '0')")
                    db.commit()
                try:
                    return _scan(db, client, scope, page_size, resume)
                except MonarchCLIError as exc:
                    saved = dict(db.execute("SELECT key, value FROM meta"))
                    exc.details.update(
                        {
                            "scanned_count": int(saved["offset"]),
                            "total_count": int(saved["total"]) if "total" in saved else None,
                            "resume_available": checkpoint is not None,
                        }
                    )
                    raise
        except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            raise APIError("Invalid or conflicting scan checkpoint; use a new checkpoint") from exc


def _scan(
    db: sqlite3.Connection, client: Any, scope: dict[str, Any], page_size: int, resume: bool
) -> dict[str, Any]:
    meta = dict(db.execute("SELECT key, value FROM meta"))
    if meta["scope"] != _encoded(scope):
        raise ValidationError(
            "Checkpoint scope differs; repeat the original filters or use a new file"
        )
    offset = int(meta["offset"])
    expected = int(meta["total"]) if "total" in meta else None
    if db.execute("SELECT COUNT(*) FROM rows").fetchone()[0] != offset:
        raise APIError("Checkpoint row count is inconsistent; start a new scan")
    if resume and "anchor" in meta:
        anchor = json.loads(meta["anchor"])
        rows, total = _fetch(client, scope, anchor["offset"], anchor["limit"])
        if total != expected or _encoded(rows) != anchor["rows"]:
            raise APIError("History changed since checkpoint; start a new scan")
    while expected is None or offset < expected:
        rows, total = _fetch(client, scope, offset, page_size)
        if (
            (expected is not None and total != expected)
            or offset + len(rows) > total
            or (not rows and offset < total)
        ):
            raise APIError("History changed or pagination was incomplete; start a new scan")
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()[0]
            if int(current) != offset:
                raise APIError("Checkpoint is in use by another scan")
            for row in rows:
                if db.execute("SELECT 1 FROM rows WHERE id=?", (row["id"],)).fetchone():
                    raise APIError("History repeated a transaction across pages; start a new scan")
                db.execute("INSERT INTO rows VALUES (?, ?)", (row["id"], _encoded(row)))
            values = {
                "offset": str(offset + len(rows)),
                "total": str(total),
                "anchor": _encoded({"offset": offset, "limit": page_size, "rows": _encoded(rows)}),
            }
            db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", values.items())
        offset += len(rows)
        expected = total
        print(f"Scanned {offset} of {total} transactions", file=sys.stderr)
    groups: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    excluded = 0
    included = []
    for (content,) in db.execute("SELECT value FROM rows ORDER BY id"):
        row = json.loads(content)
        if (
            row["category_id"] in scope["exclude_categories"]
            or any(start <= row["date"] <= end for start, end in scope["exclude_ranges"])
            or (
                scope["merchant"]
                and scope["merchant"].casefold() not in row["description"].casefold()
            )
        ):
            excluded += 1
            continue
        included.append(row)
        key = (row["account_id"], row["date"], row["amount"], row["description"].strip().casefold())
        groups[key].append(row["id"])
    candidates = [
        {
            "kind": "lookalike",
            "reason": (
                "Same account, date, signed amount, and normalized merchant; "
                "no source identity verified"
            ),
            "account_id": key[0],
            "date": key[1],
            "amount": key[2],
            "merchant": key[3],
            "transaction_ids": ids,
        }
        for key, ids in sorted(groups.items())
        if len(ids) > 1
    ]
    return {
        "scanned_count": offset,
        "total_count": expected,
        "included_count": offset - excluded,
        "excluded_count": excluded,
        "candidate_group_count": len(candidates),
        "candidate_transaction_count": sum(len(g["transaction_ids"]) for g in candidates),
        "verified_identity_group_count": 0,
        "identity_verification_available": False,
        "complete": True,
        "snapshot_consistent": False,
        "candidate_groups": candidates,
        "summary": summarize(included, candidates),
        "notice": (
            "Lookalikes are candidates, not proven duplicates. "
            "The list API supplies no verified source ID. "
            "Offset pagination is not a snapshot; independently inspect candidates before deletion."
        ),
    }
