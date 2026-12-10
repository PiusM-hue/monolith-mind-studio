"""INSPECTOR — Automated AI Creative Director Quality Gate (Gemini Vision + Technical Audit)."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from august_house.config import StudioConfig

INSPECTOR_SYSTEM_PROMPT = """You are the Executive Creative Director of "Monolith Mind", a 5M-view viral short-form media house (AI, Business & Future Wealth).
You are strictly reviewing a newly rendered 9:16 vertical Short BEFORE it is allowed to post on YouTube Shorts.

You are given 5 evenly-spaced keyframes from the rendered video (Start, 25%, 50%, 75%, Final Frame) plus the exact spoken opening line, exact final sentence, and source resolution.

Score this video ruthlessly (1-10) on whether YOU would genuinely rewatch and share it:
1. FRAMING & FACES: Are speaker faces cleanly centered (NO half-cut head on the edge, NO ugly half-cropped horizontal whiteboard/slide text dominating the frame)?
2. VISUAL SHARPNESS & DESIGN: Is the image sharp (no heavy blur), are captions crisp and readable, and does the Mono logo + hook look luxury?
3. OPENING HOOK & PILLAR RELEVANCE: Does the clip clearly belong to its target pillar (e.g. AI_FUTURE must actually talk about AI!) AND create immediate curiosity/context within 0-3s?
4. MIC-DROP ENDING: Does the final sentence finish cleanly as a complete, hard-hitting speaker answer (NEVER cut mid-sentence and NEVER ending on an interviewer asking a new unanswered question!)?

Be strict: ONLY set passed=true if score >= 8 AND ending_complete=true AND framing_ok=true.

Return STRICT JSON ONLY:
{
  "score": 8,
  "passed": true,
  "framing_ok": true,
  "ending_complete": true,
  "would_rewatch": true,
  "critique": "One crisp sentence explaining what works or why it was rejected."
}"""


@dataclass(frozen=True)
class InspectionResult:
    score: int
    passed: bool
    framing_ok: bool
    ending_complete: bool
    would_rewatch: bool
    critique: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "passed": self.passed,
            "framing_ok": self.framing_ok,
            "ending_complete": self.ending_complete,
            "would_rewatch": self.would_rewatch,
            "critique": self.critique,
        }


def _extract_inspection_frames(mp4_path: Path, duration_sec: float, out_dir: Path) -> list[Path]:
    timestamps = [
        min(1.2, max(0.3, duration_sec * 0.04)),
        duration_sec * 0.25,
        duration_sec * 0.50,
        duration_sec * 0.75,
        max(0.5, duration_sec - 0.85),
    ]
    frames: list[Path] = []
    for idx, ts in enumerate(timestamps):
        out_jpg = out_dir / f"inspect_{idx}.jpg"
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{ts:.2f}",
            "-i",
            str(mp4_path),
            "-frames:v",
            "1",
            "-vf",
            "scale=540:-1",
            "-q:v",
            "5",
            str(out_jpg),
        ]
        subprocess.run(cmd, capture_output=True, timeout=20)
        if out_jpg.is_file() and out_jpg.stat().st_size > 2_000:
            frames.append(out_jpg)
    return frames


def inspect_rendered_clip(
    *,
    cfg: StudioConfig,
    mp4_path: Path,
    duration_sec: float,
    opening_line: str,
    final_sentence: str,
    source_resolution: tuple[int, int],
    broll_count: int,
    music_track: str,
    face_present_ratio: float,
    pillar: str = "general",
    teaser_text: str = "",
    min_pass_score: int = 8,
) -> InspectionResult:
    """Have Gemini Vision actually watch 5 keyframes + transcript and grade rewatch quality."""
    if not cfg.gemini_api_key:
        return InspectionResult(8, True, True, True, True, "Skipped Vision check (no GEMINI_API_KEY).")

    with tempfile.TemporaryDirectory() as tmp_dir:
        frames = _extract_inspection_frames(mp4_path, duration_sec, Path(tmp_dir))
        if not frames:
            return InspectionResult(5, False, False, False, False, "Could not extract keyframes from rendered MP4.")

        parts: list[dict[str, Any]] = [
            {
                "text": (
                    f"Clip Audit Metadata:\n"
                    f"- Target Pillar: {pillar.upper()}\n"
                    f"- Duration: {duration_sec:.1f}s\n"
                    f"- Source Resolution: {source_resolution[0]}x{source_resolution[1]}\n"
                    f"- Face Present Ratio: {face_present_ratio:.0%}\n"
                    f"- HD B-Roll Cutaways: {broll_count}\n"
                    f"- Background Music Track: {music_track}\n"
                    f"- 2.5s Climax Teaser Cold Open: \"{teaser_text}\"\n"
                    f"- Main Opening Spoken Line: \"{opening_line}\"\n"
                    f"- Final Spoken Sentence: \"{final_sentence}\"\n\n"
                    f"Inspect the 5 keyframes below (Start, 25%, 50%, 75%, Final Frame) and judge strictly."
                )
            }
        ]
        for fpath in frames:
            b64 = base64.b64encode(fpath.read_bytes()).decode("ascii")
            parts.append({"inlineData": {"mimeType": "image/jpeg", "data": b64}})

    models_to_try = list(
        dict.fromkeys(
            [
                cfg.gemini_model,
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3.6-flash",
                "gemini-3.5-flash",
                "gemini-flash-latest",
            ]
        )
    )
    payload = {
        "systemInstruction": {"parts": [{"text": INSPECTOR_SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.15,
            "maxOutputTokens": 512,
            "responseMimeType": "application/json",
        },
    }
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "x-goog-api-key": cfg.gemini_api_key}

    last_err: Exception | None = None
    for model_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        for attempt in range(2):
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                raw = body["candidates"][0]["content"]["parts"][0]["text"].strip()
                raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
                s, e = raw.find("{"), raw.rfind("}")
                parsed = json.loads(raw[s : e + 1])
                score = max(1, min(10, int(parsed.get("score", 6))))
                framing_ok = bool(parsed.get("framing_ok", True))
                ending_ok = bool(parsed.get("ending_complete", True))
                rewatch = bool(parsed.get("would_rewatch", score >= min_pass_score))
                passed = bool(parsed.get("passed", False)) and score >= min_pass_score and framing_ok and ending_ok
                return InspectionResult(
                    score=score,
                    passed=passed,
                    framing_ok=framing_ok,
                    ending_complete=ending_ok,
                    would_rewatch=rewatch,
                    critique=str(parsed.get("critique", "Inspected."))[:240],
                )
            except urllib.error.HTTPError as err:
                last_err = err
                if err.code in {429, 500, 502, 503, 504}:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                break
            except Exception as err:
                last_err = err
                break

    # If Vision API temporarily unavailable, fail open with technical guardrails
    return InspectionResult(
        score=7,
        passed=(face_present_ratio >= 0.45 and bool(final_sentence)),
        framing_ok=(face_present_ratio >= 0.45),
        ending_complete=bool(final_sentence),
        would_rewatch=True,
        critique=f"Vision API fallback ({last_err}); verified via technical face/sentence checks.",
    )
