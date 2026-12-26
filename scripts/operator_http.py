"""Local HTTP adapter for the operator. The manager owns run serialization and replay protection."""

from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import threading


_HTML = Path(__file__).with_name("operator.html")
_BODY_LIMIT = 512
_STATUS_LIMIT = 1024 * 1024
_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _decode(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if type(obj) is not dict or set(obj) != {"mode", "batch", "request_id"}:
        raise ValueError
    mode, batch, key = obj["mode"], obj["batch"], obj["request_id"]
    if mode not in ("continuity", "correct", "buggy", "value", "proof", "reset"):
        raise ValueError
    if type(batch) is not int or not 2 <= batch <= 10000:
        raise ValueError
    if type(key) is not str or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError
    return mode, batch, key


class _Server(ThreadingHTTPServer):
    """Bound concurrent sockets, including incomplete clients."""

    def __init__(self, port, handler):
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(("127.0.0.1", port), handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Neither malformed request text nor private driver exceptions belong in logs.
        pass


def server(manager, token: str, port=8766):
    """Return a server for the numeric IPv4 loopback origin only. Use a fresh high-entropy token."""
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,256}", token):
        raise ValueError("invalid operator token")
    bearer = b"Bearer " + token.encode("ascii")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 5

        def log_message(self, *args):
            pass

        def _response(self, code, body=b'{"error":"request refused"}', content_type="application/json"):
            self.close_connection = True
            self.send_response_only(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(body)

        def send_error(self, code, message=None, explain=None):
            # BaseHTTPRequestHandler normally echoes arbitrary method names and parser errors.
            self._response(code)

        def handle_expect_100(self):
            self._response(417)
            return False

        def _one(self, name):
            values = self.headers.get_all(name, [])
            return values[0] if len(values) == 1 else None

        def _route(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if self._one("Host") != host:
                return self._response(403)
            if self.headers.defects or any(name in self.headers for name in (
                    "Transfer-Encoding", "Content-Encoding", "Expect", "Upgrade")):
                return self._response(400)
            if self.requestline.split() != [self.command, self.path, self.request_version]:
                return self._response(400)
            post = self.command == "POST"
            if post or "Origin" in self.headers:
                if self._one("Origin") != "http://" + host:
                    return self._response(403)
            if not post and "Content-Length" in self.headers and self._one("Content-Length") != "0":
                return self._response(400)
            if self.path == "/" and not post:
                try:
                    page = _HTML.read_bytes()
                except OSError:
                    return self._response(503)
                return self._response(200, page, "text/html; charset=utf-8")
            if self.path != ("/api/run" if post else "/api/status"):
                return self._response(404)
            auth = self._one("Authorization") or ""
            if not compare_digest(auth.encode("latin1"), bearer):
                return self._response(401)
            if not post:
                try:
                    status = manager.status()
                    if type(status) is not dict:
                        raise ValueError
                    raw = json.dumps(status, allow_nan=False, separators=(",", ":")).encode()
                    if len(raw) > _STATUS_LIMIT or json.dumps(token)[1:-1].encode() in raw:
                        raise ValueError
                except Exception:
                    return self._response(500)
                return self._response(200, raw)
            if self._one("Content-Type") != "application/json":
                return self._response(415)
            length = self._one("Content-Length")
            if length is None:
                return self._response(411)
            if not re.fullmatch("[1-9][0-9]{0,8}", length):
                return self._response(400)
            size = int(length)
            if size > _BODY_LIMIT:
                return self._response(413)
            try:
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError
                mode, batch, key = _decode(raw)
            except (ValueError, RecursionError):
                return self._response(400)
            except TimeoutError:
                return self._response(408)
            try:
                accepted = manager.start(mode, batch, key)
            except Exception:
                return self._response(500)
            if accepted is True:
                return self._response(202, b'{"accepted":true}')
            if accepted is False:
                return self._response(409, b'{"accepted":false}')
            return self._response(500)

        do_GET = do_POST = _route

    return _Server(port, Handler)
