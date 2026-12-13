"""Resolve only explicit account lifecycle operations from the server's schema."""

from collections.abc import Callable
from typing import Any

from graphql import (
    build_client_schema,
    get_introspection_query,
    get_named_type,
    is_input_object_type,
    is_object_type,
    parse,
    validate,
)

from .async_utils import run_api_call
from .exceptions import APIError


def operations(client: Any, key: str, target: str, reopen: bool) -> dict[str, Callable[[], None]]:
    """Validate both mutations before reopening. Never probe support with a write."""
    query = parse(get_introspection_query(descriptions=False))
    raw = run_api_call(
        lambda: client.gql_call(operation="IntrospectionQuery", graphql_query=query, variables={})
    )
    unsupported = "Cannot verify Monarch account closure operations. No changes made."
    try:
        schema = build_client_schema(raw)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise APIError(unsupported) from exc
    if not schema.mutation_type:
        raise APIError(unsupported)
    fields = schema.mutation_type.fields

    def prepare(names: tuple[str, ...], closing: bool) -> Callable[[], None]:
        name = next((n for n in names if n in fields), None)
        if not name:
            raise APIError(unsupported)
        field = fields[name]
        arg = field.args.get("input")
        if arg is None:
            raise APIError(unsupported)
        input_type = get_named_type(arg.type)
        if not is_input_object_type(input_type):
            raise APIError(unsupported)
        keys = input_type.fields.keys() & {"id", "accountId"}
        if len(keys) != 1:
            raise APIError(unsupported)
        data = {keys.pop(): key}
        if closing:
            dates = input_type.fields.keys() & {
                "date",
                "closeDate",
                "closedAt",
                "deactivatedAt",
                "deactivationDate",
                "closedDate",
            }
            if len(dates) != 1:
                raise APIError(unsupported)
            data[dates.pop()] = target
        payload = get_named_type(field.type)
        selection = ""
        if is_object_type(payload):
            selection = "{ __typename"
            if "success" in payload.fields:
                selection += " success"
            if "errors" in payload.fields:
                selection += " errors { __typename }"
            selection += " }"
        document = parse(
            f"mutation ManualLifecycle($input: {arg.type}) {{{name}(input: $input) {selection} }}"
        )
        from graphql import get_variable_values

        variables = {"input": data}
        errors = validate(schema, document)
        operation = document.definitions[0]
        if errors or isinstance(
            get_variable_values(schema, getattr(operation, "variable_definitions", ()), variables),
            list,
        ):
            raise APIError(unsupported)

        def send() -> None:
            result = run_api_call(
                lambda: client.gql_call(
                    operation="ManualLifecycle", graphql_query=document, variables=variables
                ),
                max_retries=0,
            )
            value = (
                result.get(name) if isinstance(result, dict) and not result.get("errors") else None
            )
            if value is not True and not (
                isinstance(value, dict)
                and value
                and not value.get("errors")
                and value.get("success", True) is True
            ):
                raise APIError("Monarch did not confirm the account change.")

        return send

    actions = {"close": prepare(("closeAccount", "deactivateAccount"), True)}
    if reopen:
        actions["reopen"] = prepare(("reopenAccount", "reactivateAccount"), False)
    return actions
