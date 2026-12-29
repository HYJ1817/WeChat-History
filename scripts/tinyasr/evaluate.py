"""Local functional/timing probe using only the caller's synthetic SAPI samples."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import time
import wave
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src/PythonWorker"), str(ROOT / "src/PythonWorker/vendor")]
import pysilk
from wechat_memory import tinyasr, voice_backend
from wechat_context_exporter.models import Message, MessageType
from wechat_context_exporter.voice import VoiceTranscriptCache


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--whisper-model-root", type=Path)
    args = parser.parse_args()
    inputs = json.loads((args.directory / "inputs.json").read_text(encoding="utf-8"))
    results = []
    profile = voice_backend.get_profile("tinyasr-zh")
    with patch.object(tinyasr, "urlopen", side_effect=AssertionError("Evaluation must be offline")):
        started = time.perf_counter()
        engine = tinyasr.TinyAsrEngine(args.model_root, "zh-Hans")
        tiny_load = time.perf_counter() - started
        try:
            for number, item in enumerate(inputs):
                path = Path(item["path"])
                with wave.open(str(path), "rb") as audio:
                    duration = audio.getnframes() / audio.getframerate()
                    pcm = audio.readframes(audio.getnframes())
                elapsed, texts = [], []
                for _ in range(3):
                    started = time.perf_counter()
                    texts.append(engine.transcribe_wav(path))
                    elapsed.append(time.perf_counter() - started)
                if not texts[0] or len(set(texts)) != 1:
                    raise AssertionError("Synthetic recognition must be nonempty and repeatable.")
                silk = args.directory / f"synthetic-{number}.silk"
                with silk.open("wb") as output:
                    pysilk.encode(io.BytesIO(pcm), output, 16000, 24000)
                message = Message("synthetic", "synthetic", "synthetic", datetime.now(timezone.utc),
                                  MessageType.VOICE, "[语音]", audio_path=silk)
                cache = VoiceTranscriptCache(args.directory / f"cache-{number}")
                transcriber = voice_backend.VoiceTranscriber(profile=profile, cache=cache, model_root=args.model_root)
                started = time.perf_counter()
                transformed = transcriber.transcribe_messages([message])[0]
                pipeline_time = time.perf_counter() - started
                started = time.perf_counter()
                cached = transcriber.transcribe_messages([message])[0]
                cache_time = time.perf_counter() - started
                if not transformed.transcript or transformed.transcript != cached.transcript:
                    raise AssertionError("SILK pipeline/cache failed.")
                results.append({"sample": path.name, "authoredText": item["authoredText"], "seconds": duration,
                                "wavSha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                "tinyasrText": texts[0], "tinyasrSeconds": elapsed, "tinyasrMedianSeconds": median(elapsed),
                                "silkText": transformed.transcript, "silkPipelineSeconds": pipeline_time, "cacheSeconds": cache_time})
            silent = args.directory / "synthetic-silence.wav"
            with wave.open(str(silent), "wb") as output:
                output.setnchannels(1); output.setsampwidth(2); output.setframerate(16000)
                output.writeframes(bytes(32000))
            if engine.transcribe_wav(silent) != "":
                raise AssertionError("Silence produced text.")
        finally:
            engine.close()
        # A separately loaded Cantonese model must handle empty audio without
        # inventing speech. This does not test Cantonese recognition accuracy.
        with tinyasr.TinyAsrEngine(args.model_root, "yue") as cantonese:
            if cantonese.transcribe_wav(silent) != "":
                raise AssertionError("Cantonese silence produced text.")
        whisper_load = None
        if args.whisper_model_root:
            started = time.perf_counter()
            whisper = voice_backend._open_engine(voice_backend.get_profile("whisper-small"), args.whisper_model_root)
            whisper_load = time.perf_counter() - started
            try:
                for item in results:
                    elapsed, texts = [], []
                    for _ in range(3):
                        started = time.perf_counter()
                        texts.append(whisper.transcribe_wav(args.directory / item["sample"]))
                        elapsed.append(time.perf_counter() - started)
                    item.update(whisperText=texts[0], whisperSeconds=elapsed, whisperMedianSeconds=median(elapsed))
            finally:
                whisper.close()
    report = {"scope": "Three synthetic Huihui Mandarin samples; local function/timing probe, not real WeChat accuracy or a representative benchmark.",
              "sourceRevision": tinyasr.SOURCE_REVISION, "modelRevision": tinyasr.MODEL_REVISION,
              "tinyasrLoadSeconds": tiny_load, "whisperLoadSeconds": whisper_load,
              "mandarinSilenceEmpty": True, "cantoneseModelLoadsAndSilenceEmpty": True,
              "realCantoneseAccuracyTested": False, "results": results}
    (args.directory / "results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
