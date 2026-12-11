import json
import ntpath
from pathlib import PureWindowsPath
from http.server import BaseHTTPRequestHandler


def reserved_name(name):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Document names and request payloads stay out of access logs.

    def local(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in hosts or (origin and origin not in {"http://" + h for h in hosts}):
            self.reply(403)
            return False
        return True

    def body(self, limit):
        length = int(self.headers.get("Content-Length", "-1"))
        if not 0 <= length <= limit:
            raise ValueError("请求大小超限或缺少长度。")
        self.connection.settimeout(30)
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError("上传中断。")
        return data

    def reply(self, code, data=None, content_type="application/json", headers=None):
        if data is None:
            payload = b""
        elif isinstance(data, bytes):
            payload = data
        else:
            payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)
