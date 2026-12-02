"""Synthetic-only FFmpeg discovery and WXGF decoder integration tests."""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
WORKER_DIR = ROOT / "src" / "PythonWorker"
VENDOR_DIR = WORKER_DIR / "vendor"
for _path in (WORKER_DIR, VENDOR_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from wechat_context_exporter.sources.base import SourceError  # noqa: E402
from wechat_context_exporter.sources import wechat4_media as media  # noqa: E402

ACCEPTED_FFMPEG = (
    ROOT
    / "artifacts"
    / "ffmpeg-minimal-build-20261130-01"
    / "build-output"
    / "ffmpeg-install"
    / "bin"
    / "ffmpeg.exe"
)
FIXTURE_B64 = ROOT / "tests" / "PythonWorker.Tests" / "fixtures" / "ffmpeg-minimal" / "synthetic-64x48.wxgf.b64"
EXPECTED_WXGF_SHA256 = "81478bbd6b136160c0797ec27cd1b85edc79814103b655c0392167d9376b78d5"
EXPECTED_PNG_SHA256 = "36f09ca69968cc27487e9e15ebea063855348acab17e9dd59ef084df2320235f"
EXPECTED_FFMPEG_SHA256 = "bebffbc9d60f02bc6c71dadf3e34edd13f1e802e23a0d7839c3f282599664f2d"
EXPECTED_FFMPEG_BYTES = 2_855_936


def _synthetic_wxgf() -> bytes:
    data = base64.b64decode(FIXTURE_B64.read_text(encoding="ascii").strip(), validate=True)
    if hashlib.sha256(data).hexdigest() != EXPECTED_WXGF_SHA256:
        raise AssertionError("The checked-in synthetic WXGF fixture hash changed.")
    return data


class FfmpegDiscoveryTests(unittest.TestCase):
    def _tempdir(self):
        return tempfile.TemporaryDirectory(
            prefix=f"wechat-ffmpeg-test-{uuid.uuid4()}-",
            dir=tempfile.gettempdir(),
        )

    def test_frozen_worker_prefers_its_sibling_decoder_over_cwd(self):
        with self._tempdir() as temporary:
            root = Path(temporary)
            worker_dir = root / "worker"
            decoder = worker_dir / "ffmpeg" / "ffmpeg.exe"
            decoder.parent.mkdir(parents=True)
            decoder.write_bytes(b"trusted worker payload marker")
            executable = worker_dir / "WechatMemory.Worker.exe"
            executable.write_bytes(b"synthetic worker executable marker")
            cwd = root / "cwd"
            cwd.mkdir()
            (cwd / "ffmpeg.exe").write_bytes(b"untrusted cwd decoy")

            with (
                mock.patch.object(media.sys, "frozen", True, create=True),
                mock.patch.object(media.sys, "executable", str(executable)),
                mock.patch.dict(os.environ, {"FFMPEG_PATH": "", "PATH": str(cwd)}),
                mock.patch.object(media.shutil, "which", side_effect=AssertionError("frozen lookup must not search PATH")),
            ):
                self.assertEqual(media._find_ffmpeg(), str(decoder))

    def test_frozen_missing_sibling_does_not_use_cwd_or_path(self):
        with self._tempdir() as temporary:
            root = Path(temporary)
            worker = root / "worker" / "WechatMemory.Worker.exe"
            worker.parent.mkdir()
            worker.write_bytes(b"synthetic worker executable marker")
            cwd = root / "cwd"
            cwd.mkdir()
            (cwd / "ffmpeg.exe").write_bytes(b"untrusted cwd decoy")

            with (
                mock.patch.object(media.sys, "frozen", True, create=True),
                mock.patch.object(media.sys, "executable", str(worker)),
                mock.patch.dict(os.environ, {"FFMPEG_PATH": "", "PATH": str(cwd)}),
                mock.patch.object(media.shutil, "which", side_effect=AssertionError("frozen lookup must not search PATH")),
            ):
                self.assertIsNone(media._find_ffmpeg())

    def test_explicit_environment_override_must_be_an_existing_file(self):
        with self._tempdir() as temporary:
            root = Path(temporary)
            override = root / "explicit-ffmpeg.exe"
            override.write_bytes(b"explicit override marker")
            with mock.patch.dict(os.environ, {"FFMPEG_PATH": str(override)}):
                self.assertEqual(media._find_ffmpeg(), str(override))
            missing = root / "missing-ffmpeg.exe"
            with mock.patch.dict(os.environ, {"FFMPEG_PATH": str(missing)}):
                with self.assertRaisesRegex(SourceError, "FFMPEG_PATH.*existing FFmpeg file"):
                    media._find_ffmpeg()

    def test_source_path_fallback_excludes_current_directory(self):
        with self._tempdir() as temporary:
            cwd = Path(temporary) / "cwd"
            cwd.mkdir()
            decoy = cwd / "ffmpeg.exe"
            decoy.write_bytes(b"untrusted cwd decoy")
            original_cwd = Path.cwd()
            try:
                os.chdir(cwd)
                with (
                    mock.patch.object(media.sys, "frozen", False, create=True),
                    mock.patch.dict(os.environ, {"FFMPEG_PATH": "", "PATH": str(cwd)}),
                    mock.patch.object(media.shutil, "which", return_value=str(decoy)) as which,
                ):
                    self.assertIsNone(media._find_ffmpeg())
                    self.assertNotIn(str(cwd), which.call_args.kwargs.get("path", ""))
            finally:
                os.chdir(original_cwd)

    def test_source_path_fallback_can_find_an_external_decoder(self):
        with self._tempdir() as temporary:
            root = Path(temporary)
            cwd = root / "cwd"
            binary_dir = root / "tools"
            cwd.mkdir()
            binary_dir.mkdir()
            decoder = binary_dir / "ffmpeg.exe"
            decoder.write_bytes(b"source path decoder marker")
            original_cwd = Path.cwd()
            try:
                os.chdir(cwd)
                with (
                    mock.patch.object(media.sys, "frozen", False, create=True),
                    mock.patch.dict(os.environ, {"FFMPEG_PATH": "", "PATH": str(binary_dir)}),
                    mock.patch.object(media.shutil, "which", return_value=str(decoder)),
                ):
                    self.assertEqual(media._find_ffmpeg(), str(decoder))
            finally:
                os.chdir(original_cwd)

    def test_explicit_function_path_must_exist_and_is_used(self):
        wxgf = _synthetic_wxgf()
        with self._tempdir() as temporary:
            root = Path(temporary)
            missing = root / "missing-ffmpeg.exe"
            with self.assertRaisesRegex(SourceError, "explicit FFmpeg path.*existing FFmpeg file"):
                media.decode_wxgf_image(wxgf, missing)

            explicit = root / "explicit-ffmpeg.exe"
            explicit.write_bytes(b"explicit override marker")
            png = b"\x89PNG\r\n\x1a\nsynthetic mocked PNG"
            with (
                mock.patch.object(media, "_find_ffmpeg", side_effect=AssertionError("explicit path must win")),
                mock.patch.object(media.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=png, stderr=b"")) as run,
            ):
                self.assertEqual(media.decode_wxgf_image(wxgf, explicit), png)
                self.assertEqual(run.call_args.args[0][0], str(explicit))

    def test_missing_source_decoder_reports_supported_behavior(self):
        with (
            mock.patch.object(media, "_find_ffmpeg", return_value=None),
            mock.patch.dict(os.environ, {"FFMPEG_PATH": ""}),
        ):
            with self.assertRaisesRegex(SourceError, "require the bundled FFmpeg decoder"):
                media.decode_wxgf_image(_synthetic_wxgf())

    @unittest.skipUnless(ACCEPTED_FFMPEG.is_file(), "accepted FFmpeg build artifact is not available")
    def test_copied_accepted_decoder_performs_synthetic_wxgf_decode(self):
        self.assertEqual(ACCEPTED_FFMPEG.stat().st_size, EXPECTED_FFMPEG_BYTES)
        self.assertEqual(hashlib.sha256(ACCEPTED_FFMPEG.read_bytes()).hexdigest(), EXPECTED_FFMPEG_SHA256)
        wxgf = _synthetic_wxgf()
        original_cwd = Path.cwd()

        with self._tempdir() as temporary:
            root = Path(temporary)
            worker_dir = root / "worker"
            decoder = worker_dir / "ffmpeg" / "ffmpeg.exe"
            decoder.parent.mkdir(parents=True)
            shutil.copyfile(ACCEPTED_FFMPEG, decoder)
            worker_executable = worker_dir / "WechatMemory.Worker.exe"
            worker_executable.write_bytes(b"synthetic worker executable marker")
            cwd = root / "cwd"
            cwd.mkdir()
            (cwd / "ffmpeg.exe").write_bytes(b"untrusted cwd decoy")

            try:
                os.chdir(cwd)
                with (
                    mock.patch.object(media.sys, "frozen", True, create=True),
                    mock.patch.object(media.sys, "executable", str(worker_executable)),
                    mock.patch.dict(os.environ, {"FFMPEG_PATH": "", "PATH": str(cwd)}),
                ):
                    png = media.decode_wxgf_image(wxgf)
            finally:
                os.chdir(original_cwd)

        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(hashlib.sha256(png).hexdigest(), EXPECTED_PNG_SHA256)


if __name__ == "__main__":
    unittest.main()
