#!/usr/bin/env python3
"""Verify the live adapter's BusyBox Linux/amd64 pin against Docker Hub.

Uses anonymous pull access. All data stays in memory, including the short-lived
registry token. Verifies compressed layer bytes without unpacking an image.
"""
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REGISTRY = "https://registry-1.docker.io/v2/library/busybox/"
AUTH = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/busybox:pull"
DRIVER = Path(__file__).resolve().parents[1] / "adapters/virtax/src/bin/live/platform.rs"
INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def fetch(url, limit, token=None, media=None):
    req = Request(url)
    if token:
        # Registry blobs can redirect to a CDN. Never send the bearer there.
        req.add_unredirected_header("Authorization", "Bearer " + token)
    if media:
        req.add_header("Accept", media)
    with urlopen(req, timeout=20) as response:
        require(response.status == 200, "unexpected response")
        raw = response.read(limit + 1)
        require(len(raw) <= limit, "size limit exceeded")
        if media:
            require(response.headers.get_content_type() == media, "wrong document type")
            require(response.headers.get("Docker-Content-Digest") == digest(raw),
                    "registry checksum mismatch")
        return raw


def descriptor_bytes(token, desc, media=None):
    expected, size = desc["digest"], desc["size"]
    require(re.fullmatch("sha256:[0-9a-f]{64}", expected), "invalid digest")
    require(0 < size <= 16 * 1024 * 1024, "unexpected descriptor size")
    kind = "manifests/" if media else "blobs/"
    raw = fetch(REGISTRY + kind + expected, size, token, media)
    require(len(raw) == size and digest(raw) == expected, "descriptor mismatch")
    return raw


def verify():
    pins = re.findall(r'pub const IMAGE: &str\s*=\s*"docker.io/library/busybox@(sha256:[0-9a-f]{64})";',
                      DRIVER.read_text(encoding="utf-8"))
    require(len(pins) == 1, "missing or ambiguous driver pin")
    token = json.loads(fetch(AUTH, 65536))["token"]
    raw = fetch(REGISTRY + "manifests/1.37", 1024 * 1024, token, INDEX)
    index = json.loads(raw)
    require(index["schemaVersion"] == 2 and index["mediaType"] == INDEX, "invalid index")
    matches = [d for d in index["manifests"] if d["platform"]["os"] == "linux"
               and d["platform"]["architecture"] == "amd64"]
    require(len(matches) == 1, "ambiguous or missing Linux amd64 image")
    selected = matches[0]
    require(selected["mediaType"] == MANIFEST, "expected OCI manifest")
    require(selected["digest"] == pins[0], "tag drift or driver pin mismatch, review manually")
    manifest = json.loads(descriptor_bytes(token, selected, MANIFEST))
    require(manifest["schemaVersion"] == 2 and manifest["mediaType"] == MANIFEST,
            "invalid image manifest")
    config = json.loads(descriptor_bytes(token, manifest["config"]))
    require(config["architecture"] == "amd64" and config["os"] == "linux", "config mismatch")
    require(1 <= len(manifest["layers"]) <= 4, "unexpected layer count")
    for layer in manifest["layers"]:
        descriptor_bytes(token, layer)
    return {"tag": "docker.io/library/busybox:1.37", "platform": "linux/amd64",
            "index": digest(raw), "manifest": pins[0], "config": manifest["config"]["digest"],
            "layers": [layer["digest"] for layer in manifest["layers"]]}


if __name__ == "__main__":
    try:
        print(json.dumps(verify(), sort_keys=True))
    except HTTPError as exc:
        sys.exit(f"Image verification failed (HTTP {exc.code})")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Never print signed redirect URLs or response bodies.
        sys.exit("Image verification failed: " + (str(exc) if type(exc) is ValueError
                                                   else type(exc).__name__))
