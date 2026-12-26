"""Monarch transaction attachments via the December 2026 web S3 workflow."""

import json
import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from graphql import parse

from .exceptions import APIError
from .responses import complete_ids

SIGN = parse("""mutation Common_GetTransactionAttachmentUploadPresignedPost (
 $input:GetTransactionAttachmentUploadPresignedPostInput!){
 getTransactionAttachmentUploadPresignedPost(input:$input){
 presignedPost{url fields storageProviderId} errors{message}}
}""")
CREATE = parse("""mutation Common_CreateTransactionAttachment (
 $input:CreateTransactionAttachmentInput!){
 createTransactionAttachment(input:$input){
 attachment{id filename extension sizeBytes originalAssetUrl} errors{message}}
}""")
HOST = "monarch-prod-household-files.s3.us-east-2.amazonaws.com"


async def sign(client: Any, transaction_id: str, extension: str) -> dict[str, Any]:
    reply = await client.gql_call(
        operation="Common_GetTransactionAttachmentUploadPresignedPost",
        graphql_query=SIGN,
        variables={"input": {"transactionId": transaction_id, "extension": extension}},
    )
    data = reply.get("getTransactionAttachmentUploadPresignedPost") or {}
    post = data.get("presignedPost")
    if (
        reply.get("errors")
        or data.get("errors")
        or not isinstance(post, dict)
        or not post.get("storageProviderId")
    ):
        raise APIError("Monarch could not authorize the attachment. No file sent.")
    return post


async def send_file(url: str, fields: dict[str, str], filename: str, content: bytes) -> None:
    form = aiohttp.FormData()
    for k, v in fields.items():
        form.add_field(k, v)
    form.add_field(
        "file",
        content,
        filename=filename,
        content_type=mimetypes.guess_type(filename)[0] or "application/octet-stream",
    )
    async with (
        aiohttp.ClientSession(
            headers={"User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0"},
            timeout=aiohttp.ClientTimeout(total=90),
        ) as session,
        session.post(url, data=form, allow_redirects=False) as response,
    ):
        if response.status not in (200, 201, 204):
            raise APIError(
                f"Attachment storage returned HTTP {response.status}. File was not linked."
            )


async def upload_attachment(
    client: Any, transaction_id: str, file_content: bytes, filename: str
) -> dict[str, Any]:
    path = Path(filename)
    ext = path.suffix[1:]
    if not ext or not file_content or path.name != filename:
        raise APIError("Use a nonempty file with a filename and extension.")
    post = await sign(client, transaction_id, ext)
    url = post.get("url")
    if not isinstance(url, str) or urlsplit(url).scheme != "https" or urlsplit(url).netloc != HOST:
        raise APIError("Unexpected Monarch storage destination. No file sent.")
    try:
        fields = json.loads(post["fields"])
    except (KeyError, ValueError, TypeError) as exc:
        raise APIError("Invalid signed upload fields.") from exc
    if (
        not isinstance(fields, dict)
        or not fields.get("key")
        or not fields.get("policy")
        or "file" in fields
        or not all(isinstance(v, str) for v in fields.values())
    ):
        raise APIError("Invalid signed upload fields.")
    await send_file(url, fields, filename, file_content)
    metadata = {"filename": path.stem, "extension": ext, "sizeBytes": len(file_content)}
    payload = {
        **metadata,
        "transactionId": transaction_id,
        "storageProvider": "s3",
        "storageProviderId": post["storageProviderId"],
    }
    reply = await client.gql_call(
        operation="Common_CreateTransactionAttachment",
        graphql_query=CREATE,
        variables={"input": payload},
    )
    data = reply.get("createTransactionAttachment") or {}
    item = data.get("attachment") or {}
    error = "Attachment could not be verified. Check receipts list before retrying."
    if reply.get("errors") or data.get("errors") or not item.get("id"):
        raise APIError(error)
    details = await client.get_transaction_details(
        transaction_id=transaction_id, redirect_posted=False
    )
    row = details.get("getTransaction") or {}
    expected = {**metadata, "id": item["id"]}
    if (
        details.get("errors")
        or row.get("id") != transaction_id
        or not any(
            all(a.get(k) == v for k, v in expected.items()) for a in row.get("attachments") or []
        )
    ):
        raise APIError(error)
    return {
        "addTransactionAttachment": {"attachment": {**item, "filename": filename}, "errors": []}
    }


DELETE = parse("""mutation Web_TransactionDrawerDeleteAttachment($id:UUID!){
 deleteTransactionAttachment(id:$id){deleted}
}""")


async def remove_attachment(client: Any, transaction_id: str, attachment_id: str) -> None:
    async def read() -> set[str]:
        result = await client.get_transaction_details(
            transaction_id=transaction_id, redirect_posted=False
        )
        row = result.get("getTransaction") or {}
        files = row.get("attachments")
        if row.get("id") != transaction_id or not isinstance(files, list) or result.get("errors"):
            raise APIError("Cannot verify the transaction attachments.")
        return complete_ids(row, "attachments")

    before = await read()
    if attachment_id not in before:
        raise APIError("Attachment does not belong to this transaction.")
    result = await client.gql_call(
        operation="Web_TransactionDrawerDeleteAttachment",
        graphql_query=DELETE,
        variables={"id": attachment_id},
    )
    payload = result.get("deleteTransactionAttachment") if isinstance(result, dict) else None
    if (
        not isinstance(payload, dict)
        or result.get("errors")
        or payload.get("deleted") is not True
        or await read() != before - {attachment_id}
    ):
        raise APIError("Could not confirm removal. Inspect receipts list before retrying.")
