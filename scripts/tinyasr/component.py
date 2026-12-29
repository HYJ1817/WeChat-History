"""Create/check a source-complete local TinyASR component, without model weights."""
from __future__ import annotations

import argparse
import ctypes
import gzip
import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/PythonWorker"))
from wechat_memory import tinyasr


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def build_manifest(source, output, cargo_version):
    # git archive on a partial clone can prefetch ALL missing model blobs even
    # with a pathspec. Archive only already checked-out tracked source files.
    names = subprocess.check_output(["git", "-C", str(source), "ls-files", "-z", "--",
        "src", "include", "Cargo.toml", "README.md", "LICENSE", "LICENSE-EXCEPTION.md"]).decode("utf-8").split("\0")
    names = sorted(name for name in names if name)
    archive = output / "tinyasr-source.tar.gz"
    with archive.open("wb") as destination, gzip.GzipFile(filename="", fileobj=destination, mode="wb", mtime=0) as packed, \
            tarfile.open(fileobj=packed, mode="w|") as tar:
        for name in names:
            path = source / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("Upstream source must be materialized regular files.")
            info = tar.gettarinfo(str(path), arcname=name)
            info.mtime = info.uid = info.gid = 0
            info.uname = info.gname = ""
            with path.open("rb") as stream:
                tar.addfile(info, stream)
    library = output / "tinyasr.dll"
    manifest = {
        "schemaVersion": 1,
        "sourceRepository": "https://github.com/dkaraush/tinyasr",
        "sourceRevision": tinyasr.SOURCE_REVISION,
        "apiVersion": tinyasr.API_VERSION,
        "target": "x86_64-pc-windows-msvc",
        "cargoVersion": cargo_version,
        "library": {"filename": library.name, "sizeBytes": library.stat().st_size, "sha256": sha256(library)},
        "sourceArchive": {"filename": archive.name, "sha256": sha256(archive)},
        "sourceFiles": {name: sha256(source / name) for name in names},
        "license": "GPL-3.0-or-later with upstream app-store permission",
        "distribution": "Local evaluation. A combined application requires GPL corresponding source and review of other bundled licenses.",
    }
    (output / "runtime.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def validate(output):
    if output.is_symlink():
        raise ValueError("Component directory cannot be a link.")
    manifest = json.loads((output / "runtime.json").read_text(encoding="utf-8"))
    if (manifest.get("schemaVersion") != 1 or manifest.get("sourceRevision") != tinyasr.SOURCE_REVISION
            or manifest.get("apiVersion") != tinyasr.API_VERSION or manifest.get("target") != "x86_64-pc-windows-msvc"):
        raise ValueError("Component source/API/target mismatch.")
    for name in ("runtime.json", "tinyasr.dll", "tinyasr-source.tar.gz", "LICENSE", "LICENSE-EXCEPTION.md", "BUILD.md"):
        path = output / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
            raise ValueError("Component is missing a regular payload/source/license file.")
    for key, filename in (("library", "tinyasr.dll"), ("sourceArchive", "tinyasr-source.tar.gz")):
        item = manifest[key]
        if item["filename"] != filename or item["sha256"] != sha256(output / filename):
            raise ValueError("Component checksum mismatch.")
    if (output / "tinyasr.dll").stat().st_size != manifest["library"]["sizeBytes"]:
        raise ValueError("Component DLL size mismatch.")
    with tarfile.open(output / "tinyasr-source.tar.gz", "r:gz") as tar:
        members = tar.getmembers()
        if {member.name for member in members} != set(manifest["sourceFiles"]):
            raise ValueError("Component source inventory mismatch.")
        for member in members:
            if not member.isfile():
                raise ValueError("Component source archive has a non-regular member.")
            with tar.extractfile(member) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != manifest["sourceFiles"][member.name]:
                    raise ValueError("Component source member checksum mismatch.")
        for name in ("LICENSE", "LICENSE-EXCEPTION.md"):
            if sha256(output / name) != manifest["sourceFiles"][name]:
                raise ValueError("Component license does not match the pinned source.")
    if sys.platform == "win32":
        library = ctypes.CDLL(str((output / "tinyasr.dll").resolve()), winmode=0x1100)
        library.tinyasr_version.restype = ctypes.c_uint32
        if library.tinyasr_version() != tinyasr.API_VERSION:
            raise ValueError("Component C API mismatch.")
    print("TinyASR component/source/license checks passed.")


def evaluation_source(app, state_file):
    state = json.loads(state_file.read_text(encoding="utf-8"))
    source = state["source"]
    destination = app / "LICENSES/tinyasr-evaluation"
    destination.mkdir(parents=True)
    archive = destination / "WeChat-History-source.tar.gz"
    with archive.open("xb") as target, gzip.GzipFile(filename="", fileobj=target, mode="wb", mtime=0) as packed, \
            tarfile.open(fileobj=packed, mode="w|") as tar:
        for item in source["files"]:
            if item.get("deleted"):
                continue
            path = ROOT / item["path"]
            if path.is_symlink() or not path.is_file() or sha256(path) != item["sha256"]:
                raise ValueError("Host source changed during TinyASR evaluation build.")
            info = tar.gettarinfo(str(path), arcname=item["path"])
            info.mtime = info.uid = info.gid = 0
            info.uname = info.gname = ""
            with path.open("rb") as stream:
                tar.addfile(info, stream)
    (destination / "SOURCE-SNAPSHOT.json").write_text(json.dumps(source, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (destination / "DISTRIBUTION.md").write_text(
        "# Local TinyASR evaluation build\n\n"
        "This build includes GPL-3.0-or-later TinyASR code. The host project's original MIT notices remain in effect for its original source; they do not relicense the combined build as MIT-only.\n\n"
        "The exact TinyASR source, GPL and app-store additional permission are in worker/tinyasr. The host source snapshot and archive are here. Rebuild steps for the app and its pinned dependencies are in that archive; TinyASR has its own BUILD.md.\n\n"
        "This is a local evaluation candidate, not a completed distribution/legal review. Other bundled components retain their licenses and requirements. The release packaging script refuses this build.\n", encoding="utf-8")
    marker = {"schemaVersion": 1, "scope": "local-evaluation-only", "license": "GPL-3.0-or-later with upstream app-store permission",
              "sourceRevision": tinyasr.SOURCE_REVISION, "modelRevision": tinyasr.MODEL_REVISION,
              "hostHead": source["headCommit"], "hostSnapshotCommitted": source["snapshotCommitted"],
              "hostSource": {"filename": "LICENSES/tinyasr-evaluation/WeChat-History-source.tar.gz", "sha256": sha256(archive)},
              "distribution": "Combined-product GPL and other bundled-license conditions are not approved by this evaluation."}
    (app / "TINYASR-EVALUATION.json").write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("manifest", "validate", "evaluation-source"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--cargo-version", default="")
    parser.add_argument("--source-state", type=Path)
    args = parser.parse_args()
    if args.command == "manifest":
        build_manifest(args.source, args.directory, args.cargo_version)
    elif args.command == "validate":
        validate(args.directory)
    else:
        evaluation_source(args.directory, args.source_state)


if __name__ == "__main__":
    main()
