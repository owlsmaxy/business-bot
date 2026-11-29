"""transcribe.py - Part 4: offline voice notes, no cloud, no cost.

Telegram sends voice notes as OGG/Opus. Vosk needs 16 kHz mono 16-bit PCM WAV,
so ffmpeg does the conversion and Vosk does the recognising. Both run on this
computer; the audio never leaves it.

The model is loaded once and reused, because loading it takes a second or two
and a customer should not wait for that on every message. If anything is
missing - ffmpeg, the model, the vosk package - the caller gets a clear
TranscriptionError instead of a crash, and the bot can ask the customer to type
instead.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
import threading
import wave
from dataclasses import dataclass
from pathlib import Path

from config import settings

log = logging.getLogger(__name__)

TARGET_RATE = 16000
TARGET_CHANNELS = 1
MAX_SECONDS = 180          # refuse absurdly long audio rather than block the bot
FFMPEG_TIMEOUT = 60


class TranscriptionError(RuntimeError):
    """Raised when audio cannot be turned into text. Message is user-safe."""


@dataclass(frozen=True)
class Transcription:
    text: str
    duration_seconds: float
    backend: str = "vosk"


class Transcriber:
    """Lazy, thread-safe Vosk wrapper with an ffmpeg conversion step."""

    def __init__(
        self,
        model_path: Path | None = None,
        ffmpeg_path: str | None = None,
    ) -> None:
        self.model_path = Path(model_path or settings.vosk_model_path)
        self.ffmpeg_path = ffmpeg_path or settings.ffmpeg_path
        self._model = None
        self._lock = threading.Lock()

    # ---------- availability ----------
    def ffmpeg_available(self) -> bool:
        return shutil.which(self.ffmpeg_path) is not None

    def model_available(self) -> bool:
        return self.model_path.is_dir() and any(self.model_path.iterdir())

    def available(self) -> bool:
        return settings.voice_enabled and self.model_available() and self.ffmpeg_available()

    def status(self) -> dict[str, object]:
        """For the owner dashboard / startup log."""
        return {
            "enabled": settings.voice_enabled,
            "model_path": str(self.model_path),
            "model_present": self.model_available(),
            "ffmpeg_present": self.ffmpeg_available(),
            "ffmpeg_path": self.ffmpeg_path,
        }

    # ---------- model ----------
    def _load_model(self):
        with self._lock:
            if self._model is not None:
                return self._model
            if not self.model_available():
                raise TranscriptionError(
                    "Voice is not set up yet: the speech model folder is missing. "
                    "Please type your message instead."
                )
            try:
                from vosk import Model, SetLogLevel
            except ImportError as exc:  # pragma: no cover
                raise TranscriptionError(
                    "Voice needs the 'vosk' package. Run: python -m pip install -r requirements.txt"
                ) from exc

            SetLogLevel(-1)
            log.info("Loading Vosk model from %s (first time only)", self.model_path)
            self._model = Model(str(self.model_path))
            return self._model

    # ---------- audio ----------
    def convert_to_wav(self, source: Path, destination: Path) -> Path:
        """Any audio file -> 16 kHz mono PCM WAV, via ffmpeg."""
        if not self.ffmpeg_available():
            raise TranscriptionError(
                "Voice is not set up yet: ffmpeg is missing. Please type your message instead."
            )

        command = [
            self.ffmpeg_path,
            "-nostdin", "-y", "-loglevel", "error",
            "-i", str(source),
            "-ar", str(TARGET_RATE),
            "-ac", str(TARGET_CHANNELS),
            "-f", "wav",
            "-acodec", "pcm_s16le",
            str(destination),
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=FFMPEG_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TranscriptionError("That voice note took too long to process. Please type it.") from exc
        except OSError as exc:
            raise TranscriptionError(f"Could not run ffmpeg: {exc}") from exc

        if completed.returncode != 0 or not destination.exists():
            detail = completed.stderr.decode("utf-8", "ignore").strip()[:200]
            log.warning("ffmpeg failed (%s): %s", completed.returncode, detail)
            raise TranscriptionError("That audio could not be read. Please type your message.")
        return destination

    def _check_duration(self, wav_path: Path) -> float:
        with wave.open(str(wav_path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate() or TARGET_RATE
        seconds = frames / float(rate) if rate else 0.0
        if seconds > MAX_SECONDS:
            raise TranscriptionError(
                f"That recording is longer than {MAX_SECONDS // 60} minutes. "
                "Please send a shorter one or type your message."
            )
        return seconds

    # ---------- main entry point ----------
    def transcribe(self, source: str | Path) -> Transcription:
        """Audio file in, text out. Raises TranscriptionError on any problem."""
        source_path = Path(source)
        if not source_path.exists():
            raise TranscriptionError("The voice file was not found.")

        model = self._load_model()

        with tempfile.TemporaryDirectory(prefix="maxi_voice_") as tmp:
            wav_path = Path(tmp) / "audio.wav"
            self.convert_to_wav(source_path, wav_path)
            duration = self._check_duration(wav_path)
            text = self._recognise(model, wav_path)

        if not text:
            raise TranscriptionError(
                "I could not make out the words in that voice note. "
                "Could you type it, or send it again?"
            )
        return Transcription(text=text, duration_seconds=duration)

    def transcribe_bytes(self, data: bytes, suffix: str = ".oga") -> Transcription:
        """Same as transcribe(), for audio that only exists in memory."""
        with tempfile.TemporaryDirectory(prefix="maxi_voice_in_") as tmp:
            source = Path(tmp) / f"input{suffix}"
            source.write_bytes(data)
            return self.transcribe(source)

    def _recognise(self, model, wav_path: Path) -> str:
        from vosk import KaldiRecognizer

        recogniser = KaldiRecognizer(model, TARGET_RATE)
        with wave.open(str(wav_path), "rb") as handle:
            if handle.getnchannels() != TARGET_CHANNELS or handle.getframerate() != TARGET_RATE:
                raise TranscriptionError("Audio conversion produced the wrong format.")
            while True:
                chunk = handle.readframes(4000)
                if not chunk:
                    break
                recogniser.AcceptWaveform(chunk)

        raw = recogniser.FinalResult()
        try:
            payload = json.loads(raw)
        except ValueError:
            return ""
        return str(payload.get("text", "")).strip()


_shared: Transcriber | None = None


def get_transcriber() -> Transcriber:
    global _shared
    if _shared is None:
        _shared = Transcriber()
    return _shared
