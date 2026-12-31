"""Exercise the loopback registry with synthetic OCI data and no external requests."""
from http.client import HTTPResponse
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from infra import review_registry as mirror


class GradeRegistry(unittest.TestCase):
    def setUp(self):
        self.payloads = {}
        self.pins = {name: self.image(name) for name in ("busybox", "python")}
        for replacement in (patch.dict(mirror.PINS, self.pins), patch.object(mirror, "fetch", self.fetch)):
            replacement.start()
            self.addCleanup(replacement.stop)

    def image(self, name, architecture="amd64", size_error=0):
        prefix = f"/v2/library/{name}/"

        def blob(raw, media, extra=0):
            digest = mirror.digest(raw)
            self.payloads[prefix + "blobs/" + digest] = raw
            return dict(digest=digest, size=len(raw) + extra, mediaType="application/vnd.oci.image." + media)

        config = json.dumps(dict(os="linux", architecture=architecture)).encode()
        manifest = dict(schemaVersion=2, mediaType=mirror.MANIFEST, config=blob(config, "config.v1+json"),
                        layers=[blob(name.encode(), "layer.v1.tar+gzip", size_error)])
        raw = json.dumps(manifest).encode()
        pin = mirror.digest(raw)
        self.payloads[prefix + "manifests/" + pin] = raw
        return pin

    def fetch(self, url, limit, token=None, media=None):
        parsed = urlsplit(url)
        self.assertEqual(parsed.scheme, "https")
        if parsed.hostname == "auth.docker.io":
            return b'{"token":"test"}'
        self.assertEqual(parsed.hostname, "registry-1.docker.io")
        self.assertEqual(token, "test")
        return self.payloads[parsed.path]

    def test_reject_corrupt_manifest_config_or_layer_before_serving(self):
        for path, raw in self.payloads.items():
            with self.subTest(path=path), patch.dict(self.payloads, {path: raw.swapcase()}), \
                    self.assertRaises(ValueError), mirror.registry():
                self.fail("served corrupt data")

    def test_reject_wrong_platform_or_descriptor_length(self):
        for pin in (self.image("python", architecture="arm64"), self.image("python", size_error=1)):
            with self.subTest(pin=pin), patch.dict(mirror.PINS, python=pin), \
                    self.assertRaises(ValueError), mirror.registry():
                self.fail("served invalid image")

    def test_read_only_exact_paths_without_upstream_fallback(self):
        def request(method, path, status=200):
            # Feed the real request handler an HTTP message without opening a TCP socket.
            conn = Mock()
            raw = f"{method} {path} HTTP/1.0\r\n\r\n".encode()
            conn.makefile.return_value = BytesIO(raw)
            output = BytesIO()
            conn.sendall.side_effect = output.write
            handler(conn, ("127.0.0.1", 42100), listener)
            conn.makefile.return_value = BytesIO(output.getvalue())
            with HTTPResponse(conn, method=method) as response:
                response.begin()
                self.assertEqual(response.status, status)
                return response.headers, response.read()

        with patch.object(mirror, "ThreadingHTTPServer") as listener, mirror.registry() as seen, \
                patch.object(mirror, "fetch", side_effect=AssertionError("unexpected network call")) as fetch:
            address, handler = listener.call_args.args
            self.assertEqual(address[0], "127.0.0.1")
            request("GET", "/v2/")
            for path, raw in self.payloads.items():
                headers, body = request("HEAD", path)
                self.assertEqual(body, b"")
                self.assertEqual(int(headers["Content-Length"]), len(raw))
                self.assertEqual(headers["Docker-Content-Digest"], mirror.digest(raw))
            self.assertEqual(seen, set())
            prefix = "/v2/library/busybox/manifests/"
            for suffix in ("latest", self.pins["python"], self.pins["busybox"] + "/extra"):
                request("GET", prefix + suffix, 404)
            target = prefix + self.pins["busybox"]
            request("GET", "/" + target, 404)
            request("GET", target + "?tag=latest", 404)
            request("PUT", target, 501)
            self.assertEqual(seen, set())
            for path, raw in self.payloads.items():
                headers, body = request("GET", path)
                self.assertEqual(body, raw)
                if "/manifests/" in path:
                    self.assertEqual(headers["Content-Type"], mirror.MANIFEST)
            self.assertEqual(seen, set(self.pins))
            fetch.assert_not_called()
        listener.return_value.__enter__.return_value.shutdown.assert_called_once()
