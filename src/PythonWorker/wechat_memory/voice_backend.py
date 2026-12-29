"""Explicit local voice profiles shared by the worker and live source."""
from __future__ import annotations

import importlib.util
import tempfile
import wave
from dataclasses import dataclass, field, replace
from pathlib import Path

from wechat_context_exporter.voice import VoiceTranscriptCache, decode_silk_to_wav
from wechat_context_exporter.models import Message, MessageType
from . import tinyasr
from .tinyasr import VoiceError


@dataclass(frozen=True)
class VoiceProfile:
    id: str
    language: str
    cache_key: str
    sample_rate: int


PROFILES = {
    "whisper-small": VoiceProfile("whisper-small", "zh", "small", 24000),
    "tinyasr-zh": VoiceProfile("tinyasr-zh", "zh-Hans", f"tinyasr:{tinyasr.MODEL_REVISION}:zh-Hans:beam4:api10", 16000),
    "tinyasr-yue": VoiceProfile("tinyasr-yue", "yue", f"tinyasr:{tinyasr.MODEL_REVISION}:yue:beam4:api10", 16000),
}


def get_profile(value=None) -> VoiceProfile:
    if value is None:
        return PROFILES["whisper-small"]
    if not isinstance(value, str) or value not in PROFILES:
        raise VoiceError("INVALID_ARGUMENT", "不支持的语音模型。")
    return PROFILES[value]


def _whisper_ready(root: Path) -> bool:
    try:
        snapshots = root / "models--Systran--faster-whisper-small" / "snapshots"
        return any(all((snapshot / name).is_file() and (snapshot / name).stat().st_size > 0
                       for name in ("config.json", "model.bin", "tokenizer.json"))
                   for snapshot in snapshots.iterdir())
    except OSError:
        return False


def voice_status(profile: VoiceProfile, root: Path) -> dict:
    whisper = profile.id == "whisper-small"
    installed = _whisper_ready(root) if whisper else tinyasr.model_ready(root, profile.language)
    component = importlib.util.find_spec("faster_whisper") is not None if whisper else tinyasr.runtime_available()
    return {"model": "small" if whisper else profile.id, "modelId": profile.id,
            "installed": installed, "componentAvailable": component, "requiresDownload": not installed}


def prepare_model(profile: VoiceProfile, root: Path, *, consent: bool, progress=None):
    if consent is not True:
        raise VoiceError("CONSENT_REQUIRED", "下载语音模型需要明确同意。")
    if profile.id != "whisper-small":
        return tinyasr.prepare_model(root, profile.language, consent=True, progress=progress)
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise VoiceError("CAPABILITY_UNAVAILABLE", "当前软件包缺少本地语音转写组件。") from None
    try:
        root.mkdir(parents=True, exist_ok=True)
        if progress:
            progress(0, 1, "正在准备本地语音模型")
        WhisperModel("small", device="cpu", compute_type="int8", download_root=str(root))
        if progress:
            progress(1, 1, "语音模型已就绪")
    except Exception:
        raise VoiceError("MODEL_DOWNLOAD_FAILED", "语音模型下载或加载失败，请检查网络和磁盘后重试。", True) from None


class _WhisperEngine:
    def __init__(self, root):
        if not _whisper_ready(root):
            raise VoiceError("MODEL_NOT_READY", "请先明确同意并准备所选语音模型。", True)
        try:
            from faster_whisper import WhisperModel
            self.model = WhisperModel("small", device="cpu", compute_type="int8", download_root=str(root), local_files_only=True)
        except ImportError:
            raise VoiceError("CAPABILITY_UNAVAILABLE", "当前软件包缺少本地语音转写组件。") from None
        except Exception:
            raise VoiceError("MODEL_NOT_READY", "本地 Whisper 模型无法加载，请重新准备模型。", True) from None

    def transcribe_wav(self, path):
        try:
            segments, _ = self.model.transcribe(str(path), language="zh", beam_size=5, vad_filter=True)
            return "".join(segment.text.strip() for segment in segments).strip()
        except Exception:
            raise VoiceError("TRANSCRIBE_FAILED", "本地语音识别失败。") from None

    def close(self):
        self.model = None


def _open_engine(profile: VoiceProfile, root: Path):
    return _WhisperEngine(root) if profile.id == "whisper-small" else tinyasr.TinyAsrEngine(root, profile.language)


