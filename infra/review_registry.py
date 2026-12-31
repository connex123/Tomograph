"""Stage two verified Linux/amd64 OCI images and serve only those bytes on loopback."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_native_ledger import GRADE_IMAGE, IMAGE
from verify_image import AUTH, MANIFEST, REGISTRY, digest, fetch, require

ADDRESS = ("127.0.0.1", 5199)
PINS = {"busybox": IMAGE.split("@")[1], "python": GRADE_IMAGE.split("@")[1]}
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
CONFIG_TYPES = {"application/vnd.oci.image.config.v1+json", "application/vnd.docker.container.image.v1+json"}
LAYER_TYPES = {"application/vnd.oci.image.layer.v1.tar+gzip", "application/vnd.docker.image.rootfs.diff.tar.gzip"}
MIB = 1024 * 1024


def stage(repo, pin):
    require(re.fullmatch("sha256:[0-9a-f]{64}", pin), "invalid image pin")
    token = json.loads(fetch(AUTH.replace("busybox", repo), 65536))["token"]
    base = REGISTRY.replace("busybox", repo)
    prefix = f"/v2/library/{repo}/"
    manifest = "manifests/" + pin
    try:
        raw = fetch(base + manifest, MIB, token, MANIFEST)
        media = MANIFEST
    except ValueError as exc:
        if str(exc) != "wrong document type":
            raise
        media = DOCKER_MANIFEST
        raw = fetch(base + manifest, MIB, token, media)
    require(digest(raw) == pin, "manifest digest mismatch")
    doc = json.loads(raw)
    require(doc["schemaVersion"] == 2 and doc["mediaType"] == media, "invalid manifest")
    require(1 <= len(doc["layers"]) <= 16, "unexpected layer count")
    files = {prefix + manifest: (raw, media, pin, repo)}
    remaining = 512 * MIB
    for i, desc in enumerate([doc["config"], *doc["layers"]]):
        expected, size = desc["digest"], desc["size"]
        require(re.fullmatch("sha256:[0-9a-f]{64}", expected), "invalid descriptor digest")
        require(desc["mediaType"] in (LAYER_TYPES if i else CONFIG_TYPES), "invalid descriptor type")
        require(type(size) is int and 0 < size <= min(remaining, (256 if i else 2) * MIB),
                "unexpected descriptor size")
        remaining -= size
        path = "blobs/" + expected
        data = fetch(base + path, size, token)
        require(len(data) == size and digest(data) == expected, "descriptor mismatch")
        if not i:
            config = json.loads(data)
            require(config["architecture"] == "amd64" and config["os"] == "linux", "config mismatch")
        files[prefix + path] = (data, "application/octet-stream", expected, None)
    return files


@contextmanager
def registry(tls=None):
    """Fetch before listening. Yield the repositories whose manifests were served by GET."""
    files = {"/v2/": (b"{}", "application/json", None, None)}
    for repo, pin in PINS.items():
        files.update(stage(repo, pin))
    served = set()

    class Handler(BaseHTTPRequestHandler):
        timeout = 20

        def log_message(self, *args):
            pass

        def do_HEAD(self):
            # The base handler normalizes leading double slashes. Match the raw target too.
            if self.path not in files or self.requestline.split()[1] != self.path:
                self.send_error(404)
                return
            data, media, checksum, name = files[self.path]
            self.send_response(200)
            self.send_header("Docker-Distribution-Api-Version", "registry/2.0")
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            if checksum:
                self.send_header("Docker-Content-Digest", checksum)
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(data)
                if name:
                    served.add(name)

        do_GET = do_HEAD

    with ThreadingHTTPServer(ADDRESS, Handler) as server:
        if tls is not None:
            server.socket = tls.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            yield served
        finally:
            server.shutdown()
            thread.join()
