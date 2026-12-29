"""
Lightweight MCP (Model Context Protocol) client for Pomma.
Supports stdio and HTTP JSON-RPC 2.0 MCP servers configured in mcp.json.
No extra dependencies required (uses asyncio stdlib + aiohttp).
"""
import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp

MCP_CONFIG_FILE = Path(__file__).parent / "mcp.json"
PROTOCOL_VERSION = "2024-11-05"


def load_mcp_config() -> Dict[str, dict]:
    try:
        data = json.loads(MCP_CONFIG_FILE.read_text())
        if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
            return data["mcpServers"]
    except (OSError, ValueError):
        pass
    return {}


def save_mcp_config(servers: Dict[str, dict]):
    MCP_CONFIG_FILE.write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n")


class _StdioConn:
    def __init__(self, name: str, cfg: dict):
        self.name = name
        self.cfg = cfg
        self.proc: Optional[asyncio.subprocess.Process] = None
        self.lock = asyncio.Lock()
        self._id = 0
        self.tools: List[dict] = []
        self.stderr_tail = ""
        self._drain_task: Optional[asyncio.Task] = None

    async def _drain_stderr(self):
        """Read the server's log output so its pipe never fills up and freezes it."""
        try:
            while self.proc and self.proc.stderr:
                chunk = await self.proc.stderr.read(4096)
                if not chunk:
                    break
                self.stderr_tail = (self.stderr_tail + chunk.decode("utf-8", errors="replace"))[-1500:]
        except Exception:
            pass

    async def start(self):
        cmd = self.cfg.get("command")
        args = self.cfg.get("args") or []
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in (self.cfg.get("env") or {}).items()})
        if not cmd:
            raise ValueError(f"MCP server '{self.name}' is missing 'command' or 'url'.")
        self.proc = await asyncio.create_subprocess_exec(
            cmd,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            limit=16 * 1024 * 1024,
        )
        self._drain_task = asyncio.create_task(self._drain_stderr())
        await self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "Pomma", "version": "1.0.0"},
        }, timeout=120.0)   # first run of an npx/uvx server may have to download it
        await self.notify("notifications/initialized", {})
        res = await self.request("tools/list", {})
        self.tools = (res or {}).get("tools") or []

    async def notify(self, method: str, params: dict):
        if not self.proc or not self.proc.stdin:
            raise RuntimeError(f"MCP server '{self.name}' is not running.")
        line = json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n"
        self.proc.stdin.write(line.encode("utf-8"))
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict, timeout: float = 30.0) -> Any:
        async with self.lock:
            if not self.proc or not self.proc.stdin or not self.proc.stdout:
                raise RuntimeError(f"MCP server '{self.name}' is not running.")
            self._id += 1
            req_id = self._id
            payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
            self.proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            await self.proc.stdin.drain()
            while True:
                raw = await asyncio.wait_for(self.proc.stdout.readline(), timeout=timeout)
                if not raw:
                    raise RuntimeError(f"MCP server '{self.name}' closed stdout unexpectedly.")
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue
                if msg.get("id") != req_id:
                    continue
                if "error" in msg:
                    raise RuntimeError(f"MCP error from '{self.name}': {msg['error']}")
                return msg.get("result")

    async def call_tool(self, tool_name: str, arguments: dict, timeout: float = 45.0) -> str:
        res = await self.request("tools/call", {"name": tool_name, "arguments": arguments or {}}, timeout=timeout)
        return _format_result(res)

    async def close(self):
        if self._drain_task:
            self._drain_task.cancel()
            self._drain_task = None
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None


