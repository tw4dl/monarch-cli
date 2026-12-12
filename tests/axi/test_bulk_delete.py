import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from monarch_cli.main import app


def detail(key):
    return {
        "getTransaction": {
            "id": key,
            "account": {"id": "10"},
            "pending": False,
            "isSplitTransaction": False,
            "hasSplitTransactions": False,
        }
    }


@pytest.fixture
def client():
    account = {
        "id": "10",
        "currentBalance": 100,
        "isManual": True,
        "deactivatedAt": None,
        "type": {"name": "depository"},
        "subtype": {"name": "checking"},
    }
    return MagicMock(
        get_accounts=AsyncMock(return_value={"accounts": [account]}),
        get_account_history=AsyncMock(
            return_value=[{"accountId": "10", "date": "2026-01-01", "signedBalance": 100}]
        ),
        get_transaction_details=AsyncMock(
            side_effect=[
                detail("1"),
                detail("2"),
                {"getTransaction": None},
                {"getTransaction": None},
            ]
        ),
        gql_call=AsyncMock(
            return_value={
                "bulkDeleteTransactions": {"success": True, "affectedCount": 2, "errors": []}
            }
        ),
    )


def invoke(client, *args):
    with patch("monarch_cli.commands.transactions.get_authenticated_client", return_value=client):
        return CliRunner().invoke(app, ["transactions", "bulk-delete", *args, "--json"])


def test_exact(client):
    result = invoke(client, "1", "2", "--yes")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["verified"]
    client.gql_call.assert_awaited_once()
    assert client.gql_call.call_args.kwargs["variables"] == {
        "input": {
            "selectedTransactionIds": ["1", "2"],
            "isAllSelected": False,
            "expectedAffectedTransactionCount": 2,
        }
    }
    assert client.get_account_history.await_count == 2
    client.delete_transaction.assert_not_called()


@pytest.mark.parametrize(
    "args", [("1", "1", "--yes"), ("1",), ("1,2", "--yes"), ("1", "--yes", "--dry-run")]
)
def test_invalid(client, args):
    assert invoke(client, *args).exit_code == 2
    client.gql_call.assert_not_called()


def test_preview(client):
    assert invoke(client, "1", "2", "--dry-run").exit_code == 0
    client.gql_call.assert_not_called()


@pytest.mark.parametrize(
    "case", ["balance", "history", "partial", "timeout", "remaining", "errors"]
)
def test_uncertain(client, case):
    if case == "balance":
        before = client.get_accounts.return_value
        client.get_accounts.side_effect = [
            before,
            {"accounts": [dict(before["accounts"][0], currentBalance=99)]},
        ]
    if case == "history":
        client.get_account_history.side_effect = [client.get_account_history.return_value, []]
    if case == "partial":
        client.gql_call.return_value["bulkDeleteTransactions"]["affectedCount"] = 1
    if case == "timeout":
        client.gql_call.side_effect = TimeoutError()
    if case == "errors":
        client.gql_call.return_value["errors"] = ["failed"]
    if case == "remaining":
        client.get_transaction_details.side_effect = [
            detail("1"),
            detail("2"),
            detail("1"),
            {"getTransaction": None},
        ]
    result = invoke(client, "1", "2", "--yes")
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["error"]
    assert client.gql_call.await_count == 1
    assert client.get_account_history.await_count == 2


@pytest.mark.parametrize("case", ["split", "linked", "missing", "partial", "invalid_history"])
def test_hold(client, case):
    if case == "split":
        row = detail("1")
        row["getTransaction"]["isSplitTransaction"] = True
        client.get_transaction_details.side_effect = [row, detail("2")]
    if case == "linked":
        client.get_accounts.return_value["accounts"][0]["isManual"] = False
    if case == "missing":
        client.get_transaction_details.side_effect = [{}, detail("2")]
    if case == "partial":
        client.get_transaction_details.side_effect = [{"getTransaction": None}, detail("2")]
    if case == "invalid_history":
        client.get_account_history.return_value = None
    assert invoke(client, "1", "2", "--yes").exit_code != 0
    client.gql_call.assert_not_called()
