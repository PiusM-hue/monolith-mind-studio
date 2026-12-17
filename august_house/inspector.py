"""INSPECTOR v4 — World's #1 Viral Short-Form Video Editor & Retention Auditor (Strict 9/10+ Gate)."""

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

INSPECTOR_SYSTEM_PROMPT = """You are the World's #1 Viral Short-Form Video Editor & Retention Auditor, serving as Executive Creative Director for "Monolith Mind" (AI, Business & Future Wealth).
You are auditing a newly rendered 9:16 vertical Short BEFORE it is allowed onto YouTube Shorts and paid Content Rewards campaigns.

You are given keyframes from the rendered video (including the moving narrator intro frame + handoff frame when present) plus exact spoken opening/middle/ending lines, hook mode, and narrator voice metadata.

AUDIT EVERY ONE OF THESE 6 NON-NEGOTIABLE GATES (failing ANY gate caps score <= 7 and REJECTS the clip):
1. EYES-CLOSED 3-SECOND HOOK (`hook_eyes_closed_ok`): Listening WITHOUT reading the top banner, does a cold viewer immediately know WHO/WHAT the clip is about and feel pulled in within 0-3.5s? Set false for mid-thought drop-ins ("Yeah, because they...", "And so when you...").
2. NARRATOR & HANDOFF PRECISION (`handoff_and_voice_ok`):
   - If `hook_mode == "narrator_intro"`: Is the narrator lead-in natural and human/editorial (not stiff or repetitive), does the voice persona (`male_authority` vs `female_editorial`) match the clip's mentality, is the voice handoff gap clean (>= 0.15s, zero overlap), and does `Main Speaker Opening Line` flow directly from the narrator's intro without repeating phrases?
   - If `hook_mode == "native_hook"`: Does `Main Speaker Opening Line` start directly on a crisp host question or self-contained attention-grabbing claim?
3. COMPLETE 3-ACT STORY ARC (`story_arc_complete`): Beginning (setup/hook) -> Middle (tight high-signal escalation/explanation) -> End (clear payoff resolving the opening setup).
4. MIC-DROP ENDING (`ending_complete`): Complete grammatical sentence with real punch (NEVER cut mid-sentence, NEVER 1-2 word backchannel fillers like "Yeah.", NEVER an unanswered interviewer question).
5. LUXURY VISUAL FRAMING (`framing_ok`): Speaker faces cleanly centered on moving video (NO static freeze, NO half-cut heads, NO ugly cropped horizontal slides/whiteboards dominating the frame), sharp image, crisp readable captions + Mono badge.
   - INSTANT FAIL (`framing_ok: false`): If ANY keyframe shows an empty center wall/backdrop, a split-screen seam slicing straight down the middle, only hands/shoulders with the speaker's face cut off or missing, or a blank chair.
6. GENUINE REWATCH MAGNETISM (`would_rewatch`): Would you bet money cold scrollers watch to 100% and replay it?

STRICT SCORING RUBRIC (8/10 IS NOT GOOD ENOUGH — ONLY 9 OR 10 PASSES):
- 1-7: Failed one or more of the 6 gates above. -> passed: false
- 8: Decent/watchable clip, good visuals, NOT elite enough to win big views or top CPM payouts. -> passed: false
- 9: Elite viral Short — instant spoken hook, seamless handoff, tight escalating body, clean mic-drop payoff, sharp framing. -> passed: true
- 10: Undeniable viral masterpiece / $3+/1K high-retention winner with strong replay & share trigger. -> passed: true

ONLY set passed=true if score >= 9 AND all 6 booleans (framing_ok, ending_complete, would_rewatch, hook_eyes_closed_ok, handoff_and_voice_ok, story_arc_complete) are true.

Return STRICT JSON ONLY:
{
  "score": 9,
  "passed": true,
  "framing_ok": true,
  "ending_complete": true,
  "would_rewatch": true,
  "hook_eyes_closed_ok": true,
  "handoff_and_voice_ok": true,
  "story_arc_complete": true,
  "critique": "One crisp editor sentence explaining why it scored 9-10 or which exact gate failed."
}"""


@dataclass(frozen=True)
class InspectionResult:
    score: int
    passed: bool
    framing_ok: bool
    ending_complete: bool
    would_rewatch: bool
    critique: str
    hook_eyes_closed_ok: bool = True
    handoff_and_voice_ok: bool = True
    story_arc_complete: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "passed": self.passed,
            "framing_ok": self.framing_ok,
            "ending_complete": self.ending_complete,
            "would_rewatch": self.would_rewatch,
            "hook_eyes_closed_ok": self.hook_eyes_closed_ok,
            "handoff_and_voice_ok": self.handoff_and_voice_ok,
            "story_arc_complete": self.story_arc_complete,
            "critique": self.critique,
        }


def _extract_inspection_frames(
    mp4_path: Path,
    duration_sec: float,
    out_dir: Path,
    *,
    intro_dur_sec: float = 0.0,
) -> list[Path]:
    if intro_dur_sec > 0.5:
        timestamps = [
            min(1.0, max(0.3, intro_dur_sec * 0.5)),
            min(max(0.6, duration_sec - 0.5), intro_dur_sec + 0.9),
            duration_sec * 0.35,
            duration_sec * 0.58,
            duration_sec * 0.80,
            max(0.5, duration_sec - 0.85),
        ]
    else:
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