class _HttpConn:
    def __init__(self, name: str, cfg: dict):
        self.name = name
        self.url = cfg["url"].rstrip("/")
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        self.headers.update({str(k): str(v) for k, v in (cfg.get("headers") or {}).items()})
        self.session_id: Optional[str] = None
        self._id = 0
        self.tools: List[dict] = []

    async def start(self):
        await self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "Pomma", "version": "1.0.0"},
        })
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, expect_id=None)
        res = await self.request("tools/list", {})
        self.tools = (res or {}).get("tools") or []

    async def _post(self, payload: dict, expect_id: Optional[int], timeout: float = 30.0) -> Any:
        headers = dict(self.headers)
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        async with aiohttp.ClientSession() as sess:
            async with sess.post(self.url, json=payload, headers=headers,
                                 timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                sid = r.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                text = await r.text()
                if expect_id is None:
                    return None
                if r.status >= 400:
                    raise RuntimeError(f"MCP HTTP {r.status} from '{self.name}': {text[:250]}")
                ct = r.headers.get("Content-Type", "")
                if "text/event-stream" in ct:
                    for line in text.splitlines():
                        if line.startswith("data:"):
                            chunk = line[5:].strip()
                            if not chunk:
                                continue
                            try:
                                msg = json.loads(chunk)
                            except ValueError:
                                continue
                            if msg.get("id") == expect_id:
                                if "error" in msg:
                                    raise RuntimeError(f"MCP error from '{self.name}': {msg['error']}")
                                return msg.get("result")
                    raise RuntimeError(f"MCP SSE response from '{self.name}' missing id {expect_id}")
                msg = json.loads(text)
                if "error" in msg:
                    raise RuntimeError(f"MCP error from '{self.name}': {msg['error']}")
                return msg.get("result")

    async def request(self, method: str, params: dict, timeout: float = 30.0) -> Any:
        self._id += 1
        req_id = self._id
        return await self._post(
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
            expect_id=req_id,
            timeout=timeout,
        )

    async def call_tool(self, tool_name: str, arguments: dict, timeout: float = 45.0) -> str:
        res = await self.request("tools/call", {"name": tool_name, "arguments": arguments or {}}, timeout=timeout)
        return _format_result(res)

    async def close(self):
        return None


def _format_result(res: Any) -> str:
    if not isinstance(res, dict):
        return str(res)
    prefix = "ERROR from tool: " if res.get("isError") else ""
    return prefix + _format_content(res)


def _format_content(res: dict) -> str:
    content = res.get("content")
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                else:
                    parts.append(json.dumps(item))
            else:
                parts.append(str(item))
        return "\n".join(parts).strip()
    return json.dumps(res)


class MCPManager:
    def __init__(self):
        self.conns: Dict[str, Any] = {}
        self.errors: Dict[str, str] = {}

    async def connect(self, name: str, cfg: dict) -> str:
        """Start (or restart) one server. Returns a short status line."""
        await self.disconnect(name)
        self.errors.pop(name, None)
        conn = None
        try:
            conn = _HttpConn(name, cfg) if cfg.get("url") else _StdioConn(name, cfg)
            await conn.start()
            self.conns[name] = conn
            return f"ok ({len(conn.tools)} tools)"
        except Exception as e:
            why = str(e) or ("timed out waiting for the server to answer"
                             if isinstance(e, asyncio.TimeoutError) else type(e).__name__)
            tail = getattr(conn, "stderr_tail", "").strip().splitlines()[-1:] if conn else []
            if tail:
                why += f" | server said: {tail[0][:100]}"
            if conn:
                try:
                    await conn.close()
                except Exception:
                    pass
            self.errors[name] = why[:260]
            return f"error: {self.errors[name]}"

    async def disconnect(self, name: str):
        conn = self.conns.pop(name, None)
        if conn:
            try:
                await conn.close()
            except Exception:
                pass

    async def load_all(self) -> Dict[str, str]:
        await self.close_all()
        self.errors.clear()
        status = {}
        for name, cfg in load_mcp_config().items():
            if not isinstance(cfg, dict) or cfg.get("disabled"):
                continue
            status[name] = await self.connect(name, cfg)
        return status

    async def close_all(self):
        for conn in list(self.conns.values()):
            try:
                await conn.close()
            except Exception:
                pass
        self.conns.clear()

    def list_tools(self, server: Optional[str] = None) -> List[dict]:
        out = []
        for name, conn in self.conns.items():
            if server and name != server:
                continue
            for t in conn.tools:
                out.append({
                    "server": name,
                    "name": t.get("name", ""),
                    "description": (t.get("description") or "").strip(),
                    "inputSchema": t.get("inputSchema") or {},
                })
        return out

    def context_summary(self) -> str:
        tools = self.list_tools()
        if not tools:
            return ""
        lines = []
        for tool in tools[:25]:
            schema = tool.get("inputSchema") or {}
            props = schema.get("properties") or {}
            required = set(schema.get("required") or [])
            args = []
            for name, spec in list(props.items())[:12]:
                kind = spec.get("type", "any") if isinstance(spec, dict) else "any"
                args.append(f"{name}:{kind}{'*' if name in required else ''}")
            signature = ", ".join(args) or "no args"
            description = " ".join((tool.get("description") or "").split())[:130]
            lines.append(f"- {tool['server']}.{tool['name']}({signature}): {description}")
        return ("Connected MCP tools. Pick only listed server/tool names and pass arguments matching the schema; "
                "call via await mcp_call(server, tool, args). Required args have *.\n" + "\n".join(lines))[:6500]

    async def call_tool(self, server: str, tool: str, arguments: Optional[dict] = None) -> str:
        conn = self.conns.get(server)
        if not conn:
            raise RuntimeError(f"MCP server '{server}' is not connected. Connected: {', '.join(self.conns) or 'none'}")
        return await conn.call_tool(tool, arguments or {})
