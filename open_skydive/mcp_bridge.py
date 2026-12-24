"""Bidirectional MCP (Model Context Protocol, JSON-RPC 2.0) Client & Server Bridge.

Server mode: exposes `open-skydive` v2 canonical desktop tools safely to external
coding agents over JSON-RPC 2.0 (capability-gated, dry_run=True by default,
output redacted via `keys.redact_text`).

Client mode: registers external app MCP servers (e.g., Blender, Figma, GitHub,
Playwright), discovers their tools under `mcp.<server>.<tool>`, and dispatches
tool calls through a pluggable transport.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, TextIO

from open_skydive.capabilities import CapabilityGrant, required_capabilities_for_tool
from open_skydive.keys import redact_text
from open_skydive.native_tools import TOOL_SPECS

MCP_PROTOCOL_VERSION = "2024-11-05"


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {str(k): _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": _scrub(result)}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": int(code), "message": redact_text(message)},
    }


class McpServer:
    """Safe JSON-RPC 2.0 MCP server exposing canonical open-skydive desktop tools."""

    def __init__(
        self,
        *,
        grant: CapabilityGrant | None = None,
        dry_run: bool = True,
        dispatch_fn: Callable[[str, dict[str, Any], bool], Any] | None = None,
        server_name: str = "open-skydive",
        server_version: str = "2.0.0-alpha",
    ) -> None:
        self.grant = grant if grant is not None else CapabilityGrant({"ui_read", "net"})
        self.dry_run = dry_run
        self._dispatch_fn = dispatch_fn
        self.server_name = server_name
        self.server_version = server_version

    def list_tools(self) -> list[dict[str, Any]]:
        """Expose canonical v2 tool specs in MCP `inputSchema` format."""
        return [
            {
                "name": s["name"],
                "description": s["description"],
                "inputSchema": s["parameters"],
            }
            for s in TOOL_SPECS
        ]

    def handle_message(self, raw: str | Mapping[str, Any]) -> dict[str, Any] | None:
        """Handle one JSON-RPC 2.0 message dict or raw JSON line."""
        if isinstance(raw, str):
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError as exc:
                return _rpc_error(None, -32700, f"Parse error: {exc}")
        elif isinstance(raw, Mapping):
            msg = dict(raw)
        else:
            return _rpc_error(None, -32600, "Invalid request payload")

        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if not isinstance(method, str):
            return _rpc_error(req_id, -32600, "Missing or invalid method")
        if msg.get("jsonrpc") != "2.0":
            return _rpc_error(req_id, -32600, "Expected jsonrpc='2.0'")

        # Notifications (no id) require no response.
        if method.startswith("notifications/") and req_id is None:
            return None

        if method == "initialize":
            return _rpc_result(
                req_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self.server_name, "version": self.server_version},
                },
            )

        if method == "ping":
            return _rpc_result(req_id, {})

        if method == "tools/list":
            return _rpc_result(req_id, {"tools": self.list_tools()})

        if method == "tools/call":
            return self._handle_tool_call(req_id, params)

        return _rpc_error(req_id, -32601, f"Method not found: {method}")

    def _handle_tool_call(self, req_id: Any, params: Mapping[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        if not isinstance(args, Mapping):
            return _rpc_error(req_id, -32602, "Tool arguments must be an object")

        known = {s["name"] for s in TOOL_SPECS}
        if tool_name not in known:
            return _rpc_error(req_id, -32602, f"Unknown tool: {tool_name}")

        required = required_capabilities_for_tool(tool_name)
        missing = self.grant.missing(required)
        if missing:
            return _rpc_result(
                req_id,
                {
                    "isError": True,
                    "content": [
                        {
                            "type": "text",
                            "text": f"Capability denied for '{tool_name}': missing {', '.join(missing)}",
                        }
                    ],
                },
            )

        if self._dispatch_fn is None:
            payload: Any = {"status": "dry_run_validated" if self.dry_run else "no_dispatcher", "tool": tool_name}
        else:
            try:
                payload = self._dispatch_fn(tool_name, dict(args), self.dry_run)
            except Exception as exc:
                return _rpc_result(
                    req_id,
                    {
                        "isError": True,
                        "content": [{"type": "text", "text": redact_text(f"Tool error: {exc}")}],
                    },
                )

        safe_payload = _scrub(payload)
        text = safe_payload if isinstance(safe_payload, str) else json.dumps(safe_payload)
        return _rpc_result(req_id, {"isError": False, "content": [{"type": "text", "text": redact_text(text)}]})

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        """Line-delimited JSON-RPC loop suitable for stdio MCP hosts."""
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
        handled = 0
        for line in in_stream:
            stripped = line.strip()
            if not stripped:
                continue
            resp = self.handle_message(stripped)
            if resp is not None:
                out_stream.write(json.dumps(resp) + "\n")
                out_stream.flush()
            handled += 1
        return handled


McpTransport = Callable[[str, dict[str, Any]], dict[str, Any]]


@dataclass(slots=True)
class McpServerEntry:
    """Configuration & cached tool metadata for an external MCP server."""

    server_id: str
    command: list[str]
    enabled: bool = True
    description: str = ""
    transport: McpTransport | None = field(default=None, repr=False)
    tools: list[dict[str, Any]] = field(default_factory=list)


class McpClientRegistry:
    """Registry for external app MCP servers (Blender, Figma, GitHub, Playwright)."""

    def __init__(self) -> None:
        self._servers: dict[str, McpServerEntry] = {}

    def register(
        self,
        server_id: str,
        command: list[str],
        *,
        enabled: bool = True,
        description: str = "",
        transport: McpTransport | None = None,
    ) -> McpServerEntry:
        clean_id = server_id.strip().lower()
        if not clean_id or "." in clean_id:
            raise ValueError(f"Invalid server_id: {server_id!r}")
        entry = McpServerEntry(
            server_id=clean_id,
            command=list(command),
            enabled=enabled,
            description=description,
            transport=transport,
        )
        self._servers[clean_id] = entry
        return entry

    def set_enabled(self, server_id: str, enabled: bool) -> bool:
        entry = self._servers.get(server_id.strip().lower())
        if entry is None:
            return False
        entry.enabled = enabled
        return True

    def health_check(self, server_id: str) -> dict[str, Any]:
        entry = self._servers.get(server_id.strip().lower())
        if entry is None:
            return {"ok": False, "server_id": server_id, "error": "not_registered"}
        if not entry.enabled:
            return {"ok": False, "server_id": entry.server_id, "error": "disabled"}
        if entry.transport is None:
            return {"ok": False, "server_id": entry.server_id, "error": "no_transport"}
        try:
            resp = entry.transport("ping", {})
            ok = "error" not in resp
            return {"ok": ok, "server_id": entry.server_id, "response": _scrub(resp)}
        except Exception as exc:
            return {"ok": False, "server_id": entry.server_id, "error": redact_text(str(exc))}

    def discover_tools(self, server_id: str | None = None) -> list[dict[str, Any]]:
        """Query enabled servers for tools and return namespaced `mcp.<server>.<tool>` entries."""
        targets = (
            [self._servers[server_id.strip().lower()]]
            if server_id and server_id.strip().lower() in self._servers
            else list(self._servers.values())
        )
        discovered: list[dict[str, Any]] = []
        for entry in targets:
            if not entry.enabled or entry.transport is None:
                continue
            resp = entry.transport("tools/list", {})
            raw_tools = (resp.get("result") or {}).get("tools") or []
            entry.tools = list(raw_tools)
            for t in raw_tools:
                name = str(t.get("name", ""))
                if not name:
                    continue
                discovered.append(
                    {
                        "name": f"mcp.{entry.server_id}.{name}",
                        "server_id": entry.server_id,
                        "remote_name": name,
                        "description": redact_text(str(t.get("description", ""))),
                        "parameters": t.get("inputSchema", {"type": "object", "properties": {}}),
                    }
                )
        return discovered

    def call_namespaced_tool(self, namespaced_name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch `mcp.<server_id>.<tool_name>` cleanly with secret redaction."""
        parts = namespaced_name.split(".", 2)
        if len(parts) != 3 or parts[0] != "mcp":
            raise ValueError(f"Expected 'mcp.<server>.<tool>', got {namespaced_name!r}")
        _, server_id, remote_name = parts
        entry = self._servers.get(server_id)
        if entry is None:
            return {"ok": False, "error": f"Server not registered: {server_id}"}
        if not entry.enabled:
            return {"ok": False, "error": f"Server disabled: {server_id}"}
        if entry.transport is None:
            return {"ok": False, "error": f"Server has no transport: {server_id}"}
        resp = entry.transport("tools/call", {"name": remote_name, "arguments": dict(arguments or {})})
        return {"ok": "error" not in resp, "server_id": server_id, "tool": remote_name, "response": _scrub(resp)}

    def list_servers(self) -> list[dict[str, Any]]:
        return [
            {
                "server_id": e.server_id,
                "enabled": e.enabled,
                "description": e.description,
                "tool_count": len(e.tools),
                "has_transport": e.transport is not None,
            }
            for e in self._servers.values()
        ]
