"""Pinned TinyASR models and the Windows C ABI. No implicit network access."""
from __future__ import annotations

import ctypes
import gzip
import hashlib
import json
import os
import sys
import tempfile
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request, urlopen

SOURCE_REVISION = "8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0"
MODEL_REVISION = "fd84d0d9d53869464859e521b7e783ddae89f056"
API_VERSION = 10


class VoiceError(RuntimeError):
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable


@dataclass(frozen=True)
class Asset:
    filename: str
    download_bytes: int
    download_sha256: str
    size_bytes: int
    sha256: str

    @property
    def name(self) -> str:
        return self.filename.removesuffix(".gz")


ASSETS = {
    "zh": Asset("zh.tzf.gz", 37_248_428, "533cd1ccf30fc6f4e0308dfa81f80f0323bacc51a927c1850a24e7a8e176bb59",
                49_852_403, "77e634e6b16298862169df056b9f279dc9d4fd13f982eccc4f690c86a35e1bdd"),
    "yue": Asset("yue.tzf.gz", 39_728_127, "8e7cce5aed5c546930259bb7f0eb5073b72194c2a403775b5b30e00c32fec29e",
                 44_359_429, "a1976fee77ded43003a17bfd6c77645b264c79b3d09543e2bb07d26fa648132c"),
    "vad": Asset("silero_vad.onnx.gz", 1_936_861, "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13",
                 2_204_103, "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"),
}


def _language_asset(language: str) -> Asset:
    if language not in ("zh-Hans", "yue"):
        raise VoiceError("INVALID_ARGUMENT", "不支持的 TinyASR 语言。")
    return ASSETS["zh" if language == "zh-Hans" else "yue"]


def model_directory(root: Path) -> Path:
    return root / "tinyasr" / MODEL_REVISION


def _hash_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def asset_ready(root: Path, asset: Asset) -> bool:
    path = root / asset.name
    try:
        return path.is_file() and path.stat().st_size == asset.size_bytes and _hash_file(path) == asset.sha256
    except OSError:
        return False


def model_ready(root: Path, language: str) -> bool:
    asset = _language_asset(language)
    return all(asset_ready(model_directory(root), item) for item in (asset, ASSETS["vad"]))


def _fetch_asset(root: Path, asset: Asset) -> Path:
    """Verify both representations, then publish; never expose a partial model."""
    if asset_ready(root, asset):
        return root / asset.name
    root.mkdir(parents=True, exist_ok=True)
    temporary: list[Path] = []
    try:
        with tempfile.NamedTemporaryFile(dir=root, suffix=".part", delete=False) as packed:
            temporary.append(Path(packed.name))
            request = Request(
                f"https://huggingface.co/TelegramMessenger/TinyASR/resolve/{MODEL_REVISION}/models/{asset.filename}",
                headers={"User-Agent": "WeChat-History-Local-ASR"},
            )
            digest, count = hashlib.sha256(), 0
            with urlopen(request, timeout=30) as response:
                while chunk := response.read(1024 * 1024):
                    count += len(chunk)
                    if count > asset.download_bytes:
                        raise ValueError("download size")
                    digest.update(chunk)
                    packed.write(chunk)
            if count != asset.download_bytes or digest.hexdigest() != asset.download_sha256:
                raise ValueError("download checksum")
        with tempfile.NamedTemporaryFile(dir=root, suffix=".part", delete=False) as unpacked:
            temporary.append(Path(unpacked.name))
            digest, count = hashlib.sha256(), 0
            with gzip.open(temporary[0], "rb") as source:
                while chunk := source.read(1024 * 1024):
                    count += len(chunk)
                    if count > asset.size_bytes:
                        raise ValueError("unpacked size")
                    digest.update(chunk)
                    unpacked.write(chunk)
            if count != asset.size_bytes or digest.hexdigest() != asset.sha256:
                raise ValueError("unpacked checksum")
        target = root / asset.name
        os.replace(temporary[1], target)
        return target
    except (OSError, EOFError, ValueError):
        raise VoiceError("MODEL_DOWNLOAD_FAILED", "TinyASR 模型下载或校验失败，请检查网络和磁盘后重试。", True) from None
    finally:
        for path in temporary:
            path.unlink(missing_ok=True)


def prepare_model(root: Path, language: str, *, consent: bool, progress=None) -> None:
    asset = _language_asset(language)
    if consent is not True:
        raise VoiceError("CONSENT_REQUIRED", "下载语音模型需要明确同意。")
    if not runtime_available():
        raise VoiceError("CAPABILITY_UNAVAILABLE", "当前构建未安装 TinyASR 本地组件，请使用已准备该组件的构建。")
    for index, item in enumerate((asset, ASSETS["vad"])):
        if progress:
            progress(index, 2, "正在下载并校验 TinyASR 模型")
        _fetch_asset(model_directory(root), item)
    # Preparation means weights AND native loading have been checked.
    with TinyAsrEngine(root, language):
        pass
    if progress:
        progress(2, 2, "TinyASR 模型已就绪")


