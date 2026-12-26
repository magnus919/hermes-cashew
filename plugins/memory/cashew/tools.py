"""Tool-surface helpers for the Cashew memory provider.

This module owns:
  - CASHEW_QUERY_SCHEMA (dict): OpenAI-style tool schema for the cashew_query tool.
  - CASHEW_EXTRACT_SCHEMA (dict): OpenAI-style tool schema for the cashew_extract
    tool (synchronous, bypasses the sync queue).
  - build_success_envelope / build_error_envelope: pure functions that return
    json.dumps(...) strings for handle_tool_call to return.
  - build_extract_success_envelope / build_extract_error_envelope: return JSON
    strings in shape {ok/tool/new_nodes/new_edges} (success) or {ok/tool/error}
    (error).

Contract:
  - Success envelope fields: ok=True, tool, query, context, node_count.
  - Error envelope fields: ok=False, tool, error, query.
  - Error messages are GENERIC ("cashew recall failed", "unknown tool").
    Exception types/messages never leak through these builders — the caller is
    expected to logger.warning(..., exc_info=True) for the audit trail.
  - Extract envelopes do NOT echo user/assistant content — the LLM already has
    both strings in its context.
"""

from __future__ import annotations

import json
from typing import Any

__all__ = [
    "CASHEW_QUERY_SCHEMA",
    "CASHEW_EXTRACT_SCHEMA",
    "build_success_envelope",
    "build_error_envelope",
    "build_extract_success_envelope",
    "build_extract_error_envelope",
    "parse_query_options",
]

TOOL_NAME: str = "cashew_query"
"""Stable tool identifier. Referenced in the schema AND in both envelope builders;
exporting as a module constant means cashew_extract can do the same
without string duplication."""

_MIN_QUERY_NODES = 1
_MAX_QUERY_NODES = 20


CASHEW_QUERY_SCHEMA: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Retrieve related context from the Cashew thought graph. "
        "Use when the user's question references prior discussions, decisions, "
        "or knowledge the agent may have stored in a previous session. "
        "Returns a formatted context string that cites source nodes."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "The search query or topic to look up in the thought graph.",
            },
            "max_nodes": {
                "type": "integer",
                "description": "Maximum number of nodes to return (default: recall_k from config).",
                "minimum": _MIN_QUERY_NODES,
                "maximum": _MAX_QUERY_NODES,
            },
            "domain": {
                "type": "string",
                "minLength": 1,
                "description": "Optional node domain to include (for example, 'work').",
            },
            "tag": {
                "type": "string",
                "minLength": 1,
                "description": "Optional tag that returned nodes must contain.",
            },
            "exclude_tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional list of tag strings to exclude from results. "
                    "Nodes matching any of these tags will be filtered out. "
                    "Useful for privacy controls (e.g. ['vault:private'])."
                ),
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}
"""OpenAI-format tool schema (parameters, not Anthropic's input_schema)."""


def parse_query_options(
    args: dict[str, Any], default_max_nodes: int
) -> tuple[int, str | None, str | None, list[str] | None]:
    max_nodes = args.get("max_nodes", default_max_nodes)
    if "max_nodes" in args:
        # Draft 7's integer type includes integral JSON numbers such as 2.0.
        if (
            isinstance(max_nodes, bool)
            or not isinstance(max_nodes, (int, float))
            or not _MIN_QUERY_NODES <= max_nodes <= _MAX_QUERY_NODES
            or (isinstance(max_nodes, float) and not max_nodes.is_integer())
        ):
            raise ValueError("invalid max_nodes")
        max_nodes = int(max_nodes)
    domain = args.get("domain")
    if "domain" in args and (not isinstance(domain, str) or not domain):
        raise ValueError("invalid domain")
    tag = args.get("tag")
    if "tag" in args and (not isinstance(tag, str) or not tag):
        raise ValueError("invalid tag")
    exclude_tags = args.get("exclude_tags")
    if "exclude_tags" in args and (
        not isinstance(exclude_tags, list)
        or not all(isinstance(item, str) for item in exclude_tags)
    ):
        raise ValueError("invalid exclude_tags")
    return max_nodes, domain, tag, exclude_tags


