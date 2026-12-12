"""Bounded read-only scans, durable resume, and conservative matching."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from monarch_cli.main import app


def row(identity, merchant="Shop", **extra):
    return {
        "id": identity,
        "date": "2026-01-01",
        "amount": -10,
        "account": {"id": "a"},
        "category": {"id": "c"},
        "merchant": {"name": merchant},
        "plaidName": "Shop",
        **extra,
    }


def page(rows, total):
    return {"allTransactions": {"results": rows, "totalCount": total}}


def invoke(client, words):
    with (
        patch("monarch_cli.commands.transactions.get_authenticated_client", return_value=client),
        patch("monarch_cli.commands.duplicate_scan.get_authenticated_client", return_value=client),
    ):
        return CliRunner().invoke(app, ["transactions", *words, "--json"])


def test_scan_pages_with_timeout_per_page_and_compact_candidates():
    client = MagicMock(
        get_transactions=AsyncMock(side_effect=[page([row("1")], 2), page([row("2")], 2)])
    )
    result = invoke(client, ["duplicates", "--page-size", "1000"])
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)
    assert data["scanned_count"] == 2
    assert data["candidate_group_count"] == 1
    assert data["verified_identity_group_count"] == 0
    assert data["identity_verification_available"] is False
    assert data["candidate_groups"][0]["transaction_ids"] == ["1", "2"]
    assert [call.kwargs["offset"] for call in client.get_transactions.call_args_list] == [0, 1]


def test_resume_after_failure_does_not_restart_scan(tmp_path):
    checkpoint = tmp_path / "scan.sqlite"
    client = MagicMock(
        get_transactions=AsyncMock(side_effect=[page([row("1")], 2), TimeoutError()])
    )
    result = invoke(client, ["duplicates", "--checkpoint", str(checkpoint), "--page-size", "1"])
    assert result.exit_code == 1
    client.get_transactions = AsyncMock(side_effect=[page([row("1")], 2), page([row("2")], 2)])
    result = invoke(
        client, ["duplicates", "--checkpoint", str(checkpoint), "--resume", "--page-size", "1"]
    )
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["scanned_count"] == 2
    assert [call.kwargs["offset"] for call in client.get_transactions.call_args_list] == [0, 1]


@pytest.mark.parametrize("second", [page([row("1")], 2), page([], 2), page([row("2")], 3), {}])
def test_incomplete_or_changed_pages_fail(second):
    client = MagicMock(get_transactions=AsyncMock(side_effect=[page([row("1")], 2), second]))
    result = invoke(client, ["duplicates", "--page-size", "1"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] is True


def test_filters_and_exclusions():
    client = MagicMock(
        get_transactions=AsyncMock(
            return_value=page([row("1"), row("2"), row("3", category={"id": "skip"})], 3)
        )
    )
    result = invoke(
        client,
        [
            "duplicates",
            "--start",
            "2026-01-01",
            "--end",
            "2026-01-31",
            "--account",
            "a",
            "--category",
            "c",
            "--search",
            "Shop",
            "--merchant",
            "shop",
            "--exclude-category",
            "skip",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["excluded_count"] == 1
    assert client.get_transactions.call_args.kwargs["category_ids"] == ["c"]
    assert client.get_transactions.call_args.kwargs["search"] == "Shop"
    result = invoke(client, ["duplicates", "--exclude-range", "2026-01-01:2026-01-02"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["candidate_group_count"] == 0


@pytest.mark.parametrize(
    "words",
    [
        ["duplicates", "--page-size", "0"],
        ["duplicates", "--page-size", "1001"],
        ["duplicates", "--start", "bad"],
        ["duplicates", "--start", "2026-02-01", "--end", "2026-01-01"],
        ["duplicates", "--exclude-range", "bad"],
        ["duplicates", "--resume"],
        ["list", "--limit", "1001"],
    ],
)
def test_validation_before_auth(words):
    with patch("monarch_cli.commands.transactions.get_authenticated_client") as auth:
        result = CliRunner().invoke(app, ["transactions", *words, "--json"])
    assert result.exit_code == 2, result.stdout
    auth.assert_not_called()


def test_list_page_info_is_opt_in():
    client = MagicMock(get_transactions=AsyncMock(return_value=page([row("1")], 3)))
    result = invoke(client, ["list", "--limit", "1000", "--page-info"])
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)
    assert data["pagination"] == {
        "offset": 0,
        "count": 1,
        "total_count": 3,
        "next_offset": 1,
        "has_more": True,
    }
    assert isinstance(json.loads(invoke(client, ["list"]).stdout), list)


def test_empty_scan_is_definitive():
    client = MagicMock(get_transactions=AsyncMock(return_value=page([], 0)))
    result = invoke(client, ["duplicates"])
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)
    assert data["complete"] is True
    assert data["total_count"] == data["scanned_count"] == 0
    assert data["candidate_groups"] == []


def test_resume_rejects_scope_changes_and_boundary_drift(tmp_path):
    checkpoint = tmp_path / "scan.sqlite"
    client = MagicMock(get_transactions=AsyncMock(return_value=page([row("1")], 1)))
    assert invoke(client, ["duplicates", "--checkpoint", str(checkpoint)]).exit_code == 0
    assert checkpoint.stat().st_mode & 0o777 == 0o600
    result = invoke(
        client, ["duplicates", "--checkpoint", str(checkpoint), "--resume", "--account", "other"]
    )
    assert result.exit_code == 2
    client.get_transactions = AsyncMock(return_value=page([row("changed")], 1))
    result = invoke(client, ["duplicates", "--checkpoint", str(checkpoint), "--resume"])
    assert result.exit_code == 1
    assert "changed" in json.loads(result.stdout)["message"].lower()


def test_checkpoint_is_never_overwritten(tmp_path):
    checkpoint = tmp_path / "keep"
    checkpoint.write_text("original")
    client = MagicMock()
    result = invoke(client, ["duplicates", "--checkpoint", str(checkpoint)])
    assert result.exit_code == 2
    assert checkpoint.read_text() == "original"
    client.get_transactions.assert_not_called()


def test_list_last_page_metadata():
    client = MagicMock(get_transactions=AsyncMock(return_value=page([row("1")], 3)))
    result = invoke(client, ["list", "--offset", "2", "--page-info"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["pagination"]["next_offset"] is None


def test_scan_separates_request_budgets():
    from monarch_cli.core import duplicate_scan
    from monarch_cli.core.async_utils import run_api_call

    client = MagicMock(
        get_transactions=AsyncMock(side_effect=[page([row("1")], 2), page([row("2")], 2)])
    )
    with patch.object(duplicate_scan, "run_api_call", wraps=run_api_call) as calls:
        result = invoke(client, ["duplicates", "--page-size", "1"])
    assert result.exit_code == 0
    assert calls.call_count == 2


def test_scan_uses_both_date_bounds_and_all_visibility():
    client = MagicMock(get_transactions=AsyncMock(return_value=page([], 0)))
    result = invoke(client, ["duplicates", "--start", "2026-01-01"])
    assert result.exit_code == 0
    kwargs = client.get_transactions.call_args.kwargs
    assert kwargs["start_date"] == "2026-01-01"
    assert kwargs["end_date"] == "9999-12-31"
    assert kwargs["transaction_visibility"] == "all_transactions"
    result = invoke(client, ["duplicates", "--end", "2026-01-01"])
    assert result.exit_code == 0
    assert client.get_transactions.call_args.kwargs["start_date"] == "0001-01-01"


def test_summary_counts_do_not_expose_financial_values():
    client = MagicMock(
        get_transactions=AsyncMock(return_value=page([row("1"), row("2"), row("3", "Other")], 3))
    )
    result = invoke(client, ["duplicates"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["summary"]["by_account"]["a"] == {
        "rows": 3,
        "candidate_rows": 2,
        "candidate_groups": 1,
        "possible_extra_rows": 1,
    }
    assert data["summary"]["by_category"]["c"]["rows"] == 3
    assert data["summary"]["by_year"]["2026"]["candidate_groups"] == 1
    assert data["summary"]["by_evidence"]["lookalike"]["candidate_rows"] == 2
    assert "Shop" not in json.dumps(data["summary"])
    assert "amount" not in json.dumps(data["summary"])
    assert data["candidate_groups"][0]["reason"]
