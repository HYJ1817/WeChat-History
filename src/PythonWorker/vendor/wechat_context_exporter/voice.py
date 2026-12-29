# Vendored from wechat-ai-memory (MIT), commit 14d94db8b1affa12a2d7d88f0f830c1e0b8d752a.
# Copyright (c) 2026 WeChat AI Memory contributors. See LICENSES/wechat-ai-memory-LICENSE.txt.
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import wave
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterable

from .models import Message, MessageType


ProgressCallback = Callable[[int, int, str], None]


def default_voice_model() -> str:
    return os.environ.get("WECHAT_AI_MEMORY_WHISPER_MODEL", "small")


def app_data_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
    return base / "WeChatAIMemory"


def voice_placeholder(duration_ms: int | None, available: bool = True) -> str:
    duration = f" · {max(1, round(duration_ms / 1000))} 秒" if duration_ms else ""
    state = "待转写" if available else "音频暂不可读"
    return f"[语音消息{duration} · {state}]"


def audio_fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _lock_cache(handle) -> None:
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_cache(handle) -> None:
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class VoiceTranscriptCache:
    def __init__(self, root: Path | None = None, *, correction_namespace: str | None = None) -> None:
        self.root = root or app_data_dir() / "voice-transcripts"
        self.correction_namespace = correction_namespace

    def _correction_path(self, fingerprint: str) -> Path:
        if self.correction_namespace is None:
            return self.root / f"{fingerprint}.correction.json"
        namespace = hashlib.sha256(self.correction_namespace.encode("utf-8")).hexdigest()
        return self.root / "corrections" / namespace / f"{fingerprint}.json"

    def load(self, audio_path: Path, model: str | None = None) -> str | None:
        fingerprint = audio_fingerprint(audio_path)
        return self.load_fingerprint(fingerprint, model)

    def load_fingerprint(self, fingerprint: str, model: str | None = None, *, include_correction: bool = True) -> str | None:
        if not isinstance(fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None:
            raise ValueError("invalid audio fingerprint")
        # Per-model records coexist; the legacy file also represents the latest
        # displayed transcript and keeps old small-model caches readable.
        paths = [self._model_path(fingerprint, model)] if model else [self._correction_path(fingerprint)] if include_correction else []
        paths.append(self.root / f"{fingerprint}.json")
        for path in paths:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict) or (model and payload.get("model") != model):
                continue
            transcript = payload.get("transcript")
            if isinstance(transcript, str) and transcript.strip():
                return transcript.strip()
        return None

    def set_correction(self, fingerprint: str, text: str | None, *, expected_revision=...) -> None:
        if (not isinstance(fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None
                or text is not None and (not isinstance(text, str) or not text.strip()
                                          or len(text) > 16000 or "\0" in text)):
            raise ValueError("invalid correction")
        if text is not None:
            text.encode("utf-8")
        self.root.mkdir(parents=True, exist_ok=True)
        revision = secrets.token_hex(16)
        with (self.root / ".write-lock").open("a+b") as lease:
            _lock_cache(lease)
            try:
                actual = self._revision_text()
                actual = "interrupted:" + actual[8:] if actual.startswith("writing:") else actual
                if expected_revision is not ... and expected_revision != actual:
                    raise ValueError("correction revision changed")
                self._write_revision("writing:" + revision)
                target = self._correction_path(fingerprint)
                if text is None:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    self._atomic_text(target, json.dumps({"transcript": text.strip(), "manual": True}, ensure_ascii=False))
                self._write_revision(revision)
            finally:
                _unlock_cache(lease)

    def save(self, audio_path: Path, transcript: str, model: str) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        fingerprint = audio_fingerprint(audio_path)
        payload = json.dumps({"transcript": transcript, "model": model}, ensure_ascii=False, indent=2)
        revision = secrets.token_hex(16)
        with (self.root / ".write-lock").open("a+b") as lease:
            _lock_cache(lease)
            try:
                self._write_revision("writing:" + revision)
                for target in (self._model_path(fingerprint, model), self.root / f"{fingerprint}.json"):
                    self._atomic_text(target, payload)
                self._write_revision(revision)
            finally:
                _unlock_cache(lease)

    def revision(self) -> str:
        try:
            lease = (self.root / ".write-lock").open("r+b")
        except FileNotFoundError:
            return self._revision_text()
        with lease:
            try:
                _lock_cache(lease)
            except OSError:
                return "writing:locked"
            try:
                value = self._revision_text()
                # A dead writer releases its OS lease. Each text record is
                # atomic, so the last published display text remains readable.
                return "interrupted:" + value[8:] if value.startswith("writing:") else value
            finally:
                _unlock_cache(lease)

    def _revision_text(self) -> str:
        try:
            return (self.root / ".revision").read_text(encoding="ascii")
        except FileNotFoundError:
            return ""

    def _write_revision(self, value: str) -> None:
        self._atomic_text(self.root / ".revision", value)

    @staticmethod
    def _atomic_text(target: Path, value: str) -> None:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", mode="w", encoding="utf-8", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(value)
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _model_path(self, fingerprint: str, model: str) -> Path:
        model_hash = hashlib.sha256(model.encode("utf-8")).hexdigest()[:32]
        return self.root / f"{fingerprint}.{model_hash}.json"

    def _path(self, audio_path: Path) -> Path:
        return self.root / f"{audio_fingerprint(audio_path)}.json"


def decode_silk_to_wav(source: Path, destination: Path, sample_rate: int = 24_000) -> Path:
    try:
        import pysilk
    except ImportError as exc:
        raise RuntimeError("当前软件包缺少微信语音解码组件，请重新安装最新版。") from exc

    pcm = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    with source.open("rb") as silk_stream:
        pysilk.decode(silk_stream, pcm, sample_rate)
    pcm.seek(0)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(destination), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.read())
    pcm.close()
    return destination