def runtime_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "tinyasr"
    configured = os.environ.get("WECHAT_MEMORY_TINYASR_RUNTIME")
    if configured:
        return Path(configured).resolve()
    return Path(__file__).resolve().parents[3] / ".tools" / "tinyasr" / "runtime"


def _runtime_library() -> Path | None:
    root = runtime_directory()
    try:
        manifest = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
        if (manifest.get("schemaVersion") != 1 or manifest.get("sourceRevision") != SOURCE_REVISION
                or manifest.get("apiVersion") != API_VERSION or manifest.get("target") != "x86_64-pc-windows-msvc"):
            return None
        item = manifest["library"]
        if item["filename"] != "tinyasr.dll":
            return None
        path = root / "tinyasr.dll"
        if path.stat().st_size != item["sizeBytes"] or _hash_file(path) != item["sha256"]:
            return None
        return path
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def runtime_available() -> bool:
    return sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8 and _runtime_library() is not None


def _open_library():
    path = _runtime_library()
    if path is None or sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise VoiceError("CAPABILITY_UNAVAILABLE", "TinyASR 本地组件缺失或校验失败。")
    try:
        # DLL load paths are restricted to the component directory and system defaults.
        library = ctypes.CDLL(str(path), winmode=0x1100)
        pointer, string, size = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        signatures = {
            "tinyasr_version": ([], ctypes.c_uint32),
            "tinyasr_load_file": ([string, string, string, size], pointer),
            "tinyasr_free": ([pointer], None),
            "tinyasr_set_threads": ([pointer, ctypes.c_uint32], None),
            "tinyasr_file_new": ([pointer, string, ctypes.c_uint32, string, size], pointer),
            "tinyasr_file_push": ([pointer, ctypes.POINTER(ctypes.c_float), size], None),
            "tinyasr_file_finish": ([pointer], None),
            "tinyasr_file_next": ([pointer], string),
            "tinyasr_file_free": ([pointer], None),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(library, name)
            function.argtypes, function.restype = arguments, result
        if library.tinyasr_version() != API_VERSION:
            raise ValueError("API version")
        return library
    except (OSError, AttributeError, ValueError):
        raise VoiceError("CAPABILITY_UNAVAILABLE", "TinyASR 组件版本不兼容或无法加载，请重新构建组件。") from None


class TinyAsrEngine:
    def __init__(self, root: Path, language: str):
        asset = _language_asset(language)
        if not model_ready(root, language):
            raise VoiceError("MODEL_NOT_READY", "请先明确同意并准备所选语音模型。", True)
        self.library, self.language = _open_library(), language
        error = ctypes.create_string_buffer(512)
        directory = model_directory(root)
        self._model = self.library.tinyasr_load_file(
            str(directory / asset.name).encode("utf-8"),
            str(directory / ASSETS["vad"].name).encode("utf-8"), error, len(error))
        if not self._model:
            raise VoiceError("MODEL_NOT_READY", "TinyASR 模型无法加载，请重新准备模型。", True)
        self.library.tinyasr_set_threads(self._model, min(4, os.cpu_count() or 1))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self._model:
            self.library.tinyasr_free(self._model)
            self._model = None

    def transcribe_wav(self, path: Path) -> str:
        if not self._model:
            raise VoiceError("TRANSCRIBE_FAILED", "TinyASR 模型已关闭。")
        parts: list[str] = []
        output_size = 0

        def drain(handle):
            nonlocal output_size
            while raw := self.library.tinyasr_file_next(handle):
                if len(raw) > 1024 * 1024:
                    raise ValueError("output size")
                words = json.loads(raw)
                if not isinstance(words, list):
                    raise ValueError("words")
                for word in words:
                    if not isinstance(word, dict) or not isinstance(word.get("text"), str):
                        raise ValueError("word")
                    text = word["text"]
                    output_size += len(text)
                    if output_size > 1024 * 1024:
                        raise ValueError("output size")
                    if parts and word.get("join") is not True:
                        parts.append(" ")
                    parts.append(text)

        try:
            with wave.open(str(path), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
                    raise VoiceError("VOICE_DECODE_FAILED", "TinyASR 需要 16 kHz 单声道 PCM 音频。")
                error = ctypes.create_string_buffer(512)
                handle = self.library.tinyasr_file_new(self._model, self.language.encode("ascii"), 4, error, len(error))
                if not handle:
                    raise VoiceError("TRANSCRIBE_FAILED", "TinyASR 无法开始识别所选语言。")
                try:
                    while chunk := audio.readframes(16000):
                        samples = array("h", chunk)
                        if sys.byteorder != "little":
                            samples.byteswap()
                        floats = array("f", (value / 32768.0 for value in samples))
                        buffer = (ctypes.c_float * len(floats)).from_buffer(floats)
                        self.library.tinyasr_file_push(handle, buffer, len(floats))
                        drain(handle)
                    self.library.tinyasr_file_finish(handle)
                    drain(handle)
                finally:
                    self.library.tinyasr_file_free(handle)
            return "".join(parts).strip()
        except (OSError, wave.Error, ValueError, TypeError, UnicodeError):
            raise VoiceError("TRANSCRIBE_FAILED", "TinyASR 音频读取或识别失败。") from None
