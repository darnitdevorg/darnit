"""Tree-sitter queries for Go discovery."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..parsing import make_query

# ---------------------------------------------------------------------------
# Entry point queries
# ---------------------------------------------------------------------------

#: HTTP handler registration: ``http.HandleFunc("/path", handler)`` and
#: chi/gorilla ``r.Get("/path", ...)``. We accept any
#: ``(obj.method(string, ...))`` shape and filter by ``method`` in the
#: extractor.
#: Captures: @obj @method @path @whole
GO_SELECTOR_STRING_ARG_CALL = make_query(
    "go",
    """
(call_expression
  function: (selector_expression
    operand: (identifier) @obj
    field: (field_identifier) @method)
  arguments: (argument_list
    .
    (interpreted_string_literal) @path)) @whole
""",
)

# ---------------------------------------------------------------------------
# Data store queries
# ---------------------------------------------------------------------------

#: sql.Open, sqlx.Open, gorm.Open with driver string as first argument.
#: Same shape as GO_SELECTOR_STRING_ARG_CALL but captured with a different
#: intent to distinguish data store calls from route registrations.
GO_SQL_OPEN = make_query(
    "go",
    """
(call_expression
  function: (selector_expression
    operand: (identifier) @pkg
    field: (field_identifier) @method)
  arguments: (argument_list
    .
    (interpreted_string_literal) @driver)) @whole
""",
)

# ---------------------------------------------------------------------------
# Import queries
# ---------------------------------------------------------------------------

GO_IMPORTS = make_query(
    "go",
    """
(import_spec
  path: (interpreted_string_literal) @path)
""",
)

# ---------------------------------------------------------------------------
# Call graph queries
# ---------------------------------------------------------------------------

GO_FUNCTION_DEFINITION = make_query(
    "go",
    """
(function_declaration
  name: (identifier) @func_name) @whole
""",
)

# ---------------------------------------------------------------------------
# Cobra CLI command queries (feature 014-cobra-threat-model)
# ---------------------------------------------------------------------------

#: Match ``cobra.Command{Use: "...", RunE: ..., ...}`` composite literals.
#:
#: Captures the whole literal plus the ``cobra``/``Command`` type identifiers
#: so the extractor can confirm we're looking at cobra (and not a struct
#: in another package that happens to be named ``Command``). The Python
#: extractor walks the literal's ``literal_value`` children to extract
#: ``Use:``, ``Short:``, ``Long:``, ``RunE:``/``Run:`` field values.
#: Captures: @pkg @typename @body @whole
GO_COBRA_COMMAND_LITERAL = make_query(
    "go",
    """
(composite_literal
  type: (qualified_type
    package: (package_identifier) @pkg
    name: (type_identifier) @typename)
  body: (literal_value) @body) @whole
""",
)

#: Match ``func New() *cobra.Command { ... }``-style command constructors.
#:
#: Used as a coarse fallback for projects that wrap a command literal
#: inside a New-style factory and want the function itself surfaced as
#: an entry point (matched on by name). Deduplicated against
#: GO_COBRA_COMMAND_LITERAL captures by (file, line) — the literal wins
#: because it carries the Use: text.
#: Captures: @func_name @pkg @typename @whole
GO_COBRA_NEW_FUNC = make_query(
    "go",
    """
(function_declaration
  name: (identifier) @func_name
  result: (pointer_type
    (qualified_type
      package: (package_identifier) @pkg
      name: (type_identifier) @typename))) @whole
""",
)

# ---------------------------------------------------------------------------
# Phase 2 Go CLI, gRPC, and Message Consumer queries (issue #262)
# ---------------------------------------------------------------------------

#: Match ``cli.App{...}`` and ``cli.Command{...}`` composite literals for
#: ``github.com/urfave/cli`` (v1/v2/v3). Nested slice-elided ``Commands`` /
#: ``Subcommands`` literals are walked recursively by the Python extractor.
#: Captures: @pkg @typename @body @whole
GO_URFAVE_CLI_LITERAL = make_query(
    "go",
    """
(composite_literal
  type: (qualified_type
    package: (package_identifier) @pkg
    name: (type_identifier) @typename)
  body: (literal_value) @body) @whole
""",
)

#: Match ``kingpin.New("name", ...)`` and ``app.Command("name", ...)`` calls
#: for ``alecthomas/kingpin``. Using ``operand: (_)`` supports chained calls
#: such as ``app.Command("post", ...).Action(...)`` and nested clauses.
#: Captures: @obj @method @name @whole
GO_KINGPIN_COMMAND = make_query(
    "go",
    """
(call_expression
  function: (selector_expression
    operand: (_) @obj
    field: (field_identifier) @method)
  arguments: (argument_list
    .
    (interpreted_string_literal) @name)) @whole
""",
)

#: Match ``grpc.NewServer(opts...)`` calls.
#: Captures: @pkg @method @args @whole
GO_GRPC_SERVER = make_query(
    "go",
    """