class VoiceTranscriber:
    def __init__(
        self,
        model_name: str | None = None,
        cache: VoiceTranscriptCache | None = None,
        model_root: Path | None = None,
    ) -> None:
        self.model_name = model_name or default_voice_model()
        self.cache = cache or VoiceTranscriptCache()
        self.model_root = model_root or app_data_dir() / "models"

    def transcribe_messages(
        self,
        messages: Iterable[Message],
        progress: ProgressCallback | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> list[Message]:
        result = list(messages)
        targets = [
            (index, message)
            for index, message in enumerate(result)
            if message.type is MessageType.VOICE and message.voice_path and message.voice_path.is_file()
        ]
        pending: list[tuple[int, Message]] = []
        for index, message in targets:
            cached = message.transcript or self.cache.load(message.voice_path, self.model_name)
            if cached:
                result[index] = replace(message, content=cached, transcript=cached)
            else:
                pending.append((index, message))
        if not pending:
            return result

        if progress:
            progress(0, len(pending), "正在准备本地语音模型，首次使用需要下载一次")
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("当前软件包缺少本地语音转写组件，请重新安装最新版。") from exc

        self.model_root.mkdir(parents=True, exist_ok=True)
        model = WhisperModel(
            self.model_name,
            device="cpu",
            compute_type="int8",
            download_root=str(self.model_root),
        )
        with tempfile.TemporaryDirectory(prefix="wechat-memory-voice-") as temp_name:
            for current, (index, message) in enumerate(pending, start=1):
                if cancelled and cancelled():
                    break
                if progress:
                    progress(current - 1, len(pending), f"正在转写语音 {current}/{len(pending)}")
                wav_path = Path(temp_name) / f"{current:05d}.wav"
                decode_silk_to_wav(message.voice_path, wav_path)
                segments, _info = model.transcribe(
                    str(wav_path),
                    language="zh",
                    beam_size=5,
                    vad_filter=True,
                )
                transcript = "".join(segment.text.strip() for segment in segments).strip()
                if not transcript:
                    transcript = "[语音内容未识别]"
                self.cache.save(message.voice_path, transcript, self.model_name)
                result[index] = replace(message, content=transcript, transcript=transcript)
                if progress:
                    progress(current, len(pending), f"已转写语音 {current}/{len(pending)}")
        return result
