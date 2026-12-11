"""MCP tools over newline-delimited stdio or session-based Streamable HTTP."""
import argparse
from http.server import ThreadingHTTPServer
import json
from pathlib import Path, PureWindowsPath
import secrets
import sys
import threading

from . import __version__
from .batch import ENGINES, artifact, run_batch, snapshot
from .hardware import probe
from .local_http import LocalHandler, reserved_name

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


def tool(name, description, properties=None, required=()):
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": properties or {}, "required": list(required),
        "additionalProperties": False}}


TOOLS = {t["name"]: t for t in [
    tool("probe_local_hardware", "Inspect CPU, GPU, memory, recommended route and advisory VRAM budget."),
    tool("parse_document_to_markdown", "Parse one PDF relative to the configured input directory.",
         {"path": {"type": "string", "minLength": 1}}, ["path"]),
    tool("inspect_parse_checkpoint", "List completed and failed records, including OOM transitions.")
]}


class Workspace:
    def __init__(self, root, state, engine):
        self.root = Path(root).resolve(strict=True)
        self.state = Path(state).resolve()
        if not self.root.is_dir() or self.root.is_relative_to(self.state):
            raise ValueError("Use a dedicated PDF input directory and a separate state directory.")
        self.engine = engine

    def pdf(self, name):
        win = PureWindowsPath(name)
        if win.anchor or Path(name).is_absolute() or ":" in name or "\x00" in name or any(
                part in ("..", ".") or part.rstrip(" .") != part or reserved_name(part)
                for part in win.parts):
            raise ValueError("仅允许白名单目录内的相对 PDF 路径。")
        candidate = (self.root / name).resolve()
        if not candidate.is_relative_to(self.root) or candidate.is_relative_to(self.state):
            raise ValueError("路径越过工作目录。")
        if candidate.suffix.lower() != ".pdf" or not candidate.is_file():
            raise ValueError("找不到指定 PDF。")
        return candidate

    def call(self, name, args):
        if name == "probe_local_hardware":
            return probe(self.root)
        if name == "inspect_parse_checkpoint":
            return snapshot(self.state)
        source = self.pdf(args["path"])
        record = run_batch([source], self.state, self.engine)["items"][0]
        if record["status"] == "failed":
            raise ValueError(record["error"])
        return {"metadata": record, "markdown": artifact(self.state, record).read_text("utf-8")}


def error(number, message, ident=None):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": number, "message": message}}


class Session:
    def __init__(self, work):
        self.work = work
        self.version = None
        self.ready = False

    def dispatch(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return error(-32600, "Invalid Request")
        method = msg["method"]
        ident = msg.get("id")
        params = msg.get("params", {})
        if "id" not in msg:
            if method == "notifications/initialized" and self.version:
                self.ready = True
            return None
        if type(ident) not in (str, int):
            return error(-32600, "Invalid request id")
        if not isinstance(params, dict):
            return error(-32602, "Invalid params", ident)
        if method == "initialize":
            if self.version or not isinstance(params.get("protocolVersion"), str) or not isinstance(
                    params.get("capabilities"), dict) or not isinstance(params.get("clientInfo"), dict):
                return error(-32602, "Invalid initialization", ident)
            requested = params["protocolVersion"]
            self.version = requested if requested in VERSIONS else VERSIONS[0]
            result = {"protocolVersion": self.version, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "MinerU-Local-MCP-Kit", "version": __version__}}
        elif method == "ping":
            result = {}
        elif not self.ready:
            return error(-32002, "Session not initialized", ident)
        elif method == "tools/list":
            result = {"tools": list(TOOLS.values())}
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            if not isinstance(name, str) or name not in TOOLS:
                return error(-32602, "Unknown tool", ident)
            schema = TOOLS[name]["inputSchema"]
            if not isinstance(args, dict) or args.keys() - schema["properties"].keys() or any(
                    not isinstance(args.get(key), str) or not args[key].strip() for key in schema["required"]):
                return error(-32602, "Invalid tool arguments", ident)
            try:
                value = self.work.call(name, args)
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                          "structuredContent": value, "isError": False}
            except (ValueError, OSError, RuntimeError) as exc:
                message = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                result = {"content": [{"type": "text", "text": message}], "isError": True}
        else:
            return error(-32601, "Method not found", ident)
        return {"jsonrpc": "2.0", "id": ident, "result": result}


def stdio(work):
    session = Session(work)
    for line in sys.stdin.buffer:
        try:
            response = session.dispatch(json.loads(line))
        except (ValueError, UnicodeError):
            response = error(-32700, "Parse error")
        if response is not None:
            sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()


def http_server(work, port):
    sessions = {}
    lock = threading.Lock()

    class Handler(LocalHandler):
        def endpoint(self):
            if not self.local():
                return False
            if self.path != "/mcp":
                self.reply(404)
                return False
            return True

        def do_GET(self):
            if self.endpoint():
                self.reply(405, headers={"Allow": "POST, DELETE"})

        def do_DELETE(self):
            if self.endpoint():
                with lock:
                    removed = sessions.pop(self.headers.get("Mcp-Session-Id"), None)
                self.reply(200 if removed else 404)

        def do_POST(self):
            if not self.endpoint():
                return
            if self.headers.get_content_type() != "application/json":
                return self.reply(415)
            accept = self.headers.get("Accept", "")
            if not all(mime in accept for mime in ("application/json", "text/event-stream")):
                return self.reply(406)
            try:
                msg = json.loads(self.body(1024 * 1024))
            except (ValueError, OSError):
                return self.reply(400, error(-32700, "Parse error"))
            sid = self.headers.get("Mcp-Session-Id")
            extra = {}
            if isinstance(msg, dict) and msg.get("method") == "initialize" and not sid:
                session = Session(work)
                response = session.dispatch(msg)
                if session.version:
                    sid = secrets.token_urlsafe(24)
                    with lock:
                        sessions[sid] = session
                    extra["Mcp-Session-Id"] = sid
            else:
                with lock:
                    session = sessions.get(sid)
                if not session:
                    return self.reply(404 if sid else 400, error(-32001, "Session required"))
                if self.headers.get("MCP-Protocol-Version", session.version) != session.version:
                    return self.reply(400, error(-32600, "Protocol version mismatch"))
                response = session.dispatch(msg)
            self.reply(202 if response is None else 200, response, headers=extra)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--engine", choices=ENGINES, default="mineru")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--port", type=int, default=8794)
    args = parser.parse_args()
    work = Workspace(args.root, args.state or args.root / ".mineru-state", args.engine)
    if args.transport == "stdio":
        stdio(work)
    else:
        with http_server(work, args.port) as server:
            print(f"http://127.0.0.1:{server.server_port}/mcp", file=sys.stderr, flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
