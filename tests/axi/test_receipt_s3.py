from unittest.mock import AsyncMock, patch

import pytest

from monarch_cli.core.attachment_api import upload_attachment
from monarch_cli.core.exceptions import APIError


@pytest.mark.asyncio
async def test_current_attachment_flow():
    client = AsyncMock()
    post = {
        "url": "https://monarch-prod-household-files.s3.us-east-2.amazonaws.com/",
        "fields": '{"key":"object","policy":"signed"}',
        "storageProviderId": "obj",
    }
    client.gql_call.side_effect = [
        {"getTransactionAttachmentUploadPresignedPost": {"presignedPost": post}},
        {
            "createTransactionAttachment": {
                "attachment": {"id": "A", "filename": "a.b", "extension": "jpg", "sizeBytes": 3}
            }
        },
        {
            "getTransaction": {
                "id": "123",
                "attachments": [{"id": "A", "filename": "a.b", "extension": "jpg", "sizeBytes": 3}],
            }
        },
    ]
    client.get_transaction_details.return_value = {
        "getTransaction": {
            "id": "123",
            "attachments": [{"id": "A", "filename": "a.b", "extension": "jpg", "sizeBytes": 3}],
        }
    }
    with patch("monarch_cli.core.attachment_api.send_file", new_callable=AsyncMock) as send:
        result = await upload_attachment(client, "123", b"abc", "a.b.jpg")
    send.assert_awaited_once()
    assert client.gql_call.await_args_list[0].kwargs["variables"]["input"] == {
        "transactionId": "123",
        "extension": "jpg",
    }
    assert client.gql_call.await_args_list[1].kwargs["variables"]["input"] == {
        "transactionId": "123",
        "extension": "jpg",
        "filename": "a.b",
        "sizeBytes": 3,
        "storageProvider": "s3",
        "storageProviderId": "obj",
    }
    assert result["addTransactionAttachment"]["attachment"]["filename"] == "a.b.jpg"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["https://evil.example", "http://monarch-prod-household-files.s3.us-east-2.amazonaws.com", ""],
)
async def test_reject_bad_destination(url):
    client = AsyncMock()
    client.gql_call.return_value = {
        "getTransactionAttachmentUploadPresignedPost": {
            "presignedPost": {
                "url": url,
                "fields": '{"key":"k","policy":"p"}',
                "storageProviderId": "obj",
            }
        }
    }
    with pytest.raises(APIError):
        await upload_attachment(client, "123", b"abc", "receipt.jpg")
    assert client.gql_call.await_count == 1


@pytest.mark.asyncio
async def test_remove_only_matching_id():
    from monarch_cli.core.attachment_api import remove_attachment

    client = AsyncMock()
    row = {"id": "123", "attachments": [{"id": "a"}, {"id": "b"}]}
    client.get_transaction_details.return_value = {"getTransaction": row}
    with pytest.raises(APIError):
        await remove_attachment(client, "123", "wrong")
    client.gql_call.assert_not_called()
    client.get_transaction_details.side_effect = [
        {"getTransaction": row},
        {"getTransaction": {**row, "attachments": [{"id": "b"}]}},
    ]
    client.gql_call.return_value = {"deleteTransactionAttachment": {"deleted": True}}
    await remove_attachment(client, "123", "a")
    assert client.gql_call.await_args.kwargs["variables"] == {"id": "a"}


@pytest.mark.asyncio
async def test_no_registration_after_failed_storage():
    client = AsyncMock()
    post = {
        "url": "https://monarch-prod-household-files.s3.us-east-2.amazonaws.com/",
        "fields": '{"key":"object","policy":"signed"}',
        "storageProviderId": "obj",
    }
    client.gql_call.return_value = {
        "getTransactionAttachmentUploadPresignedPost": {"presignedPost": post}
    }
    with (
        patch("monarch_cli.core.attachment_api.send_file", side_effect=APIError("failed")),
        pytest.raises(APIError),
    ):
        await upload_attachment(client, "123", b"abc", "receipt.jpeg")
    assert client.gql_call.await_count == 1


@pytest.mark.asyncio
async def test_bad_post_fields_do_not_send_file():
    client = AsyncMock()
    post = {
        "url": "https://monarch-prod-household-files.s3.us-east-2.amazonaws.com/",
        "fields": "invalid",
        "storageProviderId": "obj",
    }
    client.gql_call.return_value = {
        "getTransactionAttachmentUploadPresignedPost": {"presignedPost": post}
    }
    with patch("monarch_cli.core.attachment_api.send_file") as send, pytest.raises(APIError):
        await upload_attachment(client, "123", b"abc", "receipt.jpeg")
    send.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        {"deleteTransactionAttachment": {"deleted": "false"}},
        {"deleteTransactionAttachment": {"deleted": True}, "errors": [{"message": "failed"}]},
    ],
)
async def test_remove_requires_confirmation(reply):
    from monarch_cli.core.attachment_api import remove_attachment

    client = AsyncMock()
    client.get_transaction_details.side_effect = [
        {"getTransaction": {"id": "123", "attachments": [{"id": "a"}]}},
        {"getTransaction": {"id": "123", "attachments": []}},
    ]
    client.gql_call.return_value = reply
    with pytest.raises(APIError):
        await remove_attachment(client, "123", "a")


def test_remove_requires_yes():
    from typer.testing import CliRunner

    from monarch_cli.main import app

    with patch("monarch_cli.commands.receipts.get_authenticated_client") as auth:
        result = CliRunner().invoke(app, ["receipts", "remove", "123", "a", "--json"])
    assert result.exit_code == 2
    auth.assert_not_called()
