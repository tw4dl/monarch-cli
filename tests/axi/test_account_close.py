import json
from unittest.mock import AsyncMock, patch

import pytest
from graphql import build_schema, graphql_sync
from typer.testing import CliRunner

from monarch_cli.main import app

OLD = "2020-01-03"
NEW = "2020-01-04"
SCHEMA = build_schema("""
type Query { ok: Boolean }
type Mutation {
  closeAccount(input: CloseInput!): Payload
  reopenAccount(input: OpenInput!): Payload
}
input CloseInput { accountId: ID!, closeDate: String! }
input OpenInput { accountId: ID! }
type Payload { success: Boolean }
""")


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setenv("MONARCH_CONFIG_DIR", str(tmp_path))
    row = {
        "id": "123",
        "isManual": True,
        "deactivatedAt": None,
        "displayName": "Test",
        "currentBalance": 9,
        "hideFromList": True,
        "hideTransactionsFromReports": False,
        "includeInNetWorth": True,
        "isHidden": False,
    }
    points = {"2020-01-01": 9}
    writes = []
    client = AsyncMock()
    client.get_accounts.return_value = {"accounts": [row]}
    client.get_account_history.side_effect = lambda _id: [
        {"accountId": "123", "date": d, "signedBalance": b} for d, b in points.items()
    ]

    async def gql(operation, graphql_query, variables):
        from graphql import print_ast, validate

        assert operation == graphql_query.definitions[0].name.value

        assert not validate(SCHEMA, graphql_query)
        if graphql_query.definitions[0].operation.value == "query":
            return graphql_sync(SCHEMA, print_ast(graphql_query), variable_values=variables).data
        data = variables["input"]
        writes.append(data)
        if "closeDate" in data:
            row.update(deactivatedAt=data["closeDate"], currentBalance=0)
            points[data["closeDate"]] = 0
            return {"closeAccount": {"success": True}}
        row.update(deactivatedAt=None)
        return {"reopenAccount": {"success": True}}

    client.gql_call.side_effect = gql
    with patch("monarch_cli.commands.accounts.get_authenticated_client", return_value=client):
        yield client, row, points, writes


def invoke(*args):
    return CliRunner().invoke(app, ["accounts", "close", "123", "--date", NEW, *args, "--json"])


def test_preview_close(account):
    _, row, _, writes = account
    assert json.loads(invoke("--dry-run").stdout)["status"] == "dry_run"
    assert not writes
    result = invoke("--yes")
    assert result.exit_code == 0, result.stdout
    assert writes == [{"accountId": "123", "closeDate": NEW}]
    assert row["hideFromList"]
    assert invoke("--yes").exit_code == 0
    assert len(writes) == 1


def test_correct_and_resume(account):
    client, row, points, writes = account
    row.update(deactivatedAt=OLD, currentBalance=0)
    points[OLD] = 0
    assert invoke("--yes").exit_code != 0
    assert invoke("--yes", "--expected-old-date", "2019-12-31").exit_code != 0
    assert not writes
    original = client.gql_call.side_effect

    async def fail(**kwargs):
        if "closeDate" in kwargs["variables"].get("input", {}):
            raise TimeoutError
        return await original(**kwargs)

    client.gql_call.side_effect = fail
    flags = ["--yes", "--expected-old-date", OLD]
    assert invoke(*flags).exit_code != 0
    assert writes == [{"accountId": "123"}]
    assert invoke("--yes").exit_code != 0
    client.gql_call.side_effect = original
    assert invoke(*flags, "--resume").exit_code == 0
    assert len(writes) == 2 and row["deactivatedAt"] == NEW


@pytest.mark.parametrize(
    "case", ["linked", "unsupported", "visibility", "prior", "cutoff", "balance"]
)
def test_fail_closed(account, case):
    client, row, points, writes = account
    original = client.gql_call.side_effect

    async def mutate(**kwargs):
        if case == "unsupported":
            return {}
        data = await original(**kwargs)
        if writes:
            if case == "visibility":
                row["hideFromList"] = False
            if case == "prior":
                points["2020-01-01"] = 2
            if case == "cutoff":
                points.pop(NEW)
            if case == "balance":
                row["currentBalance"] = 1
        return data

    client.gql_call.side_effect = mutate
    if case == "linked":
        row["isManual"] = False
    assert invoke("--yes").exit_code != 0
    assert len(writes) == (0 if case in ("linked", "unsupported") else 1)


def test_upload_cutoff_and_silent_omission(account, tmp_path):
    client, row, _, _ = account
    row.update(deactivatedAt=OLD + "T00:00:00Z")
    client.upload_account_balance_history.return_value = True
    path = tmp_path / "test.csv"
    for day in (OLD, NEW, "2020-01-02"):
        path.write_text(f"date,amount\n{day},1\n")
        result = CliRunner().invoke(
            app, ["accounts", "upload-balance-history", "123", str(path), "--json"]
        )
        assert result.exit_code != 0
        if day >= OLD:
            assert OLD in result.stdout + result.stderr
            client.upload_account_balance_history.assert_not_called()
    client.upload_account_balance_history.assert_awaited_once()


def test_lost_close_ack_is_reconciled_without_replay(account):
    client, _, _, writes = account
    original = client.gql_call.side_effect

    async def lost(**kwargs):
        result = await original(**kwargs)
        if writes:
            raise TimeoutError
        return result

    client.gql_call.side_effect = lost
    assert invoke("--yes").exit_code != 0
    assert invoke("--yes", "--resume").exit_code == 0
    assert len(writes) == 1


def test_resume_rejects_balance_drift(account):
    client, row, _, _ = account
    original = client.gql_call.side_effect

    async def lost(**kwargs):
        if kwargs["operation"] == "ManualLifecycle":
            raise TimeoutError
        return await original(**kwargs)

    client.gql_call.side_effect = lost
    assert invoke("--yes").exit_code != 0
    row["currentBalance"] = 45
    client.gql_call.side_effect = original
    assert invoke("--yes", "--resume").exit_code != 0


@pytest.mark.parametrize("denial", ["exception", "response"])
def test_disabled_introspection(account, tmp_path, denial):
    from gql.transport.exceptions import TransportQueryError

    client, row, points, writes = account
    row.update(deactivatedAt=OLD, currentBalance=0)
    points[OLD] = 0
    message = "Introspection queries are disabled for non-admin users."
    if denial == "exception":
        client.gql_call.side_effect = TransportQueryError(message)
    else:
        client.gql_call.side_effect = None
        client.gql_call.return_value = {"errors": [{"message": message}]}
    result = invoke("--expected-old-date", OLD, "--dry-run")
    assert result.exit_code == 1
    output = result.stdout + result.stderr
    assert "API_ERROR" in output and "INTROSPECTION_DISABLED" in output
    assert "monarch accounts show 123" in output
    assert "Monarch" in output and "Reopen" in output
    client.gql_call.assert_awaited_once()
    assert not writes and not (tmp_path / "account-close").exists()
