"""NARRATOR — Dual-Voice Neural Voiceover + Exact Millisecond Word Sync (Monolith Mind v4)."""

from __future__ import annotations

import asyncio
import inspect
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from august_house.transcribe import WordToken

VOICE_PERSONAS: dict[str, tuple[str, ...]] = {
    # Deep, warm, authoritative Wall Street / documentary narrator
    "male_authority": ("en-US-AndrewMultilingualNeural", "en-US-ChristopherNeural"),
    # Crisp, confident modern Bloomberg / tech anchor
    "female_editorial": ("en-US-AvaMultilingualNeural", "en-US-AriaNeural"),
}


@dataclass(frozen=True)
class NarratorTrack:
    audio_path: Path
    speech_duration_sec: float
    handoff_pause_sec: float
    total_intro_sec: float
    words: tuple[WordToken, ...]
    voice_persona: str
    voice_id: str
    script: str


def select_narrator_persona(preferred: str, mood: str, speaker_context: str = "") -> str:
    """Resolve narrator persona ('male_authority' vs 'female_editorial') from explicit choice or mood mentality."""
    norm = (preferred or "").strip().lower()
    if norm in {"male_authority", "male"}:
        return "male_authority"
    if norm in {"female_editorial", "female"}:
        return "female_editorial"

    mood_norm = (mood or "").strip().lower()
    if mood_norm in {"future_tech", "modern_pulse"}:
        return "female_editorial"
    if mood_norm in {"dark_tension", "executive_piano"}:
        return "male_authority"

    ctx_low = (speaker_context or "").lower()
    if any(k in ctx_low for k in ("ai", "tech", "mindset", "psychology", "habit")):
        return "female_editorial"
    return "male_authority"