@dataclass(frozen=True)
class VoiceItemFailure:
    index: int
    code: str


@dataclass(frozen=True, slots=True)
class UnreadableVoiceMessage(Message):
    """Private source marker; preserves the legacy rendered SYSTEM kind."""


@dataclass
class VoiceBatchReport:
    messages: list
    voice_total: int = 0
    cached: int = 0
    succeeded: int = 0
    empty: int = 0
    unavailable: int = 0
    cancelled: bool = False
    failures: list[VoiceItemFailure] = field(default_factory=list)
    unprocessed: list[int] = field(default_factory=list)

    @property
    def failed(self):
        return len(self.failures)

    @property
    def retry_indices(self):
        return sorted([failure.index for failure in self.failures] + self.unprocessed)


class VoiceTranscriber:
    def __init__(self, *, profile=None, cache=None, model_root: Path):
        self.profile = profile or get_profile()
        self.cache = cache if cache is not None else VoiceTranscriptCache()
        self.model_root = model_root

    def transcribe_messages(self, messages, progress=None, cancelled=None):
        return self.transcribe_batch(messages, progress=progress, cancelled=cancelled).messages

    def _save(self, message, text):
        try:
            self.cache.save(message.voice_path, text, self.profile.cache_key)
        except OSError:
            raise VoiceError("TRANSCRIPT_CACHE_FAILED", "转写文本无法保存，请检查磁盘和目录权限后重试。", True) from None

    def transcribe_batch(self, messages, progress=None, cancelled=None):
        result = list(messages)
        report = VoiceBatchReport(result)
        pending = []
        for index, message in enumerate(result):
            if message.type is not MessageType.VOICE and not isinstance(message, UnreadableVoiceMessage):
                continue
            report.voice_total += 1
            if not message.voice_path or not message.voice_path.is_file():
                report.unavailable += 1
                continue
            if cancelled and cancelled():
                report.cancelled = True
                pending.append((index, message))
                continue
            # A rendered message may contain a different model's transcript.
            try:
                cached = self.cache.load(message.voice_path, self.profile.cache_key)
            except OSError:
                report.failures.append(VoiceItemFailure(index, "AUDIO_UNREADABLE"))
                continue
            if cached:
                self._save(message, cached)
                report.cached += 1
                result[index] = replace(message, content=cached, transcript=cached)
            else:
                pending.append((index, message))
        if not pending:
            return report
        if report.cancelled or (cancelled and cancelled()):
            report.cancelled = True
            report.unprocessed = [index for index, _ in pending]
            return report
        if progress:
            progress(0, len(pending), "正在加载所选本地语音模型")
        engine = _open_engine(self.profile, self.model_root)
        try:
            with tempfile.TemporaryDirectory(prefix="wechat-memory-voice-") as folder:
                for current, (index, message) in enumerate(pending, 1):
                    if cancelled and cancelled():
                        report.cancelled = True
                        report.unprocessed = [i for i, _ in pending[current - 1:]]
                        break
                    path = Path(folder) / f"{current:05d}.wav"
                    try:
                        decode_silk_to_wav(message.voice_path, path, sample_rate=self.profile.sample_rate)
                    except (OSError, ValueError, RuntimeError, EOFError, wave.Error) as error:
                        if isinstance(error.__cause__, ImportError):
                            raise VoiceError("CAPABILITY_UNAVAILABLE", "当前软件包缺少微信语音解码组件。") from None
                        report.failures.append(VoiceItemFailure(index, "AUDIO_DECODE_FAILED"))
                        result[index] = replace(message, content="[语音解码失败]", transcript=None)
                    else:
                        try:
                            text = engine.transcribe_wav(path).strip()
                        except VoiceError as error:
                            if error.code != "TRANSCRIBE_FAILED":
                                raise
                            report.failures.append(VoiceItemFailure(index, "TRANSCRIBE_FAILED"))
                            result[index] = replace(message, content="[语音转写失败]", transcript=None)
                        else:
                            if text:
                                self._save(message, text)
                                report.succeeded += 1
                            else:
                                report.empty += 1
                            result[index] = replace(message, content=text or "[语音内容未识别]", transcript=text or None)
                    if progress:
                        progress(current, len(pending), f"正在本地转写语音 · 成功 {report.succeeded}，失败 {report.failed}")
        finally:
            engine.close()
        return report
