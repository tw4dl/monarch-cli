"""Read-only paginated candidate discovery."""

from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from ..core.adapter import get_authenticated_client
from ..core.duplicate_scan import scan_duplicates
from ..core.error_handler import handle_errors
from ..core.exceptions import ValidationError
from ..output import OutputFormat, output


def _range(start: str | None, end: str | None) -> None:
    try:
        for value in (start, end):
            if value and date.fromisoformat(value).isoformat() != value:
                raise ValueError
        if start and end and start > end:
            raise ValueError
    except ValueError as exc:
        raise ValidationError("Use YYYY-MM-DD dates with start no later than end") from exc


@handle_errors
def duplicates(
    start: Annotated[str | None, typer.Option("-s", "--start", help="Inclusive start date")] = None,
    end: Annotated[str | None, typer.Option("-e", "--end", help="Inclusive end date")] = None,
    account: Annotated[
        list[str] | None, typer.Option("-a", "--account", help="Account ID, repeatable")
    ] = None,
    category: Annotated[
        list[str] | None, typer.Option("-c", "--category", help="Category ID, repeatable")
    ] = None,
    search: Annotated[str | None, typer.Option("--search", help="API merchant/text search")] = None,
    merchant: Annotated[
        str | None, typer.Option("--merchant", help="Case-insensitive merchant substring")
    ] = None,
    exclude_category: Annotated[
        list[str] | None, typer.Option("--exclude-category", help="Skip category ID, repeatable")
    ] = None,
    exclude_range: Annotated[
        list[str] | None,
        typer.Option("--exclude-range", help="Skip inclusive START:END dates, repeatable"),
    ] = None,
    page_size: Annotated[
        int,
        typer.Option(
            "--page-size", min=1, max=1000, help="Rows per request; each page has its own timeout"
        ),
    ] = 500,
    checkpoint: Annotated[
        Path | None,
        typer.Option("--checkpoint", help="Private SQLite checkpoint; contains transaction data"),
    ] = None,
    resume: Annotated[
        bool, typer.Option("--resume", help="Resume checkpoint with the same scope filters")
    ] = False,
    format: Annotated[
        OutputFormat | None, typer.Option("-f", "--format", help="Output format")
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output compact candidate groups as JSON")
    ] = False,
) -> None:
    """Scan lookalikes without changing transactions. Matches are not proof of duplication."""
    _range(start, end)
    ranges = []
    for value in exclude_range or []:
        bounds = value.split(":")
        if len(bounds) != 2 or not all(bounds):
            raise ValidationError("--exclude-range requires START:END dates")
        _range(*bounds)
        ranges.append(bounds)
    if resume and checkpoint is None:
        raise ValidationError("--resume requires --checkpoint FILE")
    scope = {
        "visibility": "all_transactions",
        "start": start,
        "end": end,
        "accounts": sorted(set(account or [])),
        "categories": sorted(set(category or [])),
        "search": search,
        "merchant": merchant,
        "exclude_categories": sorted(set(exclude_category or [])),
        "exclude_ranges": sorted(ranges),
    }
    data = scan_duplicates(
        get_authenticated_client(),
        scope=scope,
        page_size=page_size,
        checkpoint=checkpoint,
        resume=resume,
    )
    output(data, OutputFormat.JSON if json_output else format)
