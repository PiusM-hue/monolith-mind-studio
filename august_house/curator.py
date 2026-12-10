"""CURATOR v2 — Gemini Cinema Producer (Hooks, Power Words, Mood Music, B-Roll Cues & Rewatch Loops)."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any

from august_house.config import StudioConfig
from august_house.scout import SourceVideo, TranscriptSegment

VALID_MOODS = ("dark_tension", "future_tech", "modern_pulse", "executive_piano")


@dataclass(frozen=True)
class BRollCue:
    offset_sec: float   # seconds into the clip (e.g. 12.0)
    duration_sec: float  # 2.0 - 3.0s
    query: str          # concise Pexels portrait search phrase


@dataclass(frozen=True)
class ViralClipPlan:
    index: int
    start_sec: float
    end_sec: float
    viral_score: int
    hook_banner: str
    youtube_title: str
    tiktok_caption: str
    facebook_caption: str
    hashtags: tuple[str, ...]
    why_viral: str
    mood: str = "dark_tension"
    power_words_gold: tuple[str, ...] = ()
    power_words_green: tuple[str, ...] = ()
    power_words_red: tuple[str, ...] = ()
    broll_cues: tuple[BRollCue, ...] = ()
    end_cta: str = "READ THAT AGAIN."
    speaker_context: str = ""
    teaser_offset_sec: float = 0.0
    teaser_duration_sec: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


CURATOR_SYSTEM_PROMPT = """You are the Executive Viral Producer for "Monolith Mind", a Dark Luxury Executive media studio covering AI, Business & Future Wealth.

Read the timestamped podcast/interview transcript and select the TOP non-overlapping moments for YouTube Shorts, TikTok, and Facebook Reels.

