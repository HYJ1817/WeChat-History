"""Build a public-safe copy of the accepted FFmpeg source asset.

Only the two GnuPG version transcripts are content-sanitized. The original
source-asset-final directory and ZIP remain untouched as internal evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "artifacts" / "ffmpeg-minimal-build-20261130-01"
SOURCE = BUILD / "source-asset-final"
SOURCE_ZIP = BUILD / "ffmpeg-9.0.3-zlib-1.4-minimal-sources-20261130.zip"
OUTPUT_ROOT = ROOT / "artifacts" / "ffmpeg-product-integration-20261130-01"
PUBLIC_ASSET = OUTPUT_ROOT / "source-asset-public-sanitized"
PUBLIC_ZIP = OUTPUT_ROOT / "ffmpeg-9.0.3-zlib-1.4-minimal-sources-20261130-public-sanitized.zip"
REDACTION = "<REDACTED-LOCAL-GNUPG-HOME>"
EXPECTED_ORIGINAL_ZIP_SHA256 = "e8cdccd84b825e776c966d2035c90f19defe46cb269400fd5ff06f7a9c3ae658"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    if sha256(SOURCE_ZIP) != EXPECTED_ORIGINAL_ZIP_SHA256:
        raise RuntimeError("The accepted internal source ZIP hash does not match.")
    if OUTPUT_ROOT.exists() or PUBLIC_ASSET.exists() or PUBLIC_ZIP.exists():
        raise FileExistsError("Refusing to overwrite existing public source-asset evidence.")

    OUTPUT_ROOT.mkdir(parents=True)
    shutil.copytree(SOURCE, PUBLIC_ASSET)

    transcript_paths = (
        Path("verification/provenance/gpg-version.txt"),
        Path("verification/provenance/gpg-version.json"),
    )
    sanitized: dict[str, dict[str, object]] = {}
    for relative in transcript_paths:
        path = PUBLIC_ASSET / relative
        original = path.read_text(encoding="utf-8")
        if relative.suffix == ".txt":
            updated, count = re.subn(r"(?m)^(Home: ).*$", rf"\g<1>{REDACTION}", original)
        else:
            payload = json.loads(original)
            stdout, count = re.subn(r"(?m)^(Home: ).*$", rf"\g<1>{REDACTION}", payload["stdout"])
            payload["stdout"] = stdout
            updated = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        if count != 1:
            raise RuntimeError(f"Expected one GnuPG home-path field in {relative}.")
        path.write_text(updated, encoding="utf-8", newline="\n")
        sanitized[relative.as_posix()] = {
            "sha256": sha256(path),
            "bytes": path.stat().st_size,
            "redacted_field_count": count,
        }

    # The FFmpeg configure transcript also captured a local user PATH entry.
    # Preserve the rest of the generated transcript without publishing that path.
    config_relative = Path("verification/provenance/ffmpeg-config.log")
    config_path = PUBLIC_ASSET / config_relative
    config_lines = config_path.read_bytes().splitlines(keepends=True)
    path_lines = [index for index, line in enumerate(config_lines) if line.startswith(b"PATH=") and b"/c/users/" in line.lower()]
    if not path_lines:
        raise RuntimeError("Expected the local user PATH entry in the FFmpeg configuration transcript.")
    for index in path_lines:
        newline = b"\n" if config_lines[index].endswith(b"\n") else b""
        config_lines[index] = b"PATH=<REDACTED-LOCAL-PATH-ENVIRONMENT>" + newline
    config_path.write_bytes(b"".join(config_lines))
    sanitized[config_relative.as_posix()] = {
        "sha256": sha256(config_path),
        "bytes": config_path.stat().st_size,
        "redacted_field_count": len(path_lines),
    }

    readme = PUBLIC_ASSET / "README.md"
    text = readme.read_text(encoding="utf-8")
    note = (
        "\n## Public asset sanitation\n\n"
        "This public copy replaces the local GnuPG home-path field in "
        "`verification/provenance/gpg-version.txt` and `gpg-version.json`, and "
        "redacts the local user PATH value from `verification/provenance/ffmpeg-config.log`. "
        "The original internal source directory and ZIP are retained unchanged. "
        "No source archive, license/notice, build recipe, or FFmpeg configuration "
        "settings were modified. The sanitized provenance files and this metadata "
        "are covered by the regenerated `SHA256SUMS` and source manifest.\n"
    )
    readme.write_text(text.rstrip() + "\n" + note, encoding="utf-8", newline="\n")

    manifest_path = PUBLIC_ASSET / "source-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["public_asset_sanitization"] = {
        "scope": "local home and PATH values in provenance transcripts only",
        "files": sanitized,
        "source_archives_licenses_notices_build_recipes_and_configuration_settings_modified": False,
        "original_internal_asset": "artifacts/ffmpeg-minimal-build-20261130-01/source-asset-final",
        "original_internal_zip_sha256": EXPECTED_ORIGINAL_ZIP_SHA256,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    files = sorted(path for path in PUBLIC_ASSET.rglob("*") if path.is_file() and path.name != "SHA256SUMS")
    sums_text = "".join(f"{sha256(path)}  {path.relative_to(PUBLIC_ASSET).as_posix()}\n" for path in files)
    (PUBLIC_ASSET / "SHA256SUMS").write_text(sums_text, encoding="utf-8", newline="\n")

    with zipfile.ZipFile(PUBLIC_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(PUBLIC_ASSET.rglob("*")):
            if path.is_file():
                info = zipfile.ZipInfo(
                    "ffmpeg-minimal-source/" + path.relative_to(PUBLIC_ASSET).as_posix(),
                    date_time=(2026, 11, 30, 0, 0, 0),
                )
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())

    private_home_markers = (
        b"c:" + bytes([92]) + b"users" + bytes([92]),
        b"c:/users/",
        b"/c/users/",
    )
    secret_pattern = re.compile(
        rb"(?i)(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|-----BEGIN (?:RSA |OPENSSH )?PRIVATE KEY-----)"
    )
    with zipfile.ZipFile(PUBLIC_ZIP) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("The public source ZIP failed its CRC test.")
        if any(name.lower().endswith("ffmpeg.exe") or "gyan" in name.lower() for name in archive.namelist()):
            raise RuntimeError("The public source ZIP unexpectedly contains a decoder binary or old candidate.")
        for line in sums_text.splitlines():
            expected_hash, relative = line.split("  ", 1)
            content = archive.read("ffmpeg-minimal-source/" + relative)
            if hashlib.sha256(content).hexdigest() != expected_hash:
                raise RuntimeError(f"Source member hash mismatch: {relative}")
        remaining_home_paths: list[str] = []
        secret_shaped_matches: list[str] = []
        for name in archive.namelist():
            if name.endswith("/"):
                continue
            content = archive.read(name)
            folded_content = content.lower()
            if any(marker in folded_content for marker in private_home_markers):
                remaining_home_paths.append(name)
            if secret_pattern.search(content):
                secret_shaped_matches.append(name)
        if remaining_home_paths or secret_shaped_matches:
            raise RuntimeError({"home_path_matches": remaining_home_paths, "secret_shaped_matches": secret_shaped_matches})

        with tempfile.TemporaryDirectory(
            prefix=f"ffmpeg-public-source-{uuid.uuid4()}-", dir=tempfile.gettempdir()
        ) as extraction_root:
            for member in archive.infolist():
                member_path = PurePosixPath(member.filename)
                if member_path.is_absolute() or ".." in member_path.parts or not member_path.parts or member_path.parts[0] != "ffmpeg-minimal-source":
                    raise RuntimeError(f"Unsafe public source ZIP member path: {member.filename!r}")
            archive.extractall(extraction_root)
            extracted_root = Path(extraction_root) / "ffmpeg-minimal-source"
            for line in sums_text.splitlines():
                expected_hash, relative = line.split("  ", 1)
                extracted_file = extracted_root.joinpath(*PurePosixPath(relative).parts)
                if sha256(extracted_file) != expected_hash:
                    raise RuntimeError(f"Extracted source member hash mismatch: {relative}")

    evidence = {
        "status": "PASS",
        "original_internal_zip": {
            "filename": SOURCE_ZIP.name,
            "bytes": SOURCE_ZIP.stat().st_size,
            "sha256": sha256(SOURCE_ZIP),
            "unchanged_sha256_matches_acceptance": True,
        },
        "public_source_zip": {
            "filename": PUBLIC_ZIP.name,
            "bytes": PUBLIC_ZIP.stat().st_size,
            "sha256": sha256(PUBLIC_ZIP),
            "files": len(files) + 1,
        },
        "sanitized_provenance_files": sanitized,
        "zip_crc_and_manifest_hashes": "PASS",
        "fresh_directory_extraction_hash_check": "PASS",
        "public_home_path_scan": "PASS",
        "secret_shaped_scan": "PASS",
        "source_archives_licenses_notices_recipes_and_configuration_settings_changed": False,
    }
    (OUTPUT_ROOT / "public-source-asset-evidence.json").write_text(
        json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(evidence, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
