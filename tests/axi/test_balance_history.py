import json
from unittest.mock import AsyncMock, patch

import pytest
from typer.testing import CliRunner

from monarch_cli.main import app


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("MONARCH_CONFIG_DIR", str(tmp_path))
    mock = AsyncMock()
    mock.get_accounts.return_value = {
        "accounts": [
            {"id": key, "currentBalance": 10, "deactivatedAt": None, "displayName": key}
            for key in ["123", "456"]
        ]
    }
    mock.get_account_history.side_effect = lambda key: [
        {"accountId": str(key), "date": "2020-02-29", "signedBalance": 10}
    ]
    with patch("monarch_cli.commands.accounts.get_authenticated_client", return_value=mock):
        yield mock


def invoke(*args):
    return CliRunner().invoke(app, ["accounts", *args, "--json"])


def test_aliases(client, tmp_path):
    for name in ["history", "balance-history"]:
        assert json.loads(invoke(name, "123").stdout)[0]["signedBalance"] == 10
    path = tmp_path / "input.csv"
    path.write_text("date,amount\n2020-02-29,10\n")
    client.upload_account_balance_history.return_value = True
    for name in ["upload-history", "upload-balance-history"]:
        assert invoke(name, "123", str(path)).exit_code == 0


def test_all(client):
    for args in [[], ["123", "--all"]]:
        assert invoke("balance-history", *args).exit_code != 0
    client.get_accounts.assert_not_called()
    rows = json.loads(invoke("balance-history", "--all").stdout)
    assert [r["account_id"] for r in rows] == ["123", "456"]
    assert rows[0]["snapshots"][0]["signedBalance"] == 10


ROW = {"account_id": "123", "date": "2020-01-31", "amount": "7.00"}


def batch(tmp_path, rows, *flags, action="import"):
    path = tmp_path / "balances.json"
    path.write_text(json.dumps(rows))
    return invoke(action + "-balance-history", "--manifest", str(path), *flags)


@pytest.mark.parametrize("rows", [[], [ROW, ROW], [dict(ROW, amount="NaN")], [dict(ROW, date="x")]])
def test_invalid(client, tmp_path, rows):
    assert batch(tmp_path, rows, "--apply").exit_code != 0
    client.get_accounts.assert_not_called()


def test_preview_and_verify(client, tmp_path):
    assert json.loads(batch(tmp_path, [ROW]).stdout)["ready"] == 1
    assert batch(tmp_path, [ROW], action="verify").exit_code != 0
    existing = dict(ROW, date="2020-02-29", amount=10)
    assert batch(tmp_path, [existing], action="verify").exit_code == 0
    assert batch(tmp_path, [existing], "--apply").exit_code == 0
    conflict = dict(ROW, account_id="456", date="2020-02-29")
    assert batch(tmp_path, [ROW, conflict], "--apply").exit_code != 0
    client.upload_account_balance_history.assert_not_called()


@pytest.mark.parametrize("outcome", ["ok", "drift", "missing", "timeout"])
def test_guarded_apply(client, tmp_path, outcome):
    points = client.get_account_history.side_effect(123)
    client.get_account_history.side_effect = lambda _key: points

    async def upload(**kwargs):
        assert kwargs["account_id"] == "123"
        if outcome == "timeout":
            raise TimeoutError
        if outcome != "missing":
            points.append({"accountId": "123", "date": ROW["date"], "signedBalance": 7})
        if outcome == "drift":
            client.get_accounts.return_value["accounts"][0]["currentBalance"] = 9
        return True

    client.upload_account_balance_history.side_effect = upload
    result = batch(tmp_path, [ROW], "--apply")
    assert (result.exit_code == 0) == (outcome == "ok")
    repeated = batch(tmp_path, [ROW], "--apply")
    assert (repeated.exit_code == 0) == (outcome == "ok")
    client.upload_account_balance_history.assert_awaited_once()


@pytest.mark.parametrize("case", ["closed", "unknown", "latest", "empty", "wrong_id", "flags"])
def test_no_unsafe_writes(client, tmp_path, case):
    row = ROW
    flags = ["--apply"]
    if case == "closed":
        client.get_accounts.return_value["accounts"][0]["deactivatedAt"] = "2021-01-01"
    elif case == "unknown":
        row = dict(ROW, account_id="555")
    elif case == "latest":
        row = dict(ROW, date="2020-03-31")
    elif case == "empty":
        client.get_account_history.side_effect = lambda _key: []
    elif case == "wrong_id":
        client.get_account_history.side_effect = lambda _key: [{"accountId": "456"}]
    else:
        flags.append("--dry-run")
    assert batch(tmp_path, [row], *flags).exit_code != 0
    client.upload_account_balance_history.assert_not_called()