def build_success_envelope(query: str, context: str, node_count: int) -> str:
    """Return a json.dumps(...) string wrapping a successful cashew_query result.

    Args:
        query: The original query string (echoed for LLM context-tracking).
        context: The formatted context string returned by ContextRetriever.format_context.
        node_count: len(nodes) from the retrieve() call — lets the LLM see how
            much context the result is based on.

    Returns:
        A JSON string. Never None, never raises for str/int inputs.

    Shape:
        {"ok": true, "tool": "cashew_query", "query": ..., "context": ..., "node_count": N}
    """
    return json.dumps(
        {
            "ok": True,
            "tool": TOOL_NAME,
            "query": query,
            "context": context,
            "node_count": node_count,
        }
    )


def build_error_envelope(
    query: str | None,
    error_message: str = "cashew recall failed",
) -> str:
    """Return a json.dumps(...) string wrapping a cashew_query error.

    Args:
        query: The original query, or None if the error arose before the query
            could be parsed (e.g., unknown tool name, malformed args).
        error_message: A GENERIC error label. Must NOT contain exception types,
            file paths, line numbers, or traceback fragments. The full traceback
            is the caller's responsibility to route to logger.warning with
            exc_info=True.

    Returns:
        A JSON string. Never None, never raises.

    Shape:
        {"ok": false, "tool": "cashew_query", "error": ..., "query": ...}
    """
    return json.dumps(
        {
            "ok": False,
            "tool": TOOL_NAME,
            "error": error_message,
            "query": query,
        }
    )


EXTRACT_TOOL_NAME: str = "cashew_extract"
"""Stable extract-tool identifier. Separate from TOOL_NAME ('cashew_query')
so both schemas can live in the same module without string duplication."""


CASHEW_EXTRACT_SCHEMA: dict[str, Any] = {
    "name": EXTRACT_TOOL_NAME,
    "description": (
        "Explicitly persist a conversation turn into the Cashew thought graph. "
        "Use when the LLM judges that this turn contains important knowledge, "
        "decisions, or beliefs worth extracting immediately rather than waiting "
        "for the background sync to process it. Returns an ack with counts of "
        "new nodes and edges created."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "user_content": {
                "type": "string",
                "description": "The user's message text in this turn.",
            },
            "assistant_content": {
                "type": "string",
                "description": "The assistant's reply text in this turn.",
            },
        },
        "required": ["user_content", "assistant_content"],
        "additionalProperties": False,
    },
}
"""OpenAI-format tool schema for cashew_extract.

Mirrors CASHEW_QUERY_SCHEMA shape: parameters key (OpenAI format),
explicit required, additionalProperties False.
"""


def build_extract_success_envelope(new_nodes: int, new_edges: int) -> str:
    """Return a json.dumps(...) string for a successful cashew_extract call.

    Args:
        new_nodes: Count of new ThoughtNodes created — from
            `len(ExtractionResult.new_nodes)`.
        new_edges: Count of new DerivationEdges created — from
            `len(ExtractionResult.new_edges)`.

    Returns:
        A JSON string. Never None, never raises for int inputs.

    Shape:
        {"ok": true, "tool": "cashew_extract", "new_nodes": N, "new_edges": M}
    """
    return json.dumps(
        {
            "ok": True,
            "tool": EXTRACT_TOOL_NAME,
            "new_nodes": new_nodes,
            "new_edges": new_edges,
        }
    )


def build_extract_error_envelope(error_message: str = "cashew extract failed") -> str:
    """Return a json.dumps(...) string for a failed cashew_extract call.

    Args:
        error_message: GENERIC error label. Must NOT contain exception types,
            file paths, line numbers, or traceback fragments. The full
            traceback is the caller's responsibility to route to
            logger.warning with exc_info=True. Intentionally does NOT accept
            an exception argument — structural stack-trace-leak prevention.

    Returns:
        A JSON string. Never None, never raises.

    Shape:
        {"ok": false, "tool": "cashew_extract", "error": <message>}

    Note: unlike build_error_envelope (query tool) this envelope does NOT
    echo user/assistant content — the LLM already has both strings in its
    context.
    """
    return json.dumps(
        {
            "ok": False,
            "tool": EXTRACT_TOOL_NAME,
            "error": error_message,
        }
    )
