"""Install verified FFmpeg license/provenance records without shipping binaries."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

HISTORICAL_HASHES = {
    "BINARY-LICENSE.txt": "fa6404b0ec69a95bdd56a10b58a987b89d6e58cf50376f9b38e7f2e8ea58d850",
    "COPYING.GPLv3.txt": "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
    "SOURCE.txt": "dcb4acf626b61d81d83a857deaf74e5c3958540b537d5f22de75c09187ec1657",
    "SOURCES.json": "f9bfc3f759f55fc4871e6439ccc1a3d89637f67a90523d5ee972f382d89b5394",
}

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "artifacts" / "ffmpeg-minimal-build-20261130-01"
PUBLIC_ROOT = ROOT / "artifacts" / "ffmpeg-product-integration-20261130-01"
PUBLIC_ASSET = PUBLIC_ROOT / "source-asset-public-sanitized"
PUBLIC_ZIP = PUBLIC_ROOT / "ffmpeg-9.0.3-zlib-1.4-minimal-sources-20261130-public-sanitized.zip"
ACCEPTED_BINARY = BUILD / "build-output" / "ffmpeg-install" / "bin" / "ffmpeg.exe"
LICENSE_DIR = ROOT / "LICENSES" / "ffmpeg"
HISTORICAL_DIR = LICENSE_DIR / "historical-gyan-9.0.2"
RECIPE_DESTINATION = ROOT / "scripts" / "ffmpeg" / "configure-ffmpeg.sh"

EXPECTED_BINARY_SIZE = 2_855_936
EXPECTED_BINARY_SHA256 = "bebffbc9d60f02bc6c71dadf3e34edd13f1e802e23a0d7839c3f282599664f2d"
EXPECTED_SOURCE_ZIP_SIZE = 17_481_689
EXPECTED_SOURCE_ZIP_SHA256 = "6a6f96238d207ef60c7a8a09e818c35ed0ef3b3fb21a8e414b7c7f18a955de43"


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def preserve_historical_records() -> dict[str, str]:
    """Resume after an interrupted integration without replacing old evidence."""
    if HISTORICAL_DIR.exists():
        if HISTORICAL_DIR.is_symlink() or not HISTORICAL_DIR.is_dir():
            raise RuntimeError("Historical FFmpeg evidence is not an ordinary directory.")
        if {path.name for path in HISTORICAL_DIR.iterdir()} != set(HISTORICAL_HASHES):
            raise RuntimeError("Historical FFmpeg evidence has an unexpected member set.")
        for name, expected in HISTORICAL_HASHES.items():
            preserved = HISTORICAL_DIR / name
            if preserved.is_symlink() or not preserved.is_file() or digest_file(preserved) != expected:
                raise RuntimeError(f"Historical FFmpeg evidence differs from its pinned bytes: {name}")
    else:
        for name, expected in HISTORICAL_HASHES.items():
            original = LICENSE_DIR / name
            if original.is_symlink() or not original.is_file() or digest_file(original) != expected:
                raise RuntimeError(f"Prior FFmpeg candidate record differs from its pinned bytes: {name}")
        HISTORICAL_DIR.mkdir()
        for name, expected in HISTORICAL_HASHES.items():
            preserved = HISTORICAL_DIR / name
            with preserved.open("xb") as stream:
                stream.write((LICENSE_DIR / name).read_bytes())
            if digest_file(preserved) != expected:
                raise RuntimeError(f"Historical FFmpeg evidence did not preserve byte identity: {name}")

    # Remove only the obsolete GPL notice, before writing current records. The
    # other old names are intentionally reused by the new LGPL manifest/notices.
    obsolete = LICENSE_DIR / "COPYING.GPLv3.txt"
    if obsolete.exists():
        if obsolete.is_symlink() or digest_file(obsolete) != HISTORICAL_HASHES[obsolete.name]:
            raise RuntimeError("Refusing to remove an unrecognized root GPL notice.")
        obsolete.unlink()
    return dict(HISTORICAL_HASHES)


def main() -> None:
    if ACCEPTED_BINARY.stat().st_size != EXPECTED_BINARY_SIZE or digest_file(ACCEPTED_BINARY) != EXPECTED_BINARY_SHA256:
        raise RuntimeError("The accepted FFmpeg binary does not match its recorded size/hash.")
    if PUBLIC_ZIP.stat().st_size != EXPECTED_SOURCE_ZIP_SIZE or digest_file(PUBLIC_ZIP) != EXPECTED_SOURCE_ZIP_SHA256:
        raise RuntimeError("The sanitized public source ZIP does not match its recorded size/hash.")
    source_sums = (PUBLIC_ASSET / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    for line in source_sums:
        expected_hash, relative = line.split("  ", 1)
        source_file = PUBLIC_ASSET.joinpath(*Path(relative).parts)
        if digest_file(source_file) != expected_hash:
            raise RuntimeError(f"Sanitized source-asset member hash mismatch: {relative}")

    # Validate a previous preserved copy on recovery; never overwrite it.
    old_hashes = preserve_historical_records()
    historical_names = tuple(old_hashes)

    copy_map = {
        "notices/FFmpeg-COPYING.LGPLv2.1": LICENSE_DIR / "COPYING.LGPLv2.1.txt",
        "notices/FFmpeg-LICENSE.md": LICENSE_DIR / "FFmpeg-LICENSE.md",
        "notices/zlib-LICENSE": LICENSE_DIR / "zlib-LICENSE.txt",
    }
    copied_hashes: dict[str, str] = {}
    for relative, destination in copy_map.items():
        source_file = PUBLIC_ASSET / relative
        data = source_file.read_bytes()
        destination.write_bytes(data)
        if destination.read_bytes() != data:
            raise RuntimeError(f"Copied notice/license differs from sanitized source asset: {relative}")
        copied_hashes[destination.name] = digest_bytes(data)

    # Keep the accepted executable's actual runtime -L text, without its local command path.
    license_transcript = (PUBLIC_ASSET / "verification" / "provenance" / "ffmpeg-license.txt").read_text(encoding="utf-8")
    if "EXIT: 0\n" not in license_transcript:
        raise RuntimeError("Accepted FFmpeg -L transcript did not exit successfully.")
    runtime_output = license_transcript.split("STDOUT:\n", 1)[1].split("\nSTDERR:\n", 1)[0]
    (LICENSE_DIR / "BINARY-LICENSE.txt").write_text(runtime_output, encoding="utf-8", newline="\n")

    build_config = {
        "component": "FFmpeg",
        "version": "9.0.3",
        "architecture": "x64",
        "toolchain": "MSVC 19.51.36260.0",
        "linkage": "static FFmpeg and zlib 1.4",
        "configureOptions": [
            "--toolchain=msvc",
            "--prefix=<build-output/ffmpeg-install>",
            "--disable-autodetect",
            "--disable-gpl",
            "--disable-nonfree",
            "--disable-version3",
            "--disable-libx264",
            "--disable-libx265",
            "--disable-everything",
            "--disable-network",
            "--disable-doc",
            "--disable-debug",
            "--disable-x86asm",
            "--disable-shared",
            "--enable-static",
            "--enable-ffmpeg",
            "--disable-ffplay",
            "--disable-ffprobe",
            "--enable-zlib",
            "--extra-cflags=-I<build-output/zlib-install/include>",
            "--extra-ldflags=-libpath:<build-output/zlib-install/lib>",
            "--enable-decoder=hevc",
            "--enable-parser=hevc",
            "--enable-demuxer=hevc",
            "--enable-encoder=png",
            "--enable-muxer=image2pipe",
            "--enable-protocol=pipe",
            "--enable-filter=scale",
            "--enable-swscale",
        ],
        "features": {
            "decoder": ["hevc"],
            "parser": ["hevc"],
            "demuxer": ["hevc"],
            "encoder": ["png"],
            "muxer": ["image2pipe"],
            "protocol": ["pipe"],
            "filter": ["scale"],
            "swscale": True,
            "zlib": "1.4, statically linked",
        },
        "runtimeLicenseOutput": "LICENSES/ffmpeg/BINARY-LICENSE.txt",
        "licenseReportedByAcceptedBinary": "LGPL-2.1-or-later",
        "notEnabled": ["GPL", "version3", "nonfree", "network", "x264", "x265", "ffplay", "ffprobe"],
        "notes": [
            "The scale filter is explicitly enabled; enabling swscale alone did not satisfy the WXGF YUV420P-to-PNG path.",
            "FFmpeg's automatically required base filters may also be present.",
            "The accepted output uses only the configured decoder/encoder path; the runtime -buildconf transcript is retained in the source asset.",
        ],
    }
    build_config_path = LICENSE_DIR / "BUILD-CONFIG.json"
    write_json(build_config_path, build_config)

    source_info = {
        "schemaVersion": 2,
        "component": "FFmpeg 9.0.3 minimal HEVC-to-PNG decoder with static zlib 1.4",
        "binary": {
            "file": "worker/ffmpeg/ffmpeg.exe",
            "bytes": EXPECTED_BINARY_SIZE,
            "sha256": EXPECTED_BINARY_SHA256,
            "version": "9.0.3",
            "architecture": "x64",
            "licenseReportedByBinary": "LGPL-2.1-or-later",
            "runtimeLicenseNotice": "BINARY-LICENSE.txt",
        },
        "sourceBundle": {
            "filename": PUBLIC_ZIP.name,
            "bytes": EXPECTED_SOURCE_ZIP_SIZE,
            "sha256": EXPECTED_SOURCE_ZIP_SHA256,
            "availability": "planned_not_published",
            "plannedReleaseUrl": None,
            "note": "The sanitized source bundle is not currently published; a release URL is not yet available.",
        },
        "upstreamInputs": [
            {
                "name": "FFmpeg 9.0.3 source tar.xz",
                "url": "https://ffmpeg.org/releases/ffmpeg-9.0.3.tar.xz",
                "sha256": "ca9648b3add91f598ae8fecdddc18d8e58adc210efff22fd14a3ed39664aa7da",
                "signatureUrl": "https://ffmpeg.org/releases/ffmpeg-9.0.3.tar.xz.asc",
                "signatureSha256": "f3bf04dd2abbc2c2ae6b679eac26164ed44e410da2c6406671003a1b41b19c33",
                "signatureVerification": "PASS",
            },
            {
                "name": "zlib 1.4 source tar.xz",
                "url": "https://zlib.net/fossils/zlib-1.4.tar.xz",
                "sha256": "4f11c512053d7bab8d9e9b89bde3575add3e4c50a383b42ef6cb837035fc5a7c",
                "signatureUrl": "https://zlib.net/fossils/zlib-1.4.tar.xz.asc",
                "signatureSha256": "d9e83b6fb915d0bbe81e6b54e3321367caa9df5f1d18e55fa1a0feeb9397ac59",
                "signatureVerification": "PASS; legacy DSA1024/SHA1 signature, disclosed in source asset",
            },
            {
                "name": "MSYS2 Make 4.4.1-3 binary build tool package (not linked)",
                "url": "https://mirror.msys2.org/msys/x86_64/make-4.4.1-3-x86_64.pkg.tar.zst",
                "sha256": "af0bdba17f06fe037f0194069adaa31a8fe45f1a11381501896aea1fae37bd5d",
                "signatureUrl": "https://mirror.msys2.org/msys/x86_64/make-4.4.1-3-x86_64.pkg.tar.zst.sig",
                "signatureSha256": "7f53c96aeb1a29d9917e2b00e9f709fbdc5b0458e6535e88b1fed69365191265",
                "signatureVerification": "PASS; standalone build tool only",
            },
            {
                "name": "MSYS2 Make 4.4.1-3 corresponding source package",
                "url": "https://mirror.msys2.org/msys/sources/make-4.4.1-3.src.tar.zst",
                "sha256": "b4ca441780273aba4ac44437ea1606dc058a6c0924e16296783c2b3107d32de1",
                "notes": "Source and packaging/patch material are included in the sanitized source bundle.",
            },
        ],
        "buildConfiguration": {
            "file": "BUILD-CONFIG.json",
            "sha256": digest_file(build_config_path),
            "recipeFile": "../../scripts/ffmpeg/configure-ffmpeg.sh",
            "recipeSha256": None,
        },
        "licensesAndNotices": {
            name: {"file": name, "sha256": digest_file(LICENSE_DIR / name), "bytes": (LICENSE_DIR / name).stat().st_size}
            for name in (
                "BINARY-LICENSE.txt",
                "COPYING.LGPLv2.1.txt",
                "FFmpeg-LICENSE.md",
                "zlib-LICENSE.txt",
                "BUILD-CONFIG.json",
            )
        },
        "historicalCandidates": {
            "oldGyanGplCandidateIsCurrentPayload": False,
            "evidenceDirectory": "historical-gyan-9.0.2/",
        },
        "acceptance": {
            "syntheticWXGFDecode": "PASS",
            "byteForByteReproducibility": "NOT_ESTABLISHED",
            "cleanBuildReusedZlib": True,
            "patentClearance": "NOT_ASSESSED",
            "formalLegalReview": "NOT_PERFORMED",
            "broadHEVCCorpus": "NOT_TESTED",
            "realWeChatOrProviderData": "NOT_TESTED",
        },
        "limitations": [
            "A fresh FFmpeg build differed from the first full build in 117,973 bytes; matching synthetic output does not prove byte reproducibility.",
            "The clean FFmpeg build reused the already-built zlib static library; this is not a full clean dependency/toolchain bootstrap.",
            "MSVC, Windows SDK, Git for Windows and other documented build prerequisites are external to the source bundle.",
            "This provenance record is not legal advice, patent clearance, or a release approval.",
        ],
    }

    (LICENSE_DIR / "SOURCE.txt").write_text(
        "FFmpeg 9.0.3 minimal decoder; accepted binary SHA-256: " + EXPECTED_BINARY_SHA256 + "\n"
        "License reported by the accepted executable's -L output: LGPL-2.1-or-later.\n"
        "Exact FFmpeg and zlib source archives, signatures, build recipe/configuration and notices are in the sanitized source bundle listed in SOURCES.json.\n"
        "The release source URL is planned but not yet published; no public release URL is currently available.\n"
        "Byte-for-byte reproducibility is not established; no patent clearance or formal legal review is asserted.\n",
        encoding="utf-8",
        newline="\n",
    )

    # Copy the exact accepted configure recipe into the repository and verify it.
    recipe_source = PUBLIC_ASSET / "build-recipe" / "configure-ffmpeg.sh"
    recipe_bytes = recipe_source.read_bytes()
    RECIPE_DESTINATION.write_bytes(recipe_bytes)
    if RECIPE_DESTINATION.read_bytes() != recipe_bytes:
        raise RuntimeError("Checked-in FFmpeg configure recipe is not byte-identical to accepted recipe.")

    # A current source manifest is written after copying the exact notices and recipe.
    source_info["buildConfiguration"]["recipeSha256"] = digest_file(RECIPE_DESTINATION)
    source_info["licensesAndNotices"]["SOURCE.txt"] = {
        "file": "SOURCE.txt",
        "sha256": digest_file(LICENSE_DIR / "SOURCE.txt"),
        "bytes": (LICENSE_DIR / "SOURCE.txt").stat().st_size,
    }
    source_info["historicalCandidates"]["preservedRecords"] = {
        name: {"file": f"historical-gyan-9.0.2/{name}", "sha256": old_hashes[name]}
        for name in historical_names
    }
    write_json(LICENSE_DIR / "SOURCES.json", source_info)

    # Confirm exact copied license bytes against the public source bundle.
    for relative, destination in copy_map.items():
        if destination.read_bytes() != (PUBLIC_ASSET / relative).read_bytes():
            raise RuntimeError(f"Final root license differs from source bundle: {destination.name}")
    expected_runtime = (PUBLIC_ASSET / "verification" / "provenance" / "ffmpeg-license.txt").read_text(encoding="utf-8").split("STDOUT:\n", 1)[1].split("\nSTDERR:\n", 1)[0]
    if (LICENSE_DIR / "BINARY-LICENSE.txt").read_text(encoding="utf-8") != expected_runtime:
        raise RuntimeError("Final runtime -L notice differs from the accepted binary output.")
    if digest_file(PUBLIC_ZIP) != EXPECTED_SOURCE_ZIP_SHA256:
        raise RuntimeError("The public source ZIP changed during license integration.")
    print(json.dumps({
        "status": "PASS",
        "binary_sha256": EXPECTED_BINARY_SHA256,
        "source_bundle": {"filename": PUBLIC_ZIP.name, "bytes": EXPECTED_SOURCE_ZIP_SIZE, "sha256": EXPECTED_SOURCE_ZIP_SHA256},
        "preserved_historical_records": sorted(historical_names),
        "copied_upstream_licenses_and_notices": copied_hashes,
        "runtime_minus_L_notice": "VERIFIED_VERBATIM",
        "configure_recipe_sha256": digest_file(RECIPE_DESTINATION),
        "formal_legal_review": "NOT_PERFORMED",
        "patent_clearance": "NOT_ASSESSED",
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