def _clean_narrator_script(raw_script: str) -> str:
    txt = str(raw_script or "").strip()
    txt = txt.strip('"\'`')
    txt = re.sub(r"[*_#`~]+", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _probe_audio_duration(audio_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if proc.returncode == 0 and proc.stdout.strip():
        try:
            dur = float(proc.stdout.strip().splitlines()[0])
            if dur > 0.1:
                return round(dur, 3)
        except ValueError:
            pass
    return 0.0


def _build_weighted_words(script: str, speech_dur: float) -> tuple[WordToken, ...]:
    tokens = script.split()
    if not tokens:
        return ()
    start_t = 0.04
    end_t = max(start_t + 0.30, speech_dur - 0.05)
    span = max(0.25, end_t - start_t)
    total_chars = max(1, sum(len(t) for t in tokens))

    out: list[WordToken] = []
    cur = start_t
    for tok in tokens:
        w_dur = span * (len(tok) / total_chars)
        w_end = min(speech_dur, max(cur + 0.06, cur + w_dur))
        out.append(WordToken(start=round(cur, 3), end=round(w_end, 3), word=tok))
        cur = w_end
    return tuple(out)


async def _stream_edge_tts(
    script: str,
    voice_id: str,
    raw_mp3: Path,
    rate: str,
) -> list[WordToken]:
    import aiohttp  # type: ignore
    import edge_tts  # type: ignore

    kwargs: dict[str, Any] = {"rate": rate}
    sig = inspect.signature(edge_tts.Communicate.__init__)
    if "boundary" in sig.parameters:
        kwargs["boundary"] = "WordBoundary"

    connector: aiohttp.TCPConnector | None = None
    if "connector" in sig.parameters:
        # ThreadedResolver avoids Windows c-ares AsyncResolver DNS lookup failures
        connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
        kwargs["connector"] = connector

    comm = edge_tts.Communicate(script, voice_id, **kwargs)
    boundary_words: list[WordToken] = []

    try:
        with raw_mp3.open("wb") as fh:
            async for chunk in comm.stream():
                ctype = chunk.get("type")
                if ctype == "audio":
                    data = chunk.get("data")
                    if data:
                        fh.write(data)
                elif ctype == "WordBoundary":
                    w_text = str(chunk.get("text") or "").strip()
                    if not w_text:
                        continue
                    offset_sec = float(chunk.get("offset") or 0.0) / 10_000_000.0
                    dur_sec = max(0.08, float(chunk.get("duration") or 0.0) / 10_000_000.0)
                    boundary_words.append(
                        WordToken(
                            start=round(max(0.0, offset_sec), 3),
                            end=round(max(0.08, offset_sec + dur_sec), 3),
                            word=w_text,
                        )
                    )
    finally:
        if connector is not None:
            await connector.close()
    return boundary_words


def synthesize_narrator_intro(
    script: str,
    *,
    persona: str,
    out_path: Path,
    handoff_pause_sec: float = 0.25,
    rate: str = "+6%",
) -> NarratorTrack:
    """Synthesize studio neural voiceover intro with exact word timestamps and guaranteed silence gap."""
    cleaned = _clean_narrator_script(script)
    if len(cleaned.split()) < 3:
        raise ValueError(f"Narrator script too short (< 3 words): {cleaned!r}")

    resolved_persona = select_narrator_persona(persona, mood="")
    voice_candidates = VOICE_PERSONAS.get(resolved_persona, VOICE_PERSONAS["male_authority"])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw_mp3 = out_path.with_name(f"{out_path.stem}_raw.mp3")

    last_err: Exception | None = None
    chosen_voice = voice_candidates[0]
    raw_words: list[WordToken] = []
    succeeded = False

    for voice_id in voice_candidates:
        if raw_mp3.is_file():
            raw_mp3.unlink(missing_ok=True)
        try:
            raw_words = asyncio.run(_stream_edge_tts(cleaned, voice_id, raw_mp3, rate))
            if raw_mp3.is_file() and raw_mp3.stat().st_size > 1_000:
                chosen_voice = voice_id
                succeeded = True
                break
            last_err = RuntimeError(f"edge-tts produced empty audio for {voice_id}")
        except Exception as err:
            last_err = err

    if not succeeded:
        raise RuntimeError(f"All neural narrator voices failed for {resolved_persona}: {last_err}")

    # Trim trailing dead digital silence cleanly so speech ends right on the final syllable
    trim_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(raw_mp3),
        "-af",
        "areverse,silenceremove=start_periods=1:start_duration=0.04:start_threshold=-45dB,areverse",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "192k",
        str(out_path),
    ]
    trim_proc = subprocess.run(trim_cmd, capture_output=True, text=True, timeout=30)
    if trim_proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size < 1_000:
        shutil.copy2(raw_mp3, out_path)
    raw_mp3.unlink(missing_ok=True)

    speech_dur = _probe_audio_duration(out_path)
    if speech_dur <= 0.1:
        # Fallback estimate if ffprobe unavailable
        speech_dur = round(max(1.5, len(cleaned.split()) * 0.36), 3)

    if raw_words:
        clamped: list[WordToken] = []
        for idx, tok in enumerate(raw_words):
            s = min(max(0.0, tok.start), max(0.0, speech_dur - 0.08))
            e = min(speech_dur, max(s + 0.06, tok.end))
            if idx + 1 < len(raw_words):
                nxt_s = raw_words[idx + 1].start
                if nxt_s > s + 0.04:
                    e = min(e, nxt_s)
            clamped.append(WordToken(start=round(s, 3), end=round(e, 3), word=tok.word))
        words_tuple = tuple(clamped)
    else:
        words_tuple = _build_weighted_words(cleaned, speech_dur)

    pause = max(0.15, round(float(handoff_pause_sec), 3))
    total_intro = round(speech_dur + pause, 3)

    return NarratorTrack(
        audio_path=out_path,
        speech_duration_sec=speech_dur,
        handoff_pause_sec=pause,
        total_intro_sec=total_intro,
        words=words_tuple,
        voice_persona=resolved_persona,
        voice_id=chosen_voice,
        script=cleaned,
    )