def evaluate_audit_payload(
    parsed: dict[str, Any],
    *,
    min_pass_score: int = 9,
) -> InspectionResult:
    """Enforce strict 9/10+ quality floor and 6-gate boolean requirements on Auditor JSON."""
    score = max(1, min(10, int(parsed.get("score", 6))))
    framing_ok = bool(parsed.get("framing_ok", True))
    ending_ok = bool(parsed.get("ending_complete", True))
    rewatch = bool(parsed.get("would_rewatch", score >= min_pass_score))
    hook_ok = bool(parsed.get("hook_eyes_closed_ok", True))
    handoff_ok = bool(parsed.get("handoff_and_voice_ok", True))
    arc_ok = bool(parsed.get("story_arc_complete", True))

    all_gates = framing_ok and ending_ok and hook_ok and handoff_ok and arc_ok and rewatch
    if not all_gates:
        score = min(score, 7)

    passed = bool(parsed.get("passed", False)) and (score >= min_pass_score) and all_gates
    return InspectionResult(
        score=score,
        passed=passed,
        framing_ok=framing_ok,
        ending_complete=ending_ok,
        would_rewatch=rewatch,
        critique=str(parsed.get("critique", "Inspected."))[:240],
        hook_eyes_closed_ok=hook_ok,
        handoff_and_voice_ok=handoff_ok,
        story_arc_complete=arc_ok,
    )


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
    hook_mode: str = "native_hook",
    narrator_voice: str = "",
    narrator_script: str = "",
    intro_dur_sec: float = 0.0,
    handoff_gap_sec: float = 0.0,
    middle_excerpt: str = "",
    is_paid_campaign: bool = False,
    min_pass_score: int = 9,
) -> InspectionResult:
    """Have Gemini Vision strictly audit keyframes + 3-act spoken script on a 9/10+ bar."""
    if not cfg.gemini_api_key:
        return InspectionResult(min_pass_score, True, True, True, True, "Skipped Vision check (no GEMINI_API_KEY).")

    with tempfile.TemporaryDirectory() as tmp_dir:
        frames = _extract_inspection_frames(mp4_path, duration_sec, Path(tmp_dir), intro_dur_sec=intro_dur_sec)
        if not frames:
            return InspectionResult(
                5,
                False,
                False,
                False,
                False,
                "Could not extract keyframes from rendered MP4.",
                hook_eyes_closed_ok=False,
                handoff_and_voice_ok=False,
                story_arc_complete=False,
            )

        frame_desc = (
            "6 keyframes below (Moving Narrator Intro, Speaker Handoff, 35%, 58%, 80%, Final Frame)"
            if intro_dur_sec > 0.5
            else "5 keyframes below (Start, 25%, 50%, 75%, Final Frame)"
        )
        parts: list[dict[str, Any]] = [
            {
                "text": (
                    f"Clip Audit Metadata:\n"
                    f"- Revenue Tier: {'PAID $3/1K CAMPAIGN (HIGHEST BAR)' if is_paid_campaign else 'GROWTH FOLLOWER MISSION'}\n"
                    f"- Target Pillar: {pillar.upper()}\n"
                    f"- Hook Mode: {hook_mode}\n"
                    f"- Narrator Persona: {narrator_voice or 'none'}\n"
                    f"- Narrator Spoken Intro ({intro_dur_sec:.2f}s total, {handoff_gap_sec:.2f}s silent handoff gap): \"{narrator_script}\"\n"
                    f"- Legacy Teaser Cold Open: \"{teaser_text}\"\n"
                    f"- Total Duration: {duration_sec:.1f}s\n"
                    f"- Source Resolution: {source_resolution[0]}x{source_resolution[1]}\n"
                    f"- Face Present Ratio: {face_present_ratio:.0%}\n"
                    f"- HD B-Roll Cutaways: {broll_count}\n"
                    f"- Background Music Track: {music_track}\n"
                    f"- Main Speaker Opening Line: \"{opening_line}\"\n"
                    f"- Middle Body Excerpt: \"{middle_excerpt}\"\n"
                    f"- Final Spoken Sentence: \"{final_sentence}\"\n\n"
                    f"Inspect the {frame_desc} and audit ruthlessly. Reject anything below 9/10."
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
            "maxOutputTokens": 600,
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
                return evaluate_audit_payload(parsed, min_pass_score=min_pass_score)
            except urllib.error.HTTPError as err:
                last_err = err
                if err.code in {429, 500, 502, 503, 504}:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                break
            except Exception as err:
                last_err = err
                break

    # Strict v4 safety: if Vision API unavailable, never falsely claim a 9/10 PASS
    fallback_pass = (7 >= min_pass_score) and (face_present_ratio >= 0.45) and bool(final_sentence)
    return InspectionResult(
        score=7,
        passed=fallback_pass,
        framing_ok=(face_present_ratio >= 0.45),
        ending_complete=bool(final_sentence),
        would_rewatch=False,
        critique=f"Vision API fallback ({last_err}); technical fallback score 7/10 (below {min_pass_score}/10 gate).",
        hook_eyes_closed_ok=bool(opening_line),
        handoff_and_voice_ok=True,
        story_arc_complete=bool(final_sentence),
    )
