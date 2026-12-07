"""Rebuild a Docker-save archive using verified base/vendor layers from 1.2.0.

For normal source builds use Dockerfile. This release helper is for environments
without a Docker daemon. Requires the extracted prior docker-save archive.
"""

from __future__ import annotations
import argparse
import copy
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import re
from pathlib import Path
import shutil
import tarfile


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pack(previous: Path, output: Path, work: Path):
    project = Path(__file__).resolve().parents[1]
    version = re.search(r'__version__ = "([^"]+)"', (project / "canalwatch/__init__.py").read_text())[1]
    manifest = json.loads((previous / "manifest.json").read_text())[0]
    old_config = json.loads((previous / manifest["Config"]).read_text())
    assert digest(previous / manifest["Config"]) == manifest["Config"].removesuffix(".json")
    for layer, diff in zip(manifest["Layers"], old_config["rootfs"]["diff_ids"]):
        assert digest(previous / layer) == diff.split(":")[1], layer
    work.mkdir(parents=True, exist_ok=True)
    application = work / "application"
    if application.exists():
        raise RuntimeError("Use an empty build workspace")
    application.mkdir()
    with tarfile.open(previous / manifest["Layers"][-1]) as archive:
        # Keep the prior permissions (executable vendor libraries and scripts): an extract
        # on Windows loses them.
        prior_modes = {m.name.removeprefix("./"): m.mode for m in archive.getmembers()}
        archive.extractall(application, filter="data")
    assert digest(project / "requirements.txt") == digest(application / "app/requirements.txt"), (
        "Dependencies changed; use a fresh Docker build"
    )
    shutil.rmtree(application / "app/canalwatch")
    shutil.copytree(
        project / "canalwatch",
        application / "app/canalwatch",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    for path in list(application.rglob("__pycache__")):
        shutil.rmtree(path)
    layer_file = work / "layer.tar"
    timestamp = datetime.now(timezone.utc)

    def attributes(info):
        info.uid, info.gid = (99, 100) if info.name == "data" else (0, 0)
        info.uname = info.gname = ""
        info.mode = prior_modes.get(info.name, 0o755 if info.isdir() else 0o644)
        info.mtime = int(timestamp.timestamp())
        return info

    with tarfile.open(layer_file, "w", format=tarfile.PAX_FORMAT) as archive:
        for path in sorted(application.iterdir()):
            archive.add(path, arcname=path.name, filter=attributes)
    layer_id = digest(layer_file)
    config = copy.deepcopy(old_config)
    config["created"] = timestamp.isoformat().replace("+00:00", "Z")
    config["config"]["Labels"]["org.opencontainers.image.version"] = version
    config["rootfs"]["diff_ids"][-1] = "sha256:" + layer_id
    config["history"][-1] = {
        "created": config["created"],
        "created_by": f"CanalWatch {version} source + unchanged locked vendor dependencies",
        "comment": "Application layer assembled without a Docker daemon",
    }
    blob = json.dumps(config, separators=(",", ":"), sort_keys=True).encode()
    image_id = hashlib.sha256(blob).hexdigest()
    new_manifest = [
        {
            "Config": image_id + ".json",
            "RepoTags": [f"canalwatch:{version}"],
            "Layers": manifest["Layers"][:-1] + [layer_id + "/layer.tar"],
        }
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    with (
        output.open("wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0, compresslevel=6) as gz,
        tarfile.open(fileobj=gz, mode="w|") as archive,
    ):

        def add_bytes(name, data):
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o644
            archive.addfile(entry, io.BytesIO(data))

        add_bytes("manifest.json", json.dumps(new_manifest).encode())
        add_bytes(image_id + ".json", blob)
        for layer in manifest["Layers"][:-1]:
            archive.add(previous / layer, arcname=layer, recursive=False)
        archive.add(layer_file, arcname=layer_id + "/layer.tar", recursive=False)
    info = {
        "version": version,
        "image_tag": f"canalwatch:{version}",
        "image_id": "sha256:" + image_id,
        "architecture": "linux/amd64",
        "base_image": "python:3.12-slim-bookworm@"
        + config["config"]["Labels"]["org.opencontainers.image.base.digest"],
        "python_version": "3.12.14",
        "created_at": config["created"],
        "archive_name": output.name,
        "archive_sha256": digest(output),
        "archive_bytes": output.stat().st_size,
        "runtime_requirements_sha256": digest(project / "requirements.txt"),
        "build_method": "Digest-verified prior base layers and unchanged locked vendor dependencies with updated application layer; no Docker daemon",
        "docker_runtime_tested": False,
    }
    (project / "BUILD-INFO.json").write_text(json.dumps(info, indent=2) + "\n")
    print(json.dumps(info, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("work", type=Path)
    a = p.parse_args()
    pack(a.previous, a.output, a.work)
