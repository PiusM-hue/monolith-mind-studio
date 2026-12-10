"""TRANSCRIBE — Millisecond Word-Level Timestamps (YouTube json3) & Sentence-Snapped Endings."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WordToken:
    start: float
    end: float
    word: str


def parse_json3_words(json3_text: str) -> list[WordToken]:
    """Parse YouTube json3 captions into exact millisecond-level WordTokens with punctuation."""
    data: dict[str, Any] = json.loads(json3_text)
    raw_words: list[tuple[float, float, str]] = []

    for ev in data.get("events") or []:
        segs = ev.get("segs") or []
        if not segs:
            continue
        t_start_ms = int(ev.get("tStartMs") or 0)
        d_dur_ms = int(ev.get("dDurationMs") or 0)
        ev_end = (t_start_ms + max(d_dur_ms, 200)) / 1000.0

        # Check if segments carry individual word timing or whole-line chunks
        for s_idx, seg in enumerate(segs):
            txt = str(seg.get("utf8") or "").replace("\n", " ")
            txt = re.sub(r">>\s*", "", txt)
            txt = re.sub(r"\[[^\]]+\]", "", txt)
            txt = re.sub(r"\s+", " ", txt).strip()
            if not txt:
                continue
            off_ms = int(seg.get("tOffsetMs") or 0)
            w_start = (t_start_ms + off_ms) / 1000.0

            # Estimate segment end from next segment offset or event end
            next_start = ev_end
            for nxt in segs[s_idx + 1 :]:
                nxt_txt = str(nxt.get("utf8") or "").strip()
                if nxt_txt:
                    next_start = (t_start_ms + int(nxt.get("tOffsetMs") or off_ms)) / 1000.0
                    break
            seg_end = max(w_start + 0.08, next_start)

            tokens = txt.split()
            if len(tokens) == 1:
                raw_words.append((w_start, seg_end, tokens[0]))
            else:
                # Character-weighted interpolation across multi-word manual subtitle chunks
                total_chars = max(1, sum(len(t) for t in tokens))
                cur_t = w_start
                span = max(0.15, seg_end - w_start)
                for tok in tokens:
                    w_dur = span * (len(tok) / total_chars)
                    raw_words.append((cur_t, cur_t + max(0.06, w_dur), tok))
                    cur_t += w_dur

    # Sort chronologically and clean overlapping end times
    raw_words.sort(key=lambda x: x[0])
    cleaned: list[WordToken] = []
    for idx, (ws, we, wtxt) in enumerate(raw_words):
        if idx + 1 < len(raw_words):
            nxt_s = raw_words[idx + 1][0]
            if nxt_s > ws + 0.04:
                we = min(we, nxt_s)
        we = max(ws + 0.06, min(ws + 1.4, we))
        cleaned.append(WordToken(start=round(ws, 3), end=round(we, 3), word=wtxt))
    return cleaned


def snap_clip_start_to_sentence(all_words: list[WordToken], raw_start_sec: float) -> float:
    """Snap clip start cleanly to the beginning of a sentence (within +/-3s) so it NEVER opens mid-sentence."""
    if not all_words:
        return raw_start_sec
    best_t = raw_start_sec
    best_dist = 999.0
    for idx in range(1, len(all_words)):
        prev = all_words[idx - 1].word.rstrip('"\')')
        cur = all_words[idx]
        if prev.endswith((".", "?", "!")) and (raw_start_sec - 2.5) <= cur.start <= (raw_start_sec + 4.0):
            dist = abs(cur.start - raw_start_sec)
            if dist < best_dist:
                best_dist = dist
                best_t = max(0.0, cur.start)
    return round(best_t, 2)


def slice_words_for_clip(
    all_words: list[WordToken],
    *,
    clip_start_sec: float,
    max_window_sec: float = 68.0,
) -> list[WordToken]:
    """Shift video-level WordTokens into clip-relative timestamps starting at 0.0s."""
    out: list[WordToken] = []
    win_end = clip_start_sec + max_window_sec
    for w in all_words:
        if w.start < clip_start_sec - 0.03:
            continue
        if w.start > win_end:
            break
        rs = max(0.0, w.start - clip_start_sec)
        re_ = max(rs + 0.06, w.end - clip_start_sec)
        out.append(WordToken(start=round(rs, 3), end=round(re_, 3), word=w.word))
    return out


def snap_clip_end_to_sentence(
    words: list[WordToken],
    *,
    target_dur: float,
    max_source_dur: float,
    min_dur: float = 26.0,
    max_dur: float = 58.5,
    outro_beat: float = 0.55,
) -> tuple[float, str, str]:
    """Snap clip duration cleanly to a complete sentence boundary + dramatic outro beat.

    Returns (snapped_duration_sec, opening_line, final_sentence).
    """
    if not words:
        return min(target_dur, max_source_dur), "", ""

    upper_limit = min(max_dur - outro_beat, max_source_dur - 0.25)
    win_lo = max(min_dur, target_dur - 6.0)
    win_hi = min(upper_limit, target_dur + 10.5)

    # 1. Prefer an explicit complete declarative sentence ending (., !) near target_dur,
    #    avoiding 1-2 word backchannel fillers ("Yeah.", "Right.", "Okay.") and unanswered "?" endings!
    filler_words = {"yeah", "yes", "yep", "right", "okay", "ok", "mm", "mhm", "wow", "sure", "true", "exactly", "uh-huh"}
    sentence_ends: list[tuple[float, int]] = []
    for idx, w in enumerate(words):
        stripped = w.word.rstrip('"\')')
        if win_lo <= w.end <= win_hi and stripped.endswith((".", "?", "!")):
            # Reconstruct this candidate's final sentence word count to reject weak 1-2 word fillers
            s_start = idx
            while s_start > 0 and not words[s_start - 1].word.rstrip('"\')').endswith((".", "?", "!")):
                if idx - s_start >= 16:
                    break
                s_start -= 1
            sent_tokens = [re.sub(r"[^a-z'-]", "", tok.word.lower()) for tok in words[s_start : idx + 1]]
            sent_tokens = [t for t in sent_tokens if t]
            is_filler = len(sent_tokens) <= 2 and all(t in filler_words for t in sent_tokens)
            is_question = stripped.endswith("?")
            penalty = (30.0 if is_filler else 0.0) + (12.0 if is_question else 0.0)
            dist = abs(w.end - target_dur) - (0.6 if w.end >= target_dur else 0.0) + penalty
            sentence_ends.append((dist, idx))

    chosen_idx: int | None = None
    if sentence_ends:
        sentence_ends.sort(key=lambda item: item[0])
        chosen_idx = sentence_ends[0][1]
    else:
        # 2. Fallback: pick the largest natural speech pause in the window
        best_gap = 0.0
        for idx in range(len(words) - 1):
            w = words[idx]
            if win_lo <= w.end <= win_hi:
                gap = words[idx + 1].start - w.end
                if gap > best_gap:
                    best_gap = gap
                    chosen_idx = idx
        if chosen_idx is None:
            for idx, w in enumerate(words):
                if w.end <= upper_limit:
                    chosen_idx = idx

    if chosen_idx is None:
        chosen_idx = len(words) - 1

    snapped_end = min(max_source_dur, max(min_dur, words[chosen_idx].end + outro_beat))

    opening_line = " ".join(w.word for w in words[:16])
    sent_start = chosen_idx
    while sent_start > 0:
        prev = words[sent_start - 1].word.rstrip('"\')')
        if prev.endswith((".", "?", "!")):
            break
        if chosen_idx - sent_start >= 24:
            break
        sent_start -= 1
    final_sentence = " ".join(w.word for w in words[sent_start : chosen_idx + 1])

    return round(snapped_end, 2), opening_line, final_sentence


def snap_teaser_to_phrase(
    words: list[WordToken],
    *,
    raw_offset_sec: float,
    raw_dur_sec: float,
    clip_dur: float,
) -> tuple[float, float, list[WordToken], str]:
    """Snap a ~2.5s climax teaser to exact word/phrase boundaries so it NEVER cuts mid-word.

    Returns (teaser_start_in_clip, teaser_dur, shifted_teaser_words_at_0s, teaser_text).
    """
    if not words or clip_dur < 18.0:
        return 0.0, 0.0, [], ""

    safe_min = 6.0
    safe_max = max(safe_min + 2.0, clip_dur - 4.0)
    target_start = max(safe_min, min(safe_max - 2.2, raw_offset_sec))
    target_dur = max(1.9, min(3.2, raw_dur_sec if raw_dur_sec > 0 else 2.5))

    # Prefer starting on a sentence start within +/-3.5s of target_start, else closest word start
    start_idx = 0
    best_score = 999.0
    for idx, w in enumerate(words):
        if not (safe_min <= w.start <= safe_max - 1.8):
            continue
        is_sent_start = idx == 0 or words[idx - 1].word.rstrip('"\')').endswith((".", "?", "!"))
        dist = abs(w.start - target_start) - (1.8 if is_sent_start else 0.0)
        if dist < best_score:
            best_score = dist
            start_idx = idx

    t0 = words[start_idx].start
    end_idx = start_idx
    for idx in range(start_idx, len(words)):
        span = words[idx].end - t0
        if span > 3.35:
            break
        end_idx = idx
        if span >= 1.95 and words[idx].word.rstrip('"\')').endswith((".", "?", "!", ",")):
            break
        if span >= target_dur:
            break

    t1 = words[end_idx].end + 0.14
    dur = round(max(1.8, min(3.4, t1 - t0)), 2)
    shifted = [
        WordToken(
            start=round(max(0.0, w.start - t0), 3),
            end=round(min(dur, max(0.06, w.end - t0)), 3),
            word=w.word,
        )
        for w in words[start_idx : end_idx + 1]
    ]
    text = " ".join(w.word for w in shifted)
    return round(t0, 3), dur, shifted, text