STRICT VIRAL CINEMA RULES FOR EVERY CLIP:
1. Length MUST be strictly between {min_sec} and {max_sec} seconds.
2. PILLAR RELEVANCE ({pillar_rule}): Every selected clip MUST directly match this pillar's topic. Never pick off-topic small talk, food banter, or unrelated politics.
3. STANDALONE HOOK (0-2.5s): NEVER start mid-thought or with unresolved pronouns ("And they said...", "So that's why..."). Start on a bold confession, contrarian claim, surprising number, or a crisp 3s host question answered IMMEDIATELY.
4. MIC-DROP ENDING: MUST end cleanly on the speaker's COMPLETE, hard-hitting punchline answer that pays off the hook. NEVER end on an interviewer asking a new unanswered question ("Do you have some wisdom...?" -> FORBIDDEN!).
5. CLEAN FRAMING PREFERENCE: Strongly prefer clean talking-head / storytelling / podcast conversation moments over horizontal whiteboard drawing or slide walkthroughs.
6. `speaker_context`: 3 to 6 crisp ALL-CAPS words establishing WHO has authority & WHAT topic in 0.3s (e.g. "NVIDIA CEO ON AI'S FUTURE", "ALEX HORMOZI ON WEALTH", "STANFORD SCIENTIST ON LUCK").
7. `hook_banner`: 4 to 7 punchy ALL-CAPS words MAX (short enough to fit cleanly on 2 centered lines!).
8. `teaser_offset_sec` & `teaser_duration_sec`: Pick the SINGLE juiciest 2.2-3.0s climax/shocking sentence INSIDE the clip (between offset 10s and clip_length-6s) to splice as a 2.5s flash-forward cold open at 0:00!
9. `mood`: Choose the best instrumental mood bed from: "dark_tension" | "future_tech" | "modern_pulse" | "executive_piano". Use DIFFERENT moods across clips!
10. SMART POWER WORDS (words that ACTUALLY appear in that clip's transcript — NEVER stop-words like THE, IS, A, THAT, AND):
   - `power_words_green`: 2-5 money/wealth/growth words (e.g. ["MILLIONS", "WEALTH", "PROFIT", "RICH"])
   - `power_words_red`: 2-4 pain/warning/mistake words (e.g. ["BROKE", "MISTAKE", "FAIL", "TRAP"])
   - `power_words_gold`: 3-6 core power nouns/verbs (e.g. ["VEHICLE", "LEVERAGE", "SYSTEM", "AI"])
11. `broll_cues`: 2 or 3 contextual 2.5-second vertical stock cutaway moments (between offset 7s and clip_length-6s, spaced >= 10s apart) using simple visual 2-3 word Pixabay search queries.
12. `end_cta`: 2 to 4 crisp ALL-CAPS words shown in the final 2.2s to trigger saves/replays (e.g. "READ THAT AGAIN.", "SAVE THIS FOR 2027.", "SEND TO A BUILDER.").

Return STRICT JSON matching:
{{
  "clips": [
    {{
      "start_sec": 120.5,
      "end_sec": 168.0,
      "viral_score": 94,
      "speaker_context": "ALEX HORMOZI ON WEALTH",
      "hook_banner": "WHY HARD WORK ALONE FAILS",
      "teaser_offset_sec": 26.0,
      "teaser_duration_sec": 2.6,
      "mood": "dark_tension",
      "power_words_green": ["MILLIONS", "WEALTH", "RICH"],
      "power_words_red": ["BROKE", "WRONG", "FAIL"],
      "power_words_gold": ["VEHICLE", "BUSINESS", "LEVERAGE"],
      "broll_cues": [
        {{"offset_sec": 11.0, "duration_sec": 2.5, "query": "luxury city night"}},
        {{"offset_sec": 27.0, "duration_sec": 2.5, "query": "modern office dark"}}
      ],
      "end_cta": "READ THAT AGAIN.",
      "youtube_title": "Why Working Harder Won't Make You Rich",
      "tiktok_caption": "Most people work hard in the wrong vehicle. Do you agree?",
      "facebook_caption": "This 47-second breakdown changes how you look at effort vs leverage.",
      "hashtags": ["AI", "Business", "Wealth", "Mindset"],
      "why_viral": "Contrarian wealth hook with punchline ending."
    }}
  ]
}}
Output ONLY valid JSON."""


def format_transcript_for_llm(segments: list[TranscriptSegment], max_chars: int = 26000) -> str:
    lines: list[str] = []
    total = 0
    for seg in segments:
        mins = int(seg.start // 60)
        secs = int(seg.start % 60)
        line = f"[{mins:02d}:{secs:02d} | {seg.start:.1f}s] {seg.text}"
        if total + len(line) + 1 > max_chars:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def _call_gemini_json(cfg: StudioConfig, system_prompt: str, user_prompt: str) -> dict[str, Any]:
    if not cfg.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is missing in .env")
    models_to_try = list(
        dict.fromkeys(
            [
                cfg.gemini_model,
                "gemini-3.1-flash-lite",
                "gemini-3.6-flash",
                "gemini-3.7-flash",
                "gemini-3.5-flash",
                "gemini-flash-latest",
                "gemma-4-31b-it",
            ]
        )
    )
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 3072,
            "responseMimeType": "application/json",
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": cfg.gemini_api_key,
    }
    data = json.dumps(payload).encode("utf-8")

    last_err: Exception | None = None
    for round_idx in range(2):
        if round_idx > 0:
            time.sleep(10.0)
        for model_name in models_to_try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            for attempt in range(2):
                req = urllib.request.Request(url, data=data, headers=headers, method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=120) as resp:
                        body = json.loads(resp.read().decode("utf-8"))
                    raw_text = body["candidates"][0]["content"]["parts"][0]["text"]
                    return _extract_json(raw_text)
                except urllib.error.HTTPError as err:
                    err_body = err.read().decode("utf-8", errors="replace")
                    last_err = RuntimeError(f"Gemini ({model_name}) HTTP {err.code}: {err_body[:300]}")
                    if err.code in {429, 500, 502, 503, 504}:
                        time.sleep(2.5 * (attempt + 1))
                        continue
                    break
                except Exception as err:
                    last_err = err
                    if attempt == 0:
                        time.sleep(2.0)
                        continue
                    break
    assert last_err is not None
    raise last_err


def _extract_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    s, e = text.find("{"), text.rfind("}")
    if s == -1 or e == -1 or e <= s:
        raise ValueError(f"Invalid JSON from Gemini: {raw[:200]}")
    return json.loads(text[s : e + 1])


def _clean_word_tuple(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    out = []
    for w in raw:
        cleaned = re.sub(r"[^A-Za-z0-9$%'-]", "", str(w).strip().upper())
        if len(cleaned) >= 2:
            out.append(cleaned)
    return tuple(dict.fromkeys(out))


def sanitize_clip_plans(
    raw_clips: list[dict[str, Any]],
    *,
    video_duration: int,
    min_sec: int,
    max_sec: int,
    max_clips: int,
) -> list[ViralClipPlan]:
    """Validate durations, clamp bounds, remove overlaps, rotate moods, and sanitize cues."""
    cleaned: list[ViralClipPlan] = []
    used_ranges: list[tuple[float, float]] = []
    used_moods: set[str] = set()

    sorted_raw = sorted(raw_clips, key=lambda c: int(c.get("viral_score", 0)), reverse=True)
    for item in sorted_raw:
        if len(cleaned) >= max_clips:
            break
        start = max(0.0, float(item.get("start_sec", 0.0)))
        end = float(item.get("end_sec", 0.0))
        if video_duration > 0:
            end = min(float(video_duration), end)
        dur = end - start
        if dur < min_sec - 5:
            continue
        if dur > max_sec:
            end = start + max_sec
            dur = max_sec
        if any(not (end <= u_start or start >= u_end) for u_start, u_end in used_ranges):
            continue

        tags = tuple(
            re.sub(r"[^A-Za-z0-9_]", "", str(t))
            for t in (item.get("hashtags") or ["AI", "Business", "Wealth"])
            if str(t).strip()
        )[:6]

        mood = str(item.get("mood", "dark_tension")).strip().lower()
        if mood not in VALID_MOODS or mood in used_moods:
            # Rotate automatically so back-to-back clips never repeat the same track
            mood = next((m for m in VALID_MOODS if m not in used_moods), VALID_MOODS[len(cleaned) % len(VALID_MOODS)])
        used_moods.add(mood)

        cues: list[BRollCue] = []
        last_cue_end = 5.0
        for raw_cue in sorted(
            (c for c in (item.get("broll_cues") or []) if isinstance(c, dict)),
            key=lambda c: float(c.get("offset_sec", 0.0)),
        ):
            if len(cues) >= 3:
                break
            off = float(raw_cue.get("offset_sec", 0.0))
            if start > 0 and start <= off <= end:
                off = off - start
            cdur = max(2.0, min(3.0, float(raw_cue.get("duration_sec", 2.5))))
            q = str(raw_cue.get("query", "")).strip()[:50]
            if q and off >= last_cue_end + 5.0 and (off + cdur) <= (dur - 4.0):
                cues.append(BRollCue(offset_sec=round(off, 1), duration_sec=round(cdur, 1), query=q))
                last_cue_end = off + cdur

        # Guarantee at least 2 dynamic 2.5s HD B-roll cutaways per clip so pacing never goes static
        fallback_queries = (
            "luxury city skyline night",
            "modern office laptop",
            "stock market chart",
            "business skyscraper",
            "futuristic technology",
            "counting money",
        )
        if len(cues) < 2 and dur >= 28.0:
            base_idx = len(cleaned) * 2
            candidate_offsets = [round(dur * 0.34, 1), round(dur * 0.68, 1)]
            for idx_off, target_off in enumerate(candidate_offsets):
                if len(cues) >= 2:
                    break
                if any(abs(target_off - existing.offset_sec) < 7.0 for existing in cues):
                    continue
                if 8.0 <= target_off <= (dur - 5.5):
                    q_fb = fallback_queries[(base_idx + idx_off) % len(fallback_queries)]
                    cues.append(BRollCue(offset_sec=target_off, duration_sec=2.5, query=q_fb))
            cues.sort(key=lambda c: c.offset_sec)

        raw_toff = float(item.get("teaser_offset_sec", 0.0) or 0.0)
        if start > 0 and start <= raw_toff <= end:
            raw_toff = raw_toff - start
        raw_tdur = float(item.get("teaser_duration_sec", 2.5) or 2.5)
        if not (6.0 <= raw_toff <= max(6.5, dur - 5.0)):
            raw_toff = round(dur * 0.45, 1)
        raw_tdur = round(max(2.0, min(3.2, raw_tdur)), 2)

        cleaned.append(
            ViralClipPlan(
                index=len(cleaned) + 1,
                start_sec=round(start, 2),
                end_sec=round(end, 2),
                viral_score=max(1, min(100, int(item.get("viral_score", 75)))),
                hook_banner=str(item.get("hook_banner", "INSIGHT OF THE DAY")).strip().upper()[:48],
                youtube_title=str(item.get("youtube_title", "High-Signal Business Insight")).strip()[:95],
                tiktok_caption=str(item.get("tiktok_caption", "What do you think?")).strip()[:280],
                facebook_caption=str(item.get("facebook_caption", "Watch this breakdown.")).strip()[:400],
                hashtags=tags or ("AI", "Business", "Wealth"),
                why_viral=str(item.get("why_viral", "Strong hook")).strip()[:200],
                mood=mood,
                power_words_gold=_clean_word_tuple(item.get("power_words_gold")),
                power_words_green=_clean_word_tuple(item.get("power_words_green")),
                power_words_red=_clean_word_tuple(item.get("power_words_red")),
                broll_cues=tuple(cues),
                end_cta=str(item.get("end_cta", "READ THAT AGAIN.")).strip().upper()[:30] or "READ THAT AGAIN.",
                speaker_context=str(item.get("speaker_context", "")).strip().upper()[:42],
                teaser_offset_sec=round(raw_toff, 2),
                teaser_duration_sec=raw_tdur,
            )
        )
        used_ranges.append((start, end))

    return cleaned


PILLAR_RULES = {
    "ai_future": "AI & FUTURE TECH — MUST specifically discuss artificial intelligence, AI agents, LLMs, robotics, or how AI reshapes jobs/wealth (NO off-topic politics/travel).",
    "business_scale": "BUSINESS & SCALE — MUST deliver actionable high-leverage business, revenue, moat, or scaling insights.",
    "wealth_mindset": "WEALTH & MINDSET — MUST deliver sharp psychology, opportunity, discipline, or wealth-building frameworks.",
}


def curate_viral_clips(
    cfg: StudioConfig,
    video: SourceVideo,
    segments: list[TranscriptSegment],
) -> list[ViralClipPlan]:
    pillar_rule = PILLAR_RULES.get(
        getattr(video, "pillar", "general"),
        "AI, BUSINESS & FUTURE WEALTH — high-signal insight for ambitious builders.",
    )
    system_prompt = CURATOR_SYSTEM_PROMPT.format(
        min_sec=cfg.min_clip_seconds,
        max_sec=cfg.max_clip_seconds,
        pillar_rule=pillar_rule,
    )
    transcript_block = format_transcript_for_llm(segments)
    request_count = cfg.clips_per_day + 2
    user_prompt = (
        f"Source Video: {video.title}\n"
        f"Channel: {video.channel}\n"
        f"Duration: {video.duration_sec}s\n"
        f"Select {request_count} strong non-overlapping candidate clips "
        f"({cfg.min_clip_seconds}-{cfg.max_clip_seconds}s each) so we can publish the top {cfg.clips_per_day}.\n\n"
        f"TRANSCRIPT:\n{transcript_block}"
    )
    parsed = _call_gemini_json(cfg, system_prompt, user_prompt)
    raw_clips = parsed.get("clips") or []
    plans = sanitize_clip_plans(
        raw_clips,
        video_duration=video.duration_sec,
        min_sec=cfg.min_clip_seconds,
        max_sec=cfg.max_clip_seconds,
        max_clips=cfg.clips_per_day,
    )
    if not plans:
        raise RuntimeError(f"Gemini returned 0 valid clips matching {cfg.min_clip_seconds}-{cfg.max_clip_seconds}s.")
    return plans
