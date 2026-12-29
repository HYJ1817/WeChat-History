#!/usr/bin/env python3
"""Local release provenance and explicit, fail-closed archive construction.

Use the project interpreter with -I -B -X utf8. This tool never runs the app,
worker or installer, collects acceptance, signs code, or downloads anything.
BUILD-INFO is an integrity record, NOT a signed attestation or acceptance report.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import sys
from datetime import datetime, timezone
import xml.etree.ElementTree as ET
import zipfile

SCHEMA = 1
BUILD_INFO = "BUILD-INFO.json"
SOURCE_MANIFEST = "BUILD-SOURCE-MANIFEST.json"
APP_NAME = "WeChat-History"
APP_DIR_NAME = "微信记忆App"
NATIVE_EXE = "WeChat-History.exe"
WORKER_EXE = "worker/WechatMemory.Worker.exe"
SDK_LICENSE = "LICENSES/microsoft-windows-sdk/sdk_license.rtf"
APP_SDK_PACKAGE = "microsoft.windowsappsdk.winui/2.7.0"
APP_SDK_LICENSE = f"LICENSES/native-runtime/{APP_SDK_PACKAGE}/license.txt"
SDK_LICENSE_BYTES = 246945
SDK_LICENSE_SHA256 = "dd07eb178e00c6bba4148457fc00ff77cd4887eb521d504186fe59c9ec8bbe62"
EXCLUDED_PAYLOAD_COMPONENTS = {
    ".git", ".tools", ".venv", ".vs", "__pycache__", ".pytest_cache",
    "artifacts", "reference", "worker-build", "worker-dist", "worker-spec",
    "smoke-data", "ai-worker-smoke", "fixtures", "fixture", "demo", "tests",
    "testresults", "logs", "settings", "exports", "obj", "bin", "build",
}
PRIVATE_NAMES = {"ai-settings.json", "local.settings.json", ".env", "credentials.json"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
FFMPEG_BYTES = 2855936
FFMPEG_SHA256 = "bebffbc9d60f02bc6c71dadf3e34edd13f1e802e23a0d7839c3f282599664f2d"
FFMPEG_SOURCE_BYTES = 17481689
FFMPEG_SOURCE_SHA256 = "6a6f96238d207ef60c7a8a09e818c35ed0ef3b3fb21a8e414b7c7f18a955de43"
FFMPEG_SOURCE_FILENAME = "ffmpeg-9.0.3-zlib-1.4-minimal-sources-20261130-public-sanitized.zip"
FFMPEG_PAYLOAD = "worker/ffmpeg/ffmpeg.exe"
NSIS_COMPILER_BYTES = 467968
NSIS_COMPILER_SHA256 = "be8265b2c6705c6451c899c37c49f1f4a6d4592007fbbc420e1e488b57b48b8a"
NSIS_COMPILER_VERSION = b"v3.10"


class ReleaseError(RuntimeError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical_json(value)).hexdigest()


def load_json(path):
    with Path(path).open("r", encoding="utf-8-sig") as stream:
        return json.load(stream)


def write_new_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


def is_reparse(path):
    value = Path(path).lstat()
    return stat.S_ISLNK(value.st_mode) or bool(getattr(value, "st_file_attributes", 0) & 0x400)


def safe_relative(value):
    path = PurePosixPath(value)
    if (not value or "\\" in value or path.is_absolute() or str(path) != value
            or any(part in (".", "..") or ":" in part for part in path.parts)):
        raise ReleaseError(f"Unsafe manifest path: {value!r}")
    return path


def private_path(relative):
    parts = [p.casefold() for p in PurePosixPath(relative).parts]
    return (any(p in PRIVATE_NAMES or p.startswith(".env.") or p.startswith("ai-keys-")
                for p in parts) or "settings" in parts or "logs" in parts
            or any(p.endswith((".db", ".sqlite", ".sqlite3", ".key", ".log")) or ".db-" in p for p in parts))


def assert_payload_name(relative):
    safe_relative(relative)
    parts = [p.casefold() for p in PurePosixPath(relative).parts]
    # Cover the ENTIRE payload, including license metadata and empty directories,
    # not just worker modules. Normalize Python distribution separators/case.
    if "imageio-ffmpeg" in re.sub(r"[-_.]+", "-", relative.casefold()):
        raise ReleaseError(f"Forbidden imageio_ffmpeg payload path: {relative}")
    # Fail BEFORE hashing or opening possible user data; never silently discard it.
    if private_path(relative) or any(p in EXCLUDED_PAYLOAD_COMPONENTS for p in parts):
        raise ReleaseError(f"Non-product/private payload path is not permitted: {relative}")
    if "ffmpeg" in parts[-1] and parts[-1].endswith(".zip"):
        raise ReleaseError("FFmpeg source archive must be a separate release asset, not an application payload file.")
    if parts[-1] in {"makensis.exe", "cl.exe", "csc.exe", "dotnet.exe"}:
        raise ReleaseError(f"Compiler/tool executable is not a product payload: {relative}")
    if parts[0] not in {"licenses", "docs"} and Path(parts[-1]).suffix in {
        ".csproj", ".sln", ".slnx", ".obj", ".spec", ".nsi", ".whl", ".nupkg",
    }:
        raise ReleaseError(f"Build input/work file is not a product payload: {relative}")


def regular_file(path):
    path = Path(path)
    if is_reparse(path) or not path.is_file():
        raise ReleaseError(f"Expected a regular, non-reparse file: {path}")
    return path


def file_record(path, name=None):
    path = regular_file(path)
    before = path.stat()
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ReleaseError(f"File changed while hashing: {path}")
    return {"path": name or path.name, "bytes": after.st_size, "sha256": hasher.hexdigest()}


def all_files(root, *, payload=False):
    root = Path(root)
    if is_reparse(root) or not root.is_dir():
        raise ReleaseError(f"Expected a non-reparse directory: {root}")
    names = []
    folded = set()
    for directory, directories, files in os.walk(root, followlinks=False):
        for name in sorted(directories + files):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            safe_relative(relative)
            if payload:
                assert_payload_name(relative)
            if is_reparse(path):
                raise ReleaseError(f"Reparse points are not permitted: {relative}")
            if relative.casefold() in folded:
                raise ReleaseError(f"Case-colliding payload path: {relative}")
            folded.add(relative.casefold())
        for name in sorted(files):
            names.append((Path(directory) / name).relative_to(root).as_posix())
    return sorted(names)


def inventory(root, *, exclude=()):
    return [file_record(Path(root) / name, name) for name in all_files(root, payload=True) if name not in exclude]


def run_checked(arguments, *, cwd=None, env=None):
    result = subprocess.run([str(x) for x in arguments], cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        # Git errors may expose local paths but are kept locally; no network use.
        raise ReleaseError(f"Command failed ({result.returncode}): {arguments[0]}\n"
                           + result.stderr.decode("utf-8", errors="replace")[:4000])
    return result.stdout


def git(root, *arguments):
    return run_checked(["git", "-c", "core.quotepath=false", "-C", str(root), *arguments])


def source_snapshot(root):
    """Hash every tracked and nonignored untracked source, including deletions.

    Ignored build/dependency/output trees are not source. Toolchain/dependency
    metadata is bound separately. Refuse hidden-index flags and submodules rather
    than asserting a committed source identity Git's normal status may overlook.
    """
    root = Path(root).resolve()
    if Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel")).strip()).resolve() != root:
        raise ReleaseError("Project root must be the Git worktree root.")
    head = git(root, "rev-parse", "HEAD").decode("ascii").strip()
    tree = git(root, "rev-parse", "HEAD^{tree}").decode("ascii").strip()
    flags = git(root, "ls-files", "-v", "-z").split(b"\0")
    if any(row and (row[:1].islower() or row[:1] == b"S") for row in flags):
        raise ReleaseError("assume-unchanged/skip-worktree source is not supported; restore normal index visibility.")
    staged = git(root, "ls-files", "--stage", "-z")
    if any(row.startswith(b"160000 ") for row in staged.split(b"\0")):
        raise ReleaseError("Submodule source needs a dedicated provenance policy; refusing to under-record it.")
    status_before = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none")
    names = set(filter(None, git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split(b"\0")))
    # Ignored .cs/.py/assets can still be consumed by build globs/imports. Bind
    # ignored material in actual source trees too, except known generated output.
    # Such a snapshot is candidate-only even if normal Git status says clean.
    ignored = git(root, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--",
                  "src", "scripts", "LICENSES", "docs", "Directory.Build.*", "Directory.Packages.props",
                  "global.json", "NuGet.Config", "nuget.config", "pyproject.toml").split(b"\0")
    ignored_inputs = set()
    for name in filter(None, ignored):
        parts = PurePosixPath(name.decode("utf-8", errors="strict")).parts
        if (not any(part.casefold() in {"bin", "obj", "__pycache__", ".vs", ".pytest_cache"} for part in parts)
                and Path(parts[-1]).suffix.casefold() not in {".pyc", ".pyo"}):
            ignored_inputs.add(name)
    names.update(ignored_inputs)
    # Include paths deleted/staged out of the index relative to HEAD.
    names.update(filter(None, git(root, "ls-tree", "-r", "--name-only", "-z", "HEAD").split(b"\0")))
    records = []
    for raw in sorted(names):
        relative = raw.decode("utf-8", errors="strict")
        safe_relative(relative)
        if private_path(relative):
            raise ReleaseError(f"Private data is tracked/nonignored; refusing to read it: {relative}")
        path = root / relative
        # A reparse ancestor is as unsafe as a linked leaf.
        cursor = root
        for component in PurePosixPath(relative).parts[:-1]:
            cursor /= component
            if cursor.exists() and is_reparse(cursor):
                raise ReleaseError(f"Reparse source ancestor: {relative}")
        if path.exists() or path.is_symlink():
            record = file_record(path, relative)
            # Also catch touch/edit-then-revert changes across the build boundary,
            # even when the final bytes and Git dirty-status text are unchanged.
            record["lastWriteTimeNs"] = path.stat().st_mtime_ns
            records.append(record)
        else:
            records.append({"path": relative, "deleted": True})
    status_after = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none")
    if (status_after != status_before or git(root, "rev-parse", "HEAD").decode("ascii").strip() != head
            or git(root, "ls-files", "--stage", "-z") != staged):
        raise ReleaseError("Source/index changed while capturing build inputs.")
    dirty = bool(status_after) or bool(ignored_inputs)
    return {"schemaVersion": SCHEMA, "headCommit": head, "headTree": tree,
            "dirty": dirty, "snapshotCommitted": not dirty,
            "identityKind": "dirty-working-tree" if dirty else "git-clean-working-tree",
            "statusPorcelainSha256": hashlib.sha256(status_after).hexdigest(),
            "indexEntriesSha256": hashlib.sha256(staged).hexdigest(),
            "scope": "All tracked/nonignored untracked worktree files plus ignored inputs under source/docs/license/script roots (except generated bin/obj/bytecode); raw on-disk bytes. Ignored tool/dependency trees are recorded separately. Not a reproducibility attestation.",
            "ignoredBuildInputPaths": [name.decode("utf-8") for name in sorted(ignored_inputs)],
            "files": records}


def assert_source_unchanged(root, expected):
    current = source_snapshot(root)
    if current != expected:
        raise ReleaseError("Build source changed since capture; discard this candidate as a release input and rebuild in a fresh output root.")


def project_version(root):
    element = ET.parse(Path(root) / "src/NativeApp/WeChat-History.csproj").getroot()
    def one(name):
        values = [x.text.strip() for x in element.iter(name) if x.text]
        if len(values) != 1:
            raise ReleaseError(f"Expected one explicit project {name}.")
        return values[0]
    version = one("Version")
    if not VERSION_RE.fullmatch(version):
        raise ReleaseError("Release version must be an explicit three-part numeric version.")
    result = {"version": version, "fileVersion": one("FileVersion"), "assemblyVersion": one("AssemblyVersion")}
    if result["fileVersion"] != version + ".0" or result["assemblyVersion"] != version + ".0":
        raise ReleaseError("Project Version/FileVersion/AssemblyVersion disagree.")
    return result


def toolchain_snapshot(dotnet):
    dotnet = Path(dotnet).resolve()
    packages = []
    for distribution in importlib.metadata.distributions():
        # Only dependency metadata, never settings, package imports or user data.
        record = {"name": distribution.metadata["Name"], "version": distribution.version}
        for filename in ("METADATA", "RECORD", "WHEEL"):
            text = distribution.read_text(filename)
            if text is not None:
                record[filename.lower() + "Sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        packages.append(record)
    sdk_version = run_checked([dotnet, "--version"]).decode("utf-8-sig").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", sdk_version):
        raise ReleaseError("Unexpected dotnet SDK version response.")
    sdk_root = dotnet.parent / "sdk" / sdk_version
    sdk_files = ["MSBuild.dll", "dotnet.dll", "Roslyn/bincore/csc.dll"]
    return {"python": {"version": sys.version, "executable": file_record(sys.executable),
                        "baseExecutable": file_record(getattr(sys, "_base_executable", sys.executable))},
            "dotnet": {"executable": file_record(dotnet), "sdkVersion": sdk_version,
                       "sdkFiles": [file_record(sdk_root / name, name) for name in sdk_files]},
            "pythonDistributions": sorted(packages, key=lambda x: (str(x["name"]).casefold(), x["version"])),
            "dependencyScope": "Installed distribution metadata/RECORD hashes, not a hash of every installed dependency byte."}


def check_pe(path, *, machine=None, require_entry=True):
    """Reject text, empty stubs, malformed/truncated and non-executable PE files.

    Structural screening is not malware detection or a signature/trust check.
    Do not execute an input EXE to find its identity or version.
    """
    path = regular_file(path)
    size = path.stat().st_size
    with path.open("rb") as stream:
        dos = stream.read(64)
        if len(dos) != 64 or dos[:2] != b"MZ":
            raise ReleaseError(f"Not a Windows PE executable (possibly synthetic/plaintext): {path.name}")
        offset = struct.unpack_from("<I", dos, 60)[0]
        if offset < 64 or offset > min(size - 24, 16 * 1024 * 1024):
            raise ReleaseError("Invalid PE header offset.")
        stream.seek(offset)
        header = stream.read(24)
        if header[:4] != b"PE\0\0":
            raise ReleaseError("Missing PE signature.")
        actual_machine, count, _, _, _, optional_size, characteristics = struct.unpack("<HHIIIHH", header[4:])
        if actual_machine not in (0x14C, 0x8664) or machine is not None and actual_machine != machine:
            raise ReleaseError("Unexpected PE machine architecture.")
        if not 1 <= count <= 96 or optional_size < 96 or not characteristics & 0x2:
            raise ReleaseError("Invalid PE executable/section metadata.")
        optional = stream.read(optional_size)
        if len(optional) != optional_size or struct.unpack_from("<H", optional)[0] not in (0x10B, 0x20B):
            raise ReleaseError("Invalid PE optional header.")
        entry = struct.unpack_from("<I", optional, 16)[0]
        table = stream.read(count * 40)
        if len(table) != count * 40:
            raise ReleaseError("Truncated PE section table.")
        entry_found = False
        for index in range(count):
            section = table[index * 40:(index + 1) * 40]
            virtual_size, virtual_address, raw_size, raw_offset = struct.unpack_from("<IIII", section, 8)
            flags = struct.unpack_from("<I", section, 36)[0]
            if raw_size and (raw_offset < offset + 24 + optional_size + count * 40 or raw_offset + raw_size > size):
                raise ReleaseError("PE section contents are truncated/overlapping headers.")
            if flags & 0x20000000 and raw_size and virtual_address <= entry < virtual_address + min(raw_size, virtual_size or raw_size):
                entry_found = True
        if require_entry and not entry_found:
            raise ReleaseError("PE entry point is not backed by an executable section.")
    return {"format": "PE32+" if actual_machine == 0x8664 else "PE32", "machine": hex(actual_machine)}


def windows_file_version(path):
    if os.name != "nt":
        raise ReleaseError("Windows version-resource validation is required; run packaging on Windows.")
    from ctypes import wintypes
    library = ctypes.WinDLL("version", use_last_error=True)
    size_fn = library.GetFileVersionInfoSizeW
    size_fn.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    size_fn.restype = wintypes.DWORD
    read_fn = library.GetFileVersionInfoW
    read_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    read_fn.restype = wintypes.BOOL
    query = library.VerQueryValueW
    query.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    query.restype = wintypes.BOOL
    ignored = wintypes.DWORD()
    size = size_fn(str(path), ctypes.byref(ignored))
    if not size:
        raise ReleaseError(f"Missing Windows version resource: {Path(path).name}")
    buffer = ctypes.create_string_buffer(size)
    if not read_fn(str(path), 0, size, buffer):
        raise ReleaseError("Cannot read Windows version resource.")
    pointer, length = ctypes.c_void_p(), wintypes.UINT()
    if not query(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)) or length.value < 52:
        raise ReleaseError("Missing VS_FIXEDFILEINFO.")
    values = struct.unpack("<13I", ctypes.string_at(pointer, 52))
    if values[0] != 0xFEEF04BD:
        raise ReleaseError("Invalid VS_FIXEDFILEINFO signature.")
    def version(high, low):
        return ".".join(str(x) for x in (high >> 16, high & 65535, low >> 16, low & 65535))
    result = {"fileVersion": version(values[2], values[3]), "productVersion": version(values[4], values[5])}
    if query(buffer, "\\VarFileInfo\\Translation", ctypes.byref(pointer), ctypes.byref(length)) and length.value >= 4:
        language, codepage = struct.unpack("<HH", ctypes.string_at(pointer, 4))
        for key in ("ProductName", "FileDescription"):
            if query(buffer, f"\\StringFileInfo\\{language:04x}{codepage:04x}\\{key}", ctypes.byref(pointer), ctypes.byref(length)):
                result[key] = ctypes.wstring_at(pointer, max(0, length.value - 1))
    return result


def assert_binary_version(path, expected, *, machine=0x8664):
    structure = check_pe(path, machine=machine, require_entry=Path(path).suffix.casefold() != ".dll")
    version = windows_file_version(path)
    if version["fileVersion"] != expected + ".0" or version["productVersion"] != expected + ".0":
        raise ReleaseError(f"PE version mismatch: {Path(path).name}; expected {expected}.0, got {version}")
    return {**structure, **version}


def validate_ffmpeg(path):
    record = file_record(path, FFMPEG_PAYLOAD)
    if record["bytes"] != FFMPEG_BYTES or record["sha256"] != FFMPEG_SHA256:
        raise ReleaseError("FFmpeg input size/SHA256 is not the required external build identity; no ambient fallback is permitted.")
    check_pe(path, machine=0x8664)
    return record


def validate_ffmpeg_source(path):
    record = file_record(path, FFMPEG_SOURCE_FILENAME)
    if record["bytes"] != FFMPEG_SOURCE_BYTES or record["sha256"] != FFMPEG_SOURCE_SHA256:
        raise ReleaseError("FFmpeg source ZIP size/SHA256 does not match the required separate release asset.")
    return record


def check_ffmpeg(args):
    validate_ffmpeg(args.ffmpeg_path)


def validate_worker_ffmpeg(app):
    worker_root = Path(app) / "worker"
    names = all_files(worker_root, payload=True)
    for directory, directories, _ in os.walk(worker_root):
        for name in directories:
            if "imageio_ffmpeg" in name.casefold().replace("-", "_"):
                raise ReleaseError(f"Ambient imageio_ffmpeg directory is forbidden in the final worker: {name}")
    for name in names:
        folded = name.casefold().replace("-", "_")
        if "imageio_ffmpeg" in folded:
            raise ReleaseError(f"Ambient imageio_ffmpeg is forbidden in the final worker: {name}")
        if "ffmpeg" in Path(folded).name and Path(folded).suffix in {".exe", ".zip"} and name != "ffmpeg/ffmpeg.exe":
            raise ReleaseError(f"Unexpected FFmpeg executable/source archive in worker: {name}")
    if "ffmpeg/ffmpeg.exe" not in names:
        raise ReleaseError("Explicit worker/ffmpeg/ffmpeg.exe is missing.")
    return validate_ffmpeg(Path(app) / FFMPEG_PAYLOAD)


def check_worker_ffmpeg(args):
    validate_worker_ffmpeg(args.app_directory)


def begin(args):
    source = source_snapshot(args.project_root)
    if source["dirty"] and not args.allow_dirty_source:
        raise ReleaseError("Dirty source is not a committed release. Use -AllowDirtySource only for an explicit candidate build.")
    # A second byte-level pass catches an in-flight file change even if status was
    # already dirty before capture. Build completion repeats this check.
    assert_source_unchanged(args.project_root, source)
    version = project_version(args.project_root)
    if args.check_only:
        return
    write_new_json(args.state_file, {"schemaVersion": SCHEMA, "startedAtUtc": utc_now(),
                                    "version": version, "source": source})


def environment(args):
    state = load_json(args.state_file)
    assert_source_unchanged(args.project_root, state["source"])
    toolchain = toolchain_snapshot(args.dotnet)
    write_new_json(args.environment_file, {"schemaVersion": SCHEMA, "toolchain": toolchain})


def required_layout(app):
    # Inspect names before reading anything that could be settings/logs.
    names = set(all_files(app, payload=True))
    required = {NATIVE_EXE, WORKER_EXE, "WeChat-History.dll", "WeChat-History.deps.json",
                "WeChat-History.runtimeconfig.json", "WeChat-History.pri", "Assets/app.ico",
                "README.md", "使用说明.md", "LICENSE", "THIRD_PARTY_NOTICES.md", SDK_LICENSE, APP_SDK_LICENSE}
    missing = sorted(required - names)
    if missing:
        raise ReleaseError("Incomplete application layout: " + ", ".join(missing))
    if not any(re.fullmatch(r"worker/_internal/python3\d+\.dll", name, re.I) for name in names):
        raise ReleaseError("Missing bundled onedir Python runtime.")
    return names


def resolved_native_inputs(assets, deps):
    assets_value, deps_value = load_json(assets), load_json(deps)
    libraries = assets_value.get("libraries")
    published = deps_value.get("libraries")
    if not isinstance(libraries, dict) or not isinstance(published, dict):
        raise ReleaseError("Resolved assets/deps library graphs are missing.")
    return {"projectAssets": file_record(assets, "src/NativeApp/obj/project.assets.json"),
            "publishedDeps": file_record(deps, "WeChat-History.deps.json"),
            "restoredLibraries": sorted(libraries), "publishedLibraries": sorted(published)}


def finalize(args):
    app = Path(args.app_directory).resolve()
    state, env = load_json(args.state_file), load_json(args.environment_file)
    if (app / BUILD_INFO).exists() or (app / SOURCE_MANIFEST).exists():
        raise ReleaseError("A previous BUILD-INFO/source manifest exists; use a fresh build output.")
    assert_source_unchanged(args.project_root, state["source"])
    if project_version(args.project_root) != state["version"]:
        raise ReleaseError("Source version changed during build.")
    if toolchain_snapshot(args.dotnet) != env["toolchain"]:
        raise ReleaseError("Toolchain/dependency metadata changed during build.")
    required_layout(app)
    ffmpeg_input = validate_ffmpeg(args.ffmpeg_input)
    if validate_worker_ffmpeg(app) != ffmpeg_input:
        raise ReleaseError("Copied FFmpeg differs from the explicit external build input.")
    version = state["version"]["version"]
    native = assert_binary_version(app / NATIVE_EXE, version)
    # The worker uses PyInstaller's own version, not the app's version resource.
    worker = check_pe(app / WORKER_EXE, machine=0x8664)
    inputs = resolved_native_inputs(args.assets, app / "WeChat-History.deps.json")
    source = state["source"]
    write_new_json(app / SOURCE_MANIFEST, source)
    payload = inventory(app, exclude=(BUILD_INFO,))
    assert_source_unchanged(args.project_root, source)
    if inputs != resolved_native_inputs(args.assets, app / "WeChat-History.deps.json"):
        raise ReleaseError("Resolved native assets/deps changed during provenance finalization.")
    source_record = file_record(app / SOURCE_MANIFEST, SOURCE_MANIFEST)
    records = {record["path"]: record for record in payload}
    info = {"schemaVersion": SCHEMA, "application": APP_NAME, **state["version"],
            "startedAtUtc": state["startedAtUtc"], "completedAtUtc": utc_now(),
            "source": {key: source[key] for key in ("headCommit", "headTree", "dirty", "snapshotCommitted", "identityKind")},
            "sourceManifest": source_record, "sourceSnapshotSha256": digest(source),
            "toolchain": env["toolchain"], "resolvedNativeInputs": inputs,
            "native": {**records[NATIVE_EXE], **native}, "worker": {**records[WORKER_EXE], **worker},
            "externalInputs": {"ffmpeg": {**ffmpeg_input,
                "origin": "Explicit -FfmpegPath; separately built external input, not claimed to be committed in this Git tree.",
                "sourceArchiveRequirement": {"bytes": FFMPEG_SOURCE_BYTES, "sha256": FFMPEG_SOURCE_SHA256,
                                             "distribution": "Separate release asset, never inside the worker/app payload."}}},
            "payloadManifest": payload, "payloadManifestSha256": digest(payload),
            "smokeTest": args.smoke_test, "productAcceptance": "not-asserted",
            "scope": "Local integrity/provenance only; not a signed attestation, reproducible-build proof, legal approval or product acceptance."}
    # BUILD-INFO is the completion marker and is written only after all checks.
    write_new_json(app / BUILD_INFO, info)


def indexed_records(records):
    if not isinstance(records, list) or not records:
        raise ReleaseError("Missing file manifest.")
    result, folded = {}, set()
    for record in records:
        name = record.get("path", "")
        safe_relative(name)
        if name.casefold() in folded or not SHA256_RE.fullmatch(str(record.get("sha256", ""))) or type(record.get("bytes")) is not int or record["bytes"] < 0:
            raise ReleaseError("Malformed/duplicate file manifest entry.")
        folded.add(name.casefold())
        result[name] = record
    return result


def assert_file_record(path, record):
    if file_record(path, record["path"]) != {key: record[key] for key in ("path", "bytes", "sha256")}:
        raise ReleaseError(f"File no longer matches its build manifest: {record['path']}")


def verify_license_integrity(app, source, info):
    source_files = {x["path"]: x for x in source["files"] if not x.get("deleted")}
    sdk_record = source_files.get(SDK_LICENSE)
    if not sdk_record or (sdk_record.get("bytes"), sdk_record.get("sha256")) != (SDK_LICENSE_BYTES, SDK_LICENSE_SHA256):
        raise ReleaseError("Official SDK license bytes differ from the verified official-download identity.")
    assert_file_record(app / SDK_LICENSE, sdk_record)
    provenance = load_json(app / "LICENSES/microsoft-windows-sdk/SOURCES.json")["licenseFile"]
    if (provenance["sha256"], provenance["bytes"]) != (sdk_record["sha256"], sdk_record["bytes"]):
        raise ReleaseError("Official SDK license differs from its source provenance.")
    report = load_json(app / "LICENSES/native-runtime/collection-report.json")
    inputs = info["resolvedNativeInputs"]
    if report["assetsSha256"] != inputs["projectAssets"]["sha256"] or report["depsSha256"] != inputs["publishedDeps"]["sha256"]:
        raise ReleaseError("License collection is not bound to this restore/published deps graph.")
    packages = [entry for entry in report["packages"] if entry["package"] == APP_SDK_PACKAGE]
    if len(packages) != 1 or not packages[0]["published"]:
        raise ReleaseError("Windows App SDK license package/version is absent from published-deps evidence.")
    licenses = [entry for entry in packages[0]["files"] if entry["file"].casefold() == "license.txt"]
    if len(licenses) != 1:
        raise ReleaseError("Windows App SDK verbatim license record is missing.")
    assert_file_record(app / APP_SDK_LICENSE, {**licenses[0], "path": APP_SDK_LICENSE})


def validate_app(app, version, *, allow_dirty=False):
    app = Path(app).resolve()
    # These checks intentionally precede any file enumeration/hashing of input.
    for name in (BUILD_INFO, SOURCE_MANIFEST):
        if not (app / name).is_file():
            raise ReleaseError(f"Accepted app input requires {name}; old/synthetic outputs cannot be packaged.")
    info = load_json(regular_file(app / BUILD_INFO))
    if (info.get("schemaVersion") != SCHEMA or info.get("application") != APP_NAME
            or info.get("version") != version or info.get("fileVersion") != version + ".0"):
        raise ReleaseError("BUILD-INFO application/version/schema mismatch.")
    identity = info.get("source", {})
    if (type(identity.get("dirty")) is not bool or identity.get("snapshotCommitted") is not (not identity.get("dirty"))
            or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", str(identity.get("headCommit", "")))
            or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", str(identity.get("headTree", "")))):
        raise ReleaseError("Invalid/contradictory source identity; a dirty snapshot must never claim to be committed.")
    if identity["dirty"] and not allow_dirty:
        raise ReleaseError("Dirty build is candidate-only; explicitly allow a dirty candidate, or rebuild from clean committed source.")
    assert_file_record(app / SOURCE_MANIFEST, info["sourceManifest"])
    source = load_json(app / SOURCE_MANIFEST)
    if digest(source) != info["sourceSnapshotSha256"] or any(source.get(key) != value for key, value in identity.items()):
        raise ReleaseError("Source identity/manifest mismatch.")
    required_layout(app)
    records = indexed_records(info.get("payloadManifest"))
    if BUILD_INFO in records or digest(info["payloadManifest"]) != info.get("payloadManifestSha256"):
        raise ReleaseError("Invalid payload manifest digest/self-reference.")
    actual = inventory(app, exclude=(BUILD_INFO,))
    if actual != info["payloadManifest"]:
        raise ReleaseError("Accepted app contents changed since BUILD-INFO (added, removed or modified files).")
    for key, name in (("native", NATIVE_EXE), ("worker", WORKER_EXE)):
        if any(info[key].get(field) != records[name].get(field) for field in ("path", "bytes", "sha256")):
            raise ReleaseError(f"BUILD-INFO {key} hash does not match payload manifest.")
    assert_binary_version(app / NATIVE_EXE, version)
    assert_binary_version(app / "WeChat-History.dll", version)
    check_pe(app / WORKER_EXE, machine=0x8664)
    ffmpeg = validate_worker_ffmpeg(app)
    if any(info.get("externalInputs", {}).get("ffmpeg", {}).get(key) != ffmpeg[key] for key in ("path", "bytes", "sha256")):
        raise ReleaseError("FFmpeg external-input identity does not match this payload.")
    if records["WeChat-History.deps.json"]["sha256"] != info["resolvedNativeInputs"]["publishedDeps"]["sha256"]:
        raise ReleaseError("Published dependency hash mismatch.")
    verify_license_integrity(app, source, info)
    return info, source


def assert_disjoint_output(app, output):
    app, output = Path(app).resolve(), Path(output).resolve()
    if app == output or app in output.parents or output in app.parents:
        raise ReleaseError("OutputRoot and accepted app directory must be disjoint.")
    if output.exists() or output.is_symlink():
        raise ReleaseError("OutputRoot already exists; never overwrite or reuse release output.")
    if not output.parent.is_dir() or is_reparse(output.parent):
        raise ReleaseError("OutputRoot requires an existing non-reparse parent directory.")


def check_packaging_sources(root, source, version):
    records = {record["path"]: record for record in source["files"] if not record.get("deleted")}
    paths = {"launcher": f"scripts/Start-Portable-v{version}.cmd", "nsis": f"scripts/wechat-memory-setup-v{version}.nsi",
             "packager": "scripts/Package-Release.ps1", "releaseTooling": "scripts/release_tooling.py"}
    for name in paths.values():
        if name not in records:
            raise ReleaseError(f"Packaging input was not captured with this build: {name}")
        assert_file_record(Path(root) / name, records[name])
    text = (Path(root) / paths["nsis"]).read_text(encoding="utf-8-sig")
    if (not re.search(r'^!define APP_VERSION "' + re.escape(version) + r'"\s*$', text, re.M)
            or not re.search(r'^VIProductVersion "' + re.escape(version + ".0") + r'"\s*$', text, re.M)):
        raise ReleaseError("NSIS template version mismatch.")
    return paths


def nsis_relative(value):
    """Single literal Windows-relative path, never NSIS code or a wildcard."""
    path = safe_relative(value)
    for part in path.parts:
        if (part[-1:] in {".", " "} or any(ord(char) < 32 or char in '<>:"\\|?*$!' for char in part)
                or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)):
            raise ReleaseError(f"Unsafe NSIS payload path: {value!r}")
    if value.casefold() == "uninstall.exe":
        raise ReleaseError("Payload must not overwrite the installer's own Uninstall.exe.")
    return "\\".join(path.parts)


def write_uninstall_include(app, destination):
    """Delete only the validated shipped files; every RMDir is nonrecursive."""
    names = all_files(app, payload=True)
    if not names:
        raise ReleaseError("Cannot generate an uninstaller for an empty payload.")
    files = [nsis_relative(name) for name in names]
    directories = set()
    for name in names:
        for parent in PurePosixPath(name).parents:
            if str(parent) != ".":
                directories.add(parent.as_posix())
    # Validate directory literals too, even though they derive from file names.
    directories = [nsis_relative(name) for name in sorted(directories, key=lambda x: (-len(PurePosixPath(x).parts), x))]
    lines = ["; Generated exact-payload uninstall list. Never use Delete wildcards or RMDir /r."]
    lines.extend(f'Delete "$INSTDIR\\{name}"' for name in files)
    lines.append('Delete "$INSTDIR\\Uninstall.exe"')
    lines.extend(f'RMDir "$INSTDIR\\{name}"' for name in directories)
    lines.append('RMDir "$INSTDIR"')
    with Path(destination).open("x", encoding="utf-8-sig", newline="\n") as stream:
        stream.write("\n".join(lines) + "\n")
    return {"shippedFileCount": len(files), "emptyOnlyDirectoryCount": len(directories) + 1,
            "policy": "Delete exact shipped relative paths plus own uninstaller; RMDir empty directories only; no wildcards/recursion."}


def nsis_compiler_identity(path):
    """Identify only the approved resource-less NSIS compiler, not product PEs."""
    path = Path(path)
    structure = check_pe(path)
    before = file_record(path)
    if before["bytes"] != NSIS_COMPILER_BYTES or before["sha256"] != NSIS_COMPILER_SHA256:
        raise ReleaseError("NSIS compiler size/SHA256 does not match the approved NSIS 3.10 binary.")
    # The exact approved bytes have no VERSIONINFO. Never borrow a sibling's
    # resources or relax windows_file_version/assert_binary_version for payloads.
    response = subprocess.run([str(path), "/VERSION"], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, check=False)
    if response.returncode != 0 or response.stdout != NSIS_COMPILER_VERSION or response.stderr != b"":
        raise ReleaseError("Pinned NSIS compiler /VERSION must exit 0 with exactly v3.10 and no stderr.")
    if file_record(path) != before:
        raise ReleaseError("NSIS compiler changed during identity validation.")
    return {**before, **structure, "identityKind": "pinned-sha256-and-cli-version",
            "versionResponse": NSIS_COMPILER_VERSION.decode("ascii"),
            "windowsVersionInfo": {"status": "absent", "basis": "approved-exact-binary"}}


def signing_states(paths):
    """Get Authenticode state without running any payload. A status is not trust approval."""
    if os.name != "nt":
        raise ReleaseError("Authenticode inspection requires Windows PowerShell.")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = r"""$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false);
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false);
$paths = @(([Console]::In.ReadToEnd() | ConvertFrom-Json));
$results = @(); foreach ($path in $paths) {
  $s = Get-AuthenticodeSignature -LiteralPath $path;
  $signer = $null; $timestamp = $null;
  if ($null -ne $s.SignerCertificate) { $signer = $s.SignerCertificate.Thumbprint };
  if ($null -ne $s.TimeStamperCertificate) { $timestamp = $s.TimeStamperCertificate.Thumbprint };
  $results += @{path=$path; status=$s.Status.ToString(); signerThumbprint=$signer; timestampThumbprint=$timestamp};
}; ConvertTo-Json -InputObject $results -Depth 4 -Compress"""
    result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                            input=json.dumps([str(Path(path).resolve()) for path in paths]).encode("utf-8"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ReleaseError("Authenticode inspection failed; refusing to invent signing state. " + result.stderr.decode("utf-8", errors="replace")[:2000])
    states = json.loads(result.stdout.decode("utf-8-sig"))
    if not isinstance(states, list) or len(states) != len(paths):
        raise ReleaseError("Incomplete Authenticode inspection.")
    return {str(Path(item.pop("path")).resolve()): item for item in states}


def zip_tree(staging, destination):
    names = all_files(staging, payload=True)
    with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for name in names:
            archive.write(Path(staging) / name, name)
    # Read every compressed member back, not just a CRC or an entry count.
    with zipfile.ZipFile(destination, "r") as archive:
        if sorted(archive.namelist()) != names or len(set(archive.namelist())) != len(names):
            raise ReleaseError("ZIP member layout mismatch.")
        for name in names:
            with archive.open(name) as stream:
                hasher = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
            if hasher.hexdigest() != file_record(Path(staging) / name)["sha256"]:
                raise ReleaseError(f"ZIP round-trip content mismatch: {name}")


def package(args):
    app, output, root = Path(args.accepted_app_directory).resolve(), Path(args.output_root).resolve(), Path(args.project_root).resolve()
    if (app / "TINYASR-EVALUATION.json").exists() or (app / "worker/tinyasr").exists():
        raise ReleaseError("TinyASR builds are local evaluation only; combined GPL distribution has not been approved by this release workflow.")
    if args.version not in ("0.4.0", "0.4.1"):
        raise ReleaseError("This release wrapper is scoped to v0.4.x with matching release templates; supply the templates for a later version.")
    assert_disjoint_output(app, output)
    # Input provenance/PE checks run BEFORE a compiler is invoked or output exists.
    info, source = validate_app(app, args.version, allow_dirty=args.allow_dirty_candidate)
    if source_snapshot(root) != source:
        raise ReleaseError("Current source tree no longer matches the build's complete provenance manifest.")
    paths = check_packaging_sources(root, source, args.version)
    ffmpeg_source_archive = Path(args.ffmpeg_source_archive_path).resolve()
    source_archive_record = validate_ffmpeg_source(ffmpeg_source_archive)
    compiler = Path(args.makensis_path)
    if not compiler.is_absolute() or compiler.name.casefold() != "makensis.exe":
        raise ReleaseError("An explicit absolute makensis.exe path is required; PATH discovery is not used.")
    compiler = compiler.resolve()
    for path in (app, output, compiler, root):
        if any(character in str(path) for character in ('$', '"', '\r', '\n')):
            raise ReleaseError("NSIS paths cannot contain dollar signs, quotes or newlines.")
    compiler_identity = nsis_compiler_identity(compiler)
    compiler_before = {key: compiler_identity[key] for key in ("path", "bytes", "sha256")}
    output.mkdir()  # Atomic refusal if another invocation claimed this name.
    started = utc_now()
    try:
        evidence = output / "packaging-evidence"
        evidence.mkdir()
        staging = evidence / "portable"
        staging.mkdir()
        staged_app = staging / APP_DIR_NAME
        shutil.copytree(app, staged_app, symlinks=False)
        # Full byte manifest, including every license, must survive staging.
        if inventory(app) != inventory(staged_app):
            raise ReleaseError("Input changed during staging, or staging did not preserve exact bytes.")
        validate_app(staged_app, args.version, allow_dirty=args.allow_dirty_candidate)
        source_records = {record["path"]: record for record in source["files"] if not record.get("deleted")}
        launcher = staging / Path(paths["launcher"]).name
        shutil.copyfile(root / paths["launcher"], launcher)
        assert_file_record(launcher, source_records[paths["launcher"]])
        with (staging / "README-PORTABLE.txt").open("x", encoding="utf-8-sig", newline="\r\n") as stream:
            stream.write(f"WeChat-History {args.version} · 便携版 / Portable\n\n"
                         f"完整解压后运行 {launcher.name}，先阅读并明确接受两份 Microsoft 许可条款。\n"
                         "请保留整个应用目录，不要仅复制 EXE。No administrator rights are required.\n"
                         f"产品说明：{APP_DIR_NAME}/README.md\n"
                         f"Windows SDK terms: {APP_DIR_NAME}/{SDK_LICENSE}\n"
                         f"Windows App SDK terms: {APP_DIR_NAME}/{APP_SDK_LICENSE}\n"
                         f"Build provenance: {APP_DIR_NAME}/{BUILD_INFO}\n"
                         f"Source commit: {info['source']['headCommit']}\n"
                         f"Source tree: {info['source']['headTree']}\n"
                         f"Dirty candidate: {str(info['source']['dirty']).lower()}\n\n"
                         "Packaging verifies integrity only; it does not assert product acceptance, signing or legal approval.\n")
        # Exactly one immediate-child app directory; no compiler/work/smoke data.
        children = sorted(path.name for path in staging.iterdir() if path.is_dir())
        if children != [APP_DIR_NAME]:
            raise ReleaseError("Portable root must contain exactly one immediate-child app directory.")
        suffix = "-candidate" if info["source"]["dirty"] else ""
        stem = f"WeChat-History-v{args.version}-win-x64{suffix}"
        archive = output / (stem + "-portable.zip")
        installer = output / (stem + "-setup.exe")
        source_archive = output / source_archive_record["path"]
        shutil.copyfile(ffmpeg_source_archive, source_archive)
        assert_file_record(source_archive, source_archive_record)
        zip_tree(staging, archive)
        template = evidence / Path(paths["nsis"]).name
        shutil.copyfile(root / paths["nsis"], template)
        assert_file_record(template, source_records[paths["nsis"]])
        uninstall_include = evidence / "UNINSTALL-PAYLOAD.nsh"
        uninstall_policy = write_uninstall_include(staged_app, uninstall_include)
        if file_record(compiler) != compiler_before:
            raise ReleaseError("NSIS compiler changed before compilation.")
        if installer.exists():
            raise ReleaseError("Installer output unexpectedly exists; refusing to overwrite.")
        process = subprocess.run([str(compiler), "/V3", "/INPUTCHARSET", "UTF8",
                                  f"/DSOURCE_DIR={staged_app}", f"/DOUTPUT_FILE={installer}",
                                  f"/DUNINSTALL_INCLUDE={uninstall_include}", str(template)],
                                 cwd=evidence, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        (evidence / "makensis-stdout.txt").write_bytes(process.stdout)
        (evidence / "makensis-stderr.txt").write_bytes(process.stderr)
        if process.returncode:
            raise ReleaseError(f"NSIS compilation failed ({process.returncode}); evidence and partial outputs retained.")
        installer_identity = assert_binary_version(installer, args.version, machine=None)
        if file_record(compiler) != compiler_before:
            raise ReleaseError("NSIS compiler changed during packaging.")
        if inventory(staged_app) != inventory(app):
            raise ReleaseError("Accepted app or staging changed during installer compilation.")
        # Bind the final app to the originally validated marker, not a changed pair
        # of equally mutated input/staging trees.
        validate_app(staged_app, args.version, allow_dirty=args.allow_dirty_candidate)
        if load_json(staged_app / BUILD_INFO) != info:
            raise ReleaseError("Build identity changed during packaging.")
        binaries = [staged_app / entry["path"] for entry in info["payloadManifest"]
                    if Path(entry["path"]).suffix.casefold() in {".exe", ".dll"}]
        signatures = signing_states(binaries + [installer, compiler])
        signed_payload = [{"path": path.relative_to(staged_app).as_posix(),
                           "codeSigning": signatures[str(path.resolve())]} for path in binaries]
        deliverables = [{**file_record(archive), "codeSigning": {"status": "NotApplicable", "reason": "ZIP is not an Authenticode PE artifact."}},
                        {**file_record(installer), "codeSigning": signatures[str(installer.resolve())], "peIdentity": installer_identity},
                        {**file_record(source_archive), "codeSigning": {"status": "NotApplicable", "reason": "Unmodified FFmpeg source ZIP, separate release asset; not an Authenticode PE artifact."}}]
        report = {"schemaVersion": SCHEMA, "version": args.version, "startedAtUtc": started, "completedAtUtc": utc_now(),
                  "source": info["source"], "sourceManifest": info["sourceManifest"],
                  "buildInfo": file_record(staged_app / BUILD_INFO),
                  "inputSelection": "Explicit caller-selected app directory; acceptance is NOT inferred or asserted.",
                  "productAcceptance": "not-assessed", "scope": "Packaging integrity only; unsigned metadata, not a trust/legal/reproducibility attestation.",
                  "artifacts": deliverables, "applicationCodeSigning": signed_payload,
                  "portableFiles": inventory(staging),
                  "packagingTools": {"makensis": {**compiler_identity,
                                                  "codeSigning": signatures[str(compiler.resolve())]},
                                     "nsisTemplate": file_record(template), "launcher": file_record(launcher),
                                     "uninstallInclude": {**file_record(uninstall_include), **uninstall_policy},
                                     "releaseTooling": file_record(__file__)},
                  "distributionFiles": [archive.name, installer.name, source_archive.name, "RELEASE-MANIFEST.json", "SHA256SUMS.txt"],
                  "evidenceDirectoryIsNotADistributionArtifact": "packaging-evidence"}
        write_new_json(output / "RELEASE-MANIFEST.json", report)
        checksummed = [archive, installer, source_archive, output / "RELEASE-MANIFEST.json"]
        with (output / "SHA256SUMS.txt").open("x", encoding="ascii", newline="\n") as stream:
            for path in checksummed:
                stream.write(f"{file_record(path)['sha256']}  {path.name}\n")
        print(json.dumps({"outputRoot": str(output), "artifacts": report["distributionFiles"], "productAcceptance": "not-assessed"}, ensure_ascii=False))
    except Exception as error:
        # Never clean failed evidence or make incomplete outputs look successful.
        write_new_json(output / "PACKAGING-FAILURE.json", {"schemaVersion": SCHEMA, "failedAtUtc": utc_now(),
                       "error": str(error), "productAcceptance": "not-assessed", "outputsComplete": False})
        raise


def verify_nuget_license_provenance(project_root):
    """Fail-closed verification that every LICENSES/nuget supplemental file still
    matches its SOURCES.json provenance record byte-for-byte. Returns a report;
    raises ReleaseError on any mismatch, missing file or malformed record.
    Line-ending conversion of these legal texts is a provenance-corrupting input
    error, never a tolerable difference."""
    root = Path(project_root)
    nuget_root = root / "LICENSES" / "nuget"
    report = {"schemaVersion": 1, "packages": 0, "files": 0, "verified": [], "problems": []}
    if not nuget_root.is_dir():
        return report
    for index in sorted(nuget_root.rglob("SOURCES.json")):
        provenance = load_json(index)
        package = provenance.get("package")
        if not isinstance(package, str) or not package:
            raise ReleaseError(f"Supplemental license record lacks a package identity: {index}")
        report["packages"] += 1
        files = provenance.get("files")
        if not isinstance(files, list) or not files:
            raise ReleaseError(f"Supplemental license record has no files: {index}")
        for material in files:
            for key in ("file", "bytes", "sha256", "source"):
                if key not in material:
                    raise ReleaseError(f"Supplemental license record misses {key}: {index}")
            relative = material["file"]
            if not relative.startswith("LICENSES/nuget/"):
                raise ReleaseError(f"License provenance path escapes the supplemental tree: {relative}")
            target = root / relative
            if not target.exists():
                report["problems"].append(relative)
                raise ReleaseError(f"Supplemental license file is missing: {relative}")
            target = regular_file(target)
            record = file_record(target)
            report["files"] += 1
            if record["sha256"] != material["sha256"] or record["bytes"] != material["bytes"]:
                report["problems"].append(relative)
                raise ReleaseError(f"Supplemental license bytes changed (possible line-ending conversion): {relative}")
            report["verified"].append(relative)
    return report


def check_nuget_licenses(args):
    report = verify_nuget_license_provenance(args.project_root)
    print(json.dumps(report, ensure_ascii=False))


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    ffmpeg = commands.add_parser("check-ffmpeg", help="Read-only exact external FFmpeg PE/size/SHA256 guard.")
    ffmpeg.add_argument("--ffmpeg-path", required=True, type=Path)
    ffmpeg.set_defaults(handler=check_ffmpeg)
    worker_ffmpeg = commands.add_parser("check-worker-ffmpeg", help="Reject ambient/duplicate FFmpeg packaging before smoke tests.")
    worker_ffmpeg.add_argument("--app-directory", required=True, type=Path)
    worker_ffmpeg.set_defaults(handler=check_worker_ffmpeg)
    licenses = commands.add_parser("check-nuget-licenses", help="Fail-closed byte-exact verification of LICENSES/nuget provenance records.")
    licenses.add_argument("--project-root", required=True, type=Path)
    licenses.set_defaults(handler=check_nuget_licenses)
    for command, handler in (("begin", begin), ("environment", environment), ("finalize", finalize), ("package", package)):
        item = commands.add_parser(command)
        item.add_argument("--project-root", required=True, type=Path)
        item.set_defaults(handler=handler)
        if command != "package":
            item.add_argument("--state-file", required=True, type=Path)
        if command in {"environment", "finalize"}:
            item.add_argument("--environment-file", required=True, type=Path)
            item.add_argument("--dotnet", required=True, type=Path)
        if command == "begin":
            item.add_argument("--allow-dirty-source", action="store_true")
            item.add_argument("--check-only", action="store_true", help="Read-only guard before legacy default-output cleanup.")
        if command == "finalize":
            item.add_argument("--app-directory", required=True, type=Path)
            item.add_argument("--assets", required=True, type=Path)
            item.add_argument("--ffmpeg-input", required=True, type=Path)
            item.add_argument("--smoke-test", choices=("skipped", "completed"), required=True)
        if command == "package":
            item.add_argument("--accepted-app-directory", required=True, type=Path)
            item.add_argument("--output-root", required=True, type=Path)
            item.add_argument("--makensis-path", required=True, type=Path)
            item.add_argument("--ffmpeg-source-archive-path", required=True, type=Path)
            item.add_argument("--version", required=True)
            item.add_argument("--allow-dirty-candidate", action="store_true")
    return result


def main():
    args = parser().parse_args()
    try:
        args.handler(args)
    except (ReleaseError, OSError, ValueError, KeyError) as error:
        print(f"Release tooling refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
