"""Exercise the real operator HTTP boundary with a fake manager and no VM access."""
import concurrent.futures
from http.client import HTTPConnection
import json
import socket
import threading
import unittest
from unittest.mock import Mock, patch

if __package__:
    from . import operator_http
else:
    import operator_http


TOKEN = "operator-private-random-credential"
KEY = "0123456789abcdef" * 2


def command(mode="correct", batch=17, request_id=KEY):
    return json.dumps(dict(mode=mode, batch=batch, request_id=request_id)).encode()


class Operator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manager = Mock()
        cls.app = operator_http.server(cls.manager, TOKEN, 0)
        cls.thread = threading.Thread(target=cls.app.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.app.server_port
        cls.host = f"127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        self.manager.reset_mock(return_value=True, side_effect=True)
        self.manager.status.return_value = {"running": False}
        self.manager.start.return_value = True
        self.headers = {"Authorization": "Bearer " + TOKEN, "Origin": "http://" + self.host,
                        "Content-Type": "application/json"}

    def request(self, method="POST", path="/api/run", body=None, headers=None):
        if body is None and method == "POST":
            body = command()
        conn = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request(method, path, body, self.headers if headers is None else headers)
            resp = conn.getresponse()
            data = resp.read()
            self.assertNotIn(TOKEN.encode(), data)
            self.assertNotIn("Access-Control-Allow-Origin", resp.headers)
            self.assertEqual(resp.headers["Cache-Control"], "no-store")
            self.assertEqual(resp.headers["Connection"], "close")
            return resp.status, resp.headers, data
        finally:
            conn.close()

    def test_page_and_status(self):
        self.assertEqual(self.app.server_address, ("127.0.0.1", self.port))
        with patch.object(operator_http, "_HTML") as html:
            html.read_bytes.return_value = b"<main>Operator</main>"
            code, headers, body = self.request("GET", "/", headers={})
            self.assertEqual((code, body), (200, html.read_bytes.return_value))
            self.assertTrue(headers["Content-Type"].startswith("text/html"))
            for rule in ("default-src 'none'", "connect-src 'self'", "script-src 'unsafe-inline'",
                         "style-src 'unsafe-inline'", "frame-ancestors 'none'"):
                self.assertIn(rule, headers["Content-Security-Policy"])
        self.assertEqual(self.request("GET", "/api/status", headers={})[0], 401)
        self.manager.status.assert_not_called()
        code, _, body = self.request("GET", "/api/status", headers={"Authorization": "Bearer "+TOKEN})
        self.assertEqual((code, json.loads(body)), (200, {"running": False}))

    def test_valid_modes_and_conflict(self):
        for mode, n in [("correct", 2), ("value", 10000), ("buggy", 17), ("continuity", 33),
                        ("proof", 137), ("reset", 317)]:
            code, _, body = self.request(body=command(mode, n))
            self.assertEqual((code, json.loads(body)), (202, {"accepted": True}))
            self.manager.start.assert_called_with(mode, n, KEY)
        self.manager.start.return_value = False
        code, _, body = self.request()
        self.assertEqual((code, json.loads(body)), (409, {"accepted": False}))

    def test_reject_routes_and_headers_before_dispatch(self):
        for method, path in [("GET", "/api/run"), ("POST", "/api/status"), ("POST", "/"),
                             ("GET", "/?token="+TOKEN), ("GET", "//api/status"),
                             ("OPTIONS", "/api/run"), ("PUT", "/api/run")]:
            self.assertGreaterEqual(self.request(method, path)[0], 400)
        for field, value in [
            ("Host", "localhost"), ("Host", self.host+".example.org"),
            ("Origin", None), ("Origin", "null"), ("Origin", "https://"+self.host),
            ("Origin", "http://"+self.host+"/"), ("Origin", "http://localhost"),
            ("Authorization", None), ("Authorization", "Bearer incorrect"),
            ("Authorization", TOKEN), ("Content-Type", None), ("Content-Type", "text/plain"),
            ("Content-Type", "application/json; charset=utf-8"), ("Content-Encoding", "gzip"),
            ("Transfer-Encoding", "chunked"), ("Expect", "100-continue"),
        ]:
            with self.subTest(field=field, value=value):
                headers = dict(self.headers)
                if value is None:
                    del headers[field]
                else:
                    headers[field] = value
                self.assertGreaterEqual(self.request(headers=headers)[0], 400)
        self.manager.start.assert_not_called()
        self.manager.status.assert_not_called()

    def test_duplicate_headers_and_truncated_body(self):
        base = {"Host": self.host, **self.headers, "Content-Length": str(len(command()))}
        for key in [*base, "missing", "short", "negative"]:
            headers = list(base.items())
            if key in base:
                headers.append((key, base[key]))
            elif key == "missing":
                headers.pop()
            elif key == "negative":
                headers[-1] = ("Content-Length", "-1")
            request = "POST /api/run HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers)
            with socket.create_connection(self.app.server_address, timeout=2) as conn:
                conn.sendall((request+"\r\n").encode() + (b"{" if key == "short" else command()))
                conn.shutdown(socket.SHUT_WR)
                self.assertTrue(conn.recv(1024).startswith(b"HTTP/1.1 4"), key)
        self.manager.start.assert_not_called()

    def test_body_limits_and_exact_types(self):
        for body in [
            b"", b"\xff", b"null", b"[]", b"{}", command()+command(),
            command().replace(b"{", b'{"extra":1,'),
            command().replace(b"{", br'{"b\u0061tch":12,'),
            command(mode="shell"), command(mode=[]), command(request_id=KEY.upper()),
            command(request_id=KEY+"\n"), command(request_id=KEY[:-1]), command(request_id=None),
            command(batch=1), command(batch=10001), command(batch="2"), command(batch=2.0),
            command(batch=True), command(batch=float("nan")), command()+b" "*512,
        ]:
            self.assertGreaterEqual(self.request(body=body)[0], 400)
        self.manager.start.assert_not_called()

    def test_errors_are_private_and_non_boolean_start_is_invalid(self):
        self.manager.status.side_effect = RuntimeError(TOKEN)
        self.manager.start.side_effect = RuntimeError(TOKEN)
        self.assertEqual(self.request("GET", "/api/status")[0], 500)
        self.assertEqual(self.request()[0], 500)
        self.manager.status.side_effect = None
        self.manager.status.return_value = {"private": TOKEN}
        self.assertEqual(self.request("GET", "/api/status")[0], 500)
        self.manager.start.side_effect = None
        self.manager.start.return_value = 1
        self.assertEqual(self.request()[0], 500)
        for token in ("", "abc\r\n", "a b", "x"*257):
            with self.assertRaises(ValueError):
                operator_http.server(self.manager, token, 0)

    def test_idle_connection_does_not_block_status(self):
        with socket.create_connection(self.app.server_address, timeout=2) as idle:
            idle.sendall(b"GET /api/status HTTP/1.1\r\n")
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                codes = list(pool.map(lambda _: self.request("GET", "/api/status")[0], range(3)))
            self.assertEqual(codes, [200]*3)


if __name__ == "__main__":
    unittest.main()