(call_expression
  function: (selector_expression
    operand: (identifier) @pkg
    field: (field_identifier) @method)
  arguments: (argument_list) @args) @whole
""",
)

#: Match ``pb.Register<Service>Server(s, srv)`` or bare
#: ``Register<Service>Server(s, srv)`` service registrations.
#: Captures: @pkg (optional) @func_name @args @whole
GO_GRPC_REGISTER_SERVICE = make_query(
    "go",
    """
[
  (call_expression
    function: (selector_expression
      operand: (_) @pkg
      field: (field_identifier) @func_name)
    arguments: (argument_list) @args) @whole
  (call_expression
    function: (identifier) @func_name
    arguments: (argument_list) @args) @whole
]
""",
)

#: Match selector call expressions for Go message consumer registrations
#: (Kafka, NATS, AWS SQS, Google Pub/Sub). Filtered by import gating and
#: transport-specific method names in Python.
#: Captures: @obj @method @args @whole
GO_MESSAGE_CONSUMER = make_query(
    "go",
    """
(call_expression
  function: (selector_expression
    operand: (_) @obj
    field: (field_identifier) @method)
  arguments: (argument_list) @args) @whole
""",
)


@dataclass(frozen=True)
class GoQuery:
    id: str
    query: Any
    intent: str
    mitigation_hint: str = ""


QUERY_REGISTRY: dict[str, GoQuery] = {
    "go.entry.selector_string_arg": GoQuery(
        id="go.entry.selector_string_arg",
        query=GO_SELECTOR_STRING_ARG_CALL,
        intent="decorator",
    ),
    "go.entry.cobra_command_literal": GoQuery(
        id="go.entry.cobra_command_literal",
        query=GO_COBRA_COMMAND_LITERAL,
        intent="decorator",
        mitigation_hint=(
            "Treat each cobra subcommand as an externally-reachable surface; "
            "validate inputs, scope side effects, and document permissions."
        ),
    ),
    "go.entry.cobra_new_func": GoQuery(
        id="go.entry.cobra_new_func",
        query=GO_COBRA_NEW_FUNC,
        intent="decorator",
        mitigation_hint=(
            "Cobra command constructor — verify the returned Command's "
            "RunE/Run dispatches to safely-validated logic."
        ),
    ),
    "go.entry.urfave_cli_literal": GoQuery(
        id="go.entry.urfave_cli_literal",
        query=GO_URFAVE_CLI_LITERAL,
        intent="decorator",
        mitigation_hint=(
            "Treat each urfave/cli command and lifecycle hook (Before/After/Action) "
            "as an externally-reachable CLI surface; validate arguments and scope side effects."
        ),
    ),
    "go.entry.kingpin_command": GoQuery(
        id="go.entry.kingpin_command",
        query=GO_KINGPIN_COMMAND,
        intent="decorator",
        mitigation_hint=(
            "Treat each kingpin command and Action handler as an externally-reachable "
            "CLI surface; validate arguments/flags and scope side effects."
        ),
    ),
    "go.entry.grpc_server": GoQuery(
        id="go.entry.grpc_server",
        query=GO_GRPC_SERVER,
        intent="decorator",
        mitigation_hint=(
            "Verify gRPC server TLS credentials and authentication/authorization "
            "interceptors are enforced for all registered services."
        ),
    ),
    "go.entry.grpc_register_service": GoQuery(
        id="go.entry.grpc_register_service",
        query=GO_GRPC_REGISTER_SERVICE,
        intent="decorator",
        mitigation_hint=(
            "gRPC service registration exposes remote RPC methods; verify "
            "per-method authentication, authorization, and protobuf input validation."
        ),
    ),
    "go.entry.message_consumer": GoQuery(
        id="go.entry.message_consumer",
        query=GO_MESSAGE_CONSUMER,
        intent="decorator",
        mitigation_hint=(
            "Message consumer processes asynchronous broker payloads; verify message "
            "authenticity, schema validation, idempotency/replay protection, and error handling."
        ),
    ),
    "go.datastore.sql_open": GoQuery(
        id="go.datastore.sql_open",
        query=GO_SQL_OPEN,
        intent="constructor_call",
    ),
    "go.imports": GoQuery(
        id="go.imports",
        query=GO_IMPORTS,
        intent="import",
    ),
    "go.structure.function_def": GoQuery(
        id="go.structure.function_def",
        query=GO_FUNCTION_DEFINITION,
        intent="structural",
    ),
}


__all__ = [
    "GO_SELECTOR_STRING_ARG_CALL",
    "GO_SQL_OPEN",
    "GO_IMPORTS",
    "GO_FUNCTION_DEFINITION",
    "GO_COBRA_COMMAND_LITERAL",
    "GO_COBRA_NEW_FUNC",
    "GO_URFAVE_CLI_LITERAL",
    "GO_KINGPIN_COMMAND",
    "GO_GRPC_SERVER",
    "GO_GRPC_REGISTER_SERVICE",
    "GO_MESSAGE_CONSUMER",
    "GoQuery",
    "QUERY_REGISTRY",
]
