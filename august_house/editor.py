"""EDITOR v3 — 4K Supersampled Dark Luxury Cinema Engine (Face-Tracking, Whisper Word-Sync, Real Music + Sidechain Ducking)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from august_house.config import StudioConfig
from august_house.curator import BRollCue, ViralClipPlan
from august_house.narrator import NarratorTrack
from august_house.reframe import ReframePlan
from august_house.scout import TranscriptSegment
from august_house.transcribe import WordToken

STOP_WORDS = {
    "THE", "A", "AN", "AND", "OR", "BUT", "IF", "IN", "ON", "AT", "TO", "FOR",
    "OF", "WITH", "BY", "FROM", "IS", "ARE", "WAS", "WERE", "BE", "BEEN", "THAT",
    "THIS", "IT", "ITS", "YOU", "YOUR", "THEY", "THEIR", "WE", "OUR", "I", "SO",
    "AS", "JUST", "LIKE", "ABOUT", "INTO", "THAN", "THEN", "NOT", "NO", "DO",
}
AUTO_GREEN_WORDS = {
    "MONEY", "MILLION", "MILLIONS", "BILLION", "BILLIONS", "RICH", "WEALTH", "WEALTHY",
    "PROFIT", "PROFITS", "CASH", "INCOME", "REVENUE", "SCALE", "GROW", "GROWTH", "WIN",
}
AUTO_RED_WORDS = {
    "BROKE", "POOR", "FAIL", "FAILED", "MISTAKE", "MISTAKES", "WRONG", "TRAP",
    "DESTROYS", "DESTROY", "LOSE", "LOSING", "NEVER", "STOP", "DEAD", "RISK",
}


def _fmt_ass_time(seconds: float) -> str:
    s = max(0.0, seconds)
    hrs = int(s // 3600)
    mins = int((s % 3600) // 60)
    secs = s % 60.0
    return f"{hrs}:{mins:02d}:{secs:05.2f}"


def _escape_ass(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")


def wrap_hook_banner(text: str, max_chars_per_line: int = 20) -> str:
    """Wrap Top Hook Banner cleanly onto at most 2 centered lines so it NEVER clips screen edges."""
    words = text.strip().upper().split()
    if not words:
        return "EXECUTIVE INSIGHT"
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        trial = " ".join(cur + [w])
        if cur and len(trial) > max_chars_per_line and len(lines) == 0:
            lines.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return r"\N".join(lines[:2])


def _semantic_color(word: str, clip: ViralClipPlan, *, is_active: bool = False) -> str:
    """Return ASS BGR color code for a word (Green=wealth, Red=warning, Gold=active/power)."""
    clean = re.sub(r"[^A-Za-z0-9$%'-]", "", word.upper())
    if clean and clean not in STOP_WORDS:
        if clean in clip.power_words_green or clean in AUTO_GREEN_WORDS or "$" in clean or "%" in clean:
            return "&H0076E600&"  # Emerald Green
        if clean in clip.power_words_red or clean in AUTO_RED_WORDS:
            return "&H00303BFF&"  # Crimson Red
        if clean in clip.power_words_gold or any(ch.isdigit() for ch in clean):
            return "&H0000D7FF&"  # Luxury Gold
    if is_active:
        return "&H0000D7FF&"  # Active spoken word highlights in Luxury Gold
    return "&H00FFFFFF&"


def _colorize_word(word: str, clip: ViralClipPlan) -> str:
    escaped = _escape_ass(word.upper())
    col = _semantic_color(word, clip, is_active=False)
    if col == "&H00FFFFFF&":
        return escaped
    return f"{{\\c{col}}}{escaped}{{\\c&H00FFFFFF&}}"


def _group_whisper_words(words: list[WordToken], max_words: int = 3, max_chars: int = 17) -> list[list[WordToken]]:
    groups: list[list[WordToken]] = []
    cur: list[WordToken] = []
    for tok in words:
        trial_len = sum(len(x.word) for x in cur) + len(cur) + len(tok.word)
        pause_break = bool(cur and (tok.start - cur[-1].end) > 0.45)
        punct_break = bool(cur and cur[-1].word.rstrip('"\')').endswith((".", "?", "!")))
        if cur and (len(cur) >= max_words or trial_len > max_chars or pause_break or punct_break):
            groups.append(cur)
            cur = [tok]
        else:
            cur.append(tok)
    if cur:
        groups.append(cur)
    return groups


def build_ass_subtitles(
    *,
    segments: list[TranscriptSegment],
    clip: ViralClipPlan,
    whisper_words: list[WordToken] | None = None,
    teaser_words: list[WordToken] | None = None,
    teaser_dur: float = 0.0,
    narrator_words: list[WordToken] | None = None,
    narrator_speech_dur: float = 0.0,
    narrator_intro_dur: float = 0.0,
    clip_duration: float | None = None,
    watermark_text: str = "",
    width: int = 1080,
    height: int = 1920,
    burn_watermark: bool = False,
) -> str:
    """Build v4 Cinema ASS captions: 2-tier authority card, narrator/native intro karaoke, speaker karaoke & rewatch CTA."""
    main_dur = max(1.0, clip_duration if clip_duration is not None else (clip.end_sec - clip.start_sec))
    has_narrator_intro = narrator_intro_dur > 0.2
    t_shift = max(0.0, narrator_intro_dur if has_narrator_intro else teaser_dur)
    total_dur = main_dur + t_shift

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Impact,86,&H00FFFFFF,&H0000D7FF,&H00000000,&H95000000,-1,0,0,0,100,100,1,0,1,7,4,2,80,80,440,1
Style: SpeakerTag,Arial,32,&H0000D7FF,&H00FFFFFF,&H000D0D12,&HC80D0D12,-1,0,0,0,100,100,2,0,3,10,0,8,90,90,235,1
Style: HookBanner,Arial,48,&H000D0D12,&H0000D7FF,&H0000D7FF,&H0000D7FF,-1,0,0,0,100,100,1,0,3,14,0,8,90,90,298,1
Style: EndCTA,Arial,46,&H0000D7FF,&H00FFFFFF,&H00000000,&HB8000000,-1,0,0,0,100,100,3,0,3,12,0,2,100,100,610,1
Style: Watermark,Arial,32,&H88FFFFFF,&H88FFFFFF,&HAA000000,&H00000000,-1,0,0,0,100,100,3,0,1,2,0,9,60,60,135,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []

    if burn_watermark and watermark_text:
        events.append(
            f"Dialogue: 1,0:00:00.00,{_fmt_ass_time(total_dur)},Watermark,,0,0,0,,{_escape_ass(watermark_text)}"
        )

    # 1. 2-Tier Authority + Hook Card (stays cleanly through intro + opening)
    banner_end = min(t_shift + (3.2 if has_narrator_intro else 3.8), total_dur)
    if clip.speaker_context:
        events.append(
            f"Dialogue: 2,0:00:00.00,{_fmt_ass_time(banner_end)},SpeakerTag,,0,0,0,,"
            f"{{\\fad(100,240)}}{_escape_ass(clip.speaker_context.upper())}"
        )
    wrapped_banner = wrap_hook_banner(clip.hook_banner, max_chars_per_line=20)
    events.append(
        f"Dialogue: 2,0:00:00.00,{_fmt_ass_time(banner_end)},HookBanner,,0,0,0,,"
        f"{{\\fad(100,240)}}{wrapped_banner}"
    )

    # 2. Micro-Rewatch / Save Prompt (last 2.2s landing cleanly on the final punchline)
    if clip.end_cta and total_dur >= 6.0:
        cta_start = max(0.0, total_dur - 2.2)
        events.append(
            f"Dialogue: 2,{_fmt_ass_time(cta_start)},{_fmt_ass_time(total_dur)},EndCTA,,0,0,0,,"
            f"{{\\fad(160,120)}}{_escape_ass(clip.end_cta.upper())}"
        )

    def _emit_karaoke(word_list: list[WordToken], offset_s: float, max_end_s: float) -> None:
        groups = _group_whisper_words(word_list)
        for g_idx, grp in enumerate(groups):
            next_grp_start = (groups[g_idx + 1][0].start + offset_s) if g_idx + 1 < len(groups) else max_end_s
            for active_i, tok in enumerate(grp):
                w_start = max(0.0, tok.start + offset_s)
                if active_i + 1 < len(grp):
                    w_end = min(max_end_s, max(w_start + 0.05, grp[active_i + 1].start + offset_s))
                else:
                    w_end = min(max_end_s, next_grp_start, max(w_start + 0.10, tok.end + offset_s + 0.04))
                if w_end <= w_start + 0.03:
                    continue

                rendered_tokens: list[str] = []
                for j, item in enumerate(grp):
                    esc = _escape_ass(item.word.upper())
                    if j == active_i:
                        col = _semantic_color(item.word, clip, is_active=True)
                        rendered_tokens.append(f"{{\\c{col}\\fscx108\\fscy108}}{esc}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}")
                    else:
                        col = _semantic_color(item.word, clip, is_active=False)
                        if col != "&H00FFFFFF&":
                            rendered_tokens.append(f"{{\\c{col}}}{esc}{{\\c&H00FFFFFF&}}")
                        else:
                            rendered_tokens.append(esc)
                line_text = " ".join(rendered_tokens)
                pop = r"{\fscx96\fscy96\t(0,55,\fscx100\fscy100)}" if active_i == 0 else ""
                events.append(
                    f"Dialogue: 3,{_fmt_ass_time(w_start)},{_fmt_ass_time(w_end)},Caption,,0,0,0,,{pop}{line_text}"
                )

    # 3a. Narrator Intro OR Climax Teaser Karaoke Captions (strictly inside [0.0, speech_dur] leaving breath gap clear!)
    if has_narrator_intro and narrator_words:
        narr_speech_cap = min(t_shift, max(0.3, narrator_speech_dur if narrator_speech_dur > 0.2 else t_shift))
        _emit_karaoke(narrator_words, 0.0, narr_speech_cap)
    elif teaser_words and t_shift > 0.2:
        _emit_karaoke(teaser_words, 0.0, t_shift)

    # 3b. Main Clip Millisecond Word-Synced Karaoke Captions (t_shift .. total_dur)
    usable_words = [w for w in (whisper_words or []) if w.start < main_dur - 0.05]
    if usable_words:
        _emit_karaoke(usable_words, t_shift, total_dur)
    else:
        clip_segs = [seg for seg in segments if seg.end > clip.start_sec and seg.start < clip.end_sec]
        for seg in clip_segs:
            rel_start = max(0.0, seg.start - clip.start_sec) + t_shift
            rel_end = min(total_dur, (seg.end - clip.start_sec) + t_shift)
            if rel_end - rel_start < 0.14:
                continue
            words = seg.text.split()
            if not words:
                continue
            chunks = [words[j : j + 3] for j in range(0, len(words), 3)]
            step = (rel_end - rel_start) / len(chunks)
            for idx, chunk in enumerate(chunks):
                c_start = rel_start + idx * step
                c_end = min(total_dur, c_start + step)
                colored = " ".join(_colorize_word(w, clip) for w in chunk)
                pop_anim = r"{\fscx92\fscy92\t(0,65,\fscx106\fscy106)\t(65,130,\fscx100\fscy100)}"
                events.append(
                    f"Dialogue: 3,{_fmt_ass_time(c_start)},{_fmt_ass_time(c_end)},Caption,,0,0,0,,{pop_anim}{colored}"
                )

    return header + "\n".join(events) + "\n"


def resolve_music_track(audio_dir: Path, mood: str) -> Path | None:
    """Prefer real studio royalty-free MP3 tracks, falling back to generated WAVs if missing."""
    candidates = [
        audio_dir / f"{mood}.mp3",
        audio_dir / "executive_piano.mp3",
        audio_dir / "dark_tension.mp3",
        audio_dir / f"{mood}.wav",
        audio_dir / "dark_tension.wav",
    ]
    for p in candidates:
        if p.is_file() and p.stat().st_size > 20_000:
            return p
    return None


def render_vertical_clip(
    *,
    cfg: StudioConfig,
    source_video_path: Path,
    segments: list[TranscriptSegment],
    clip: ViralClipPlan,
    output_mp4: Path,
    broll_files: list[tuple[BRollCue, Path]] | None = None,
    whisper_words: list[WordToken] | None = None,
    teaser_words: list[WordToken] | None = None,
    teaser_offset_sec: float = 0.0,
    teaser_dur_sec: float = 0.0,
    narrator_track: NarratorTrack | None = None,
    preroll_sec: float = 0.0,
    reframe_includes_intro: bool = False,
    reframe_plan: ReframePlan | None = None,
    clip_duration: float | None = None,
    source_is_presliced: bool = False,
    audio_source_path: Path | None = None,
    video_trim_sec: float = 0.0,
    audio_trim_sec: float = 0.0,
) -> Path:
    """Render v4 4K-supersampled 1080x1920 MP4 with Moving Narrator Intro (Zero Overlap), Face-Tracking & Normalized Music."""
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    ass_path = output_mp4.with_suffix(".ass")

    w, h = cfg.video_width, cfg.video_height
    main_dur = max(1.0, clip_duration if clip_duration is not None else (clip.end_sec - clip.start_sec))
    has_narrator = bool(narrator_track is not None and narrator_track.audio_path.is_file() and narrator_track.total_intro_sec > 0.5)
    intro_dur = round(narrator_track.total_intro_sec, 3) if (has_narrator and narrator_track is not None) else 0.0
    has_teaser = (not has_narrator) and bool(
        teaser_dur_sec >= 1.5 and teaser_offset_sec >= 4.0 and teaser_offset_sec + teaser_dur_sec <= main_dur
    )
    t_dur = intro_dur if has_narrator else (round(teaser_dur_sec, 2) if has_teaser else 0.0)
    total_dur = round(main_dur + t_dur, 2)

    logo_png = (cfg.assets_dir / "logo" / "monolith_mind_badge.png").resolve()
    has_logo = cfg.burn_watermark and logo_png.is_file()

    ass_content = build_ass_subtitles(
        segments=segments,
        clip=clip,
        whisper_words=whisper_words,
        teaser_words=teaser_words if has_teaser else None,
        teaser_dur=round(teaser_dur_sec, 2) if has_teaser else 0.0,
        narrator_words=list(narrator_track.words) if (has_narrator and narrator_track is not None) else None,
        narrator_speech_dur=narrator_track.speech_duration_sec if (has_narrator and narrator_track is not None) else 0.0,
        narrator_intro_dur=intro_dur,
        clip_duration=main_dur,
        watermark_text=cfg.watermark_text,
        width=w,
        height=h,
        burn_watermark=(cfg.burn_watermark and not has_logo),
    )
    ass_path.write_text(ass_content, encoding="utf-8")

    brolls = [(cue, p.resolve()) for cue, p in (broll_files or []) if p.is_file()]
    audio_dir = (cfg.assets_dir / "audio").resolve()
    music_file = resolve_music_track(audio_dir, clip.mood)
    has_music = music_file is not None
    boom_wav = audio_dir / "sfx_boom.wav"
    has_boom = boom_wav.is_file()
    whoosh_wav = audio_dir / "sfx_whoosh.wav"
    has_whoosh = whoosh_wav.is_file() and (bool(brolls) or has_teaser or has_narrator)

    # Build ffmpeg inputs cleanly
    cmd: list[str] = ["ffmpeg", "-y"]
    if not source_is_presliced:
        cmd.extend(["-ss", f"{clip.start_sec:.2f}"])
    cmd.extend(["-i", str(source_video_path.resolve())])
    next_idx = 1

    audio_inp_idx = 0
    if audio_source_path is not None and audio_source_path.is_file():
        cmd.extend(["-i", str(audio_source_path.resolve())])
        audio_inp_idx = next_idx
        next_idx += 1

    narrator_idx: int | None = None
    if has_narrator and narrator_track is not None:
        cmd.extend(["-i", str(narrator_track.audio_path.resolve())])
        narrator_idx = next_idx
        next_idx += 1

    logo_idx: int | None = None
    if has_logo:
        cmd.extend(["-i", str(logo_png)])
        logo_idx = next_idx
        next_idx += 1

    broll_inputs: list[tuple[BRollCue, int]] = []
    for cue, bpath in brolls:
        cmd.extend(["-t", "4.0", "-i", str(bpath)])
        broll_inputs.append((cue, next_idx))
        next_idx += 1

    music_idx: int | None = None
    if has_music and music_file is not None:
        # Start 12s into real MP3 tracks so the beat/melody is immediately alive at 0:00
        if music_file.suffix.lower() == ".mp3":
            cmd.extend(["-stream_loop", "-1", "-ss", "12", "-i", str(music_file)])
        else:
            cmd.extend(["-stream_loop", "-1", "-i", str(music_file)])
        music_idx = next_idx
        next_idx += 1

    boom_idx: int | None = None
    if has_boom:
        cmd.extend(["-i", str(boom_wav)])
        boom_idx = next_idx
        next_idx += 1

    whoosh_idx: int | None = None
    if has_whoosh:
        cmd.extend(["-i", str(whoosh_wav)])
        whoosh_idx = next_idx
        next_idx += 1

    # --- VIDEO FILTER GRAPH (Moving Narrator Intro / Teaser + 4K Supersampled Face-Centered Crop) ---
    tight_h = int(round(h * 1.12))
    reframe_shift = 0.0 if (has_narrator and reframe_includes_intro) else t_dur
    med_x_expr = reframe_plan.build_crop_x_expr(w, time_shift=reframe_shift) if reframe_plan else f"(iw-{w})/2"
    tight_x_expr = reframe_plan.build_crop_x_expr(w, time_shift=reframe_shift) if reframe_plan else f"(iw-{w})/2"

    vf_parts: list[str] = []
    if has_narrator:
        if preroll_sec >= intro_dur - 0.05:
            v_start = max(0.0, video_trim_sec - intro_dur)
            vf_parts.extend(
                [
                    f"[0:v]setpts=PTS-STARTPTS,trim=start={v_start:.3f}:duration={total_dur:.3f},setpts=PTS-STARTPTS,fps=30,split=2[v_m_in][v_t_in]",
                    f"[v_m_in]scale=-2:{h}:flags=lanczos,crop=w={w}:h={h}:x='{med_x_expr}':y=0,setsar=1[v_med]",
                    f"[v_t_in]scale=-2:{tight_h}:flags=lanczos,crop=w={w}:h={h}:x='{tight_x_expr}':y=(ih-{h})*0.26,setsar=1[v_tight]",
                    f"[v_med][v_tight]overlay=enable='lt(t,{intro_dur:.2f})+between(mod(max(0,t-{intro_dur:.2f}),9.0),4.5,9.0)'[v_dyn]",
                    "[v_dyn]eq=contrast=1.06:brightness=-0.012:saturation=1.08,unsharp=5:5:0.55,vignette=PI/5.4[v_base]",
                ]
            )
        else:
            vf_parts.extend(
                [
                    "[0:v]setpts=PTS-STARTPTS,split=2[v_raw_i][v_raw_m]",
                    f"[v_raw_i]trim=start={video_trim_sec:.3f}:duration={intro_dur:.3f},setpts=PTS-STARTPTS,fps=30,"
                    f"scale=-2:{tight_h}:flags=lanczos,crop=w={w}:h={h}:x='{med_x_expr}':y=(ih-{h})*0.24,setsar=1[v_intro]",
                    f"[v_raw_m]trim=start={video_trim_sec:.3f}:duration={main_dur:.3f},setpts=PTS-STARTPTS,fps=30,split=2[v_m_in][v_t_in]",
                    f"[v_m_in]scale=-2:{h}:flags=lanczos,crop=w={w}:h={h}:x='{med_x_expr}':y=0,setsar=1[v_med]",
                    f"[v_t_in]scale=-2:{tight_h}:flags=lanczos,crop=w={w}:h={h}:x='{tight_x_expr}':y=(ih-{h})*0.26,setsar=1[v_tight]",
                    "[v_med][v_tight]overlay=enable='between(mod(t,9.0),4.5,9.0)'[v_main]",
                    "[v_intro][v_main]concat=n=2:v=1:a=0,setpts=PTS-STARTPTS[v_dyn]",
                    "[v_dyn]eq=contrast=1.06:brightness=-0.012:saturation=1.08,unsharp=5:5:0.55,vignette=PI/5.4[v_base]",
                ]
            )
    elif has_teaser:
        t_v_start = video_trim_sec + teaser_offset_sec
        vf_parts.extend(
            [
                "[0:v]setpts=PTS-STARTPTS,split=2[v_raw_t][v_raw_m]",
                f"[v_raw_t]trim=start={t_v_start:.3f}:duration={t_dur:.3f},setpts=PTS-STARTPTS,fps=30,"
                f"scale=-2:{tight_h}:flags=lanczos,crop=w={w}:h={h}:x='{med_x_expr}':y=(ih-{h})*0.24,setsar=1[v_tease]",
                f"[v_raw_m]trim=start={video_trim_sec:.3f}:duration={main_dur:.3f},setpts=PTS-STARTPTS,fps=30,split=2[v_m_in][v_t_in]",
                f"[v_m_in]scale=-2:{h}:flags=lanczos,crop=w={w}:h={h}:x='{med_x_expr}':y=0,setsar=1[v_med]",
                f"[v_t_in]scale=-2:{tight_h}:flags=lanczos,"
                f"crop=w={w}:h={h}:x='{tight_x_expr}':y=(ih-{h})*0.26,setsar=1[v_tight]",
                "[v_med][v_tight]overlay=enable='between(mod(t,9.0),4.5,9.0)'[v_main]",
                "[v_tease][v_main]concat=n=2:v=1:a=0,setpts=PTS-STARTPTS[v_dyn]",
                "[v_dyn]eq=contrast=1.06:brightness=-0.012:saturation=1.08,unsharp=5:5:0.55,vignette=PI/5.4[v_base]",
            ]
        )
    else:
        vf_parts.extend(
            [
                f"[0:v]setpts=PTS-STARTPTS,trim=start={video_trim_sec:.3f}:duration={main_dur:.3f},setpts=PTS-STARTPTS,fps=30,split=2[v_m_in][v_t_in]",
                f"[v_m_in]scale=-2:{h}:flags=lanczos,crop=w={w}:h={h}:x='{med_x_expr}':y=0,setsar=1[v_med]",
                f"[v_t_in]scale=-2:{tight_h}:flags=lanczos,"
                f"crop=w={w}:h={h}:x='{tight_x_expr}':y=(ih-{h})*0.26,setsar=1[v_tight]",
                "[v_med][v_tight]overlay=enable='between(mod(t,9.0),4.5,9.0)'[v_dyn]",
                "[v_dyn]eq=contrast=1.06:brightness=-0.012:saturation=1.08,unsharp=5:5:0.55,vignette=PI/5.4[v_base]",
            ]
        )

    cur_v = "v_base"
    # Contextual 2.5s HD Stock B-Roll Cutaways (shifted cleanly by +t_dur!)
    for b_i, (cue, inp_idx) in enumerate(broll_inputs):
        b_lbl = f"broll_{b_i}"
        out_lbl = f"v_b_{b_i}"
        start_t = cue.offset_sec + t_dur
        end_t = min(total_dur - 0.6, start_t + cue.duration_sec)
        if end_t <= start_t + 0.5:
            continue
        vf_parts.append(
            f"[{inp_idx}:v]trim=0:{cue.duration_sec:.2f},setpts=PTS-STARTPTS+{start_t:.2f}/TB,"
            f"fps=30,scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},setsar=1,"
            f"eq=contrast=1.07:brightness=-0.025:saturation=1.06,vignette=PI/5.0[{b_lbl}]"
        )
        vf_parts.append(
            f"[{cur_v}][{b_lbl}]overlay=enable='between(t,{start_t:.2f},{end_t:.2f})':eof_action=pass[{out_lbl}]"
        )
        cur_v = out_lbl

    # Burn ASS Subtitles (2-Tier Authority Card + Narrator/Speaker Millisecond Karaoke + Rewatch CTA)
    vf_parts.append(f"[{cur_v}]ass={ass_path.name}[v_sub]")
    cur_v = "v_sub"

    # Overlay Sleek MONO [Gold Brain] PNG Badge in Top-Right Safe Zone
    if logo_idx is not None:
        vf_parts.append(f"[{cur_v}][{logo_idx}:v]overlay=x=W-w-48:y=130[v_out]")
        cur_v = "v_out"

    # --- AUDIO FILTER GRAPH (Voice -14 LUFS + Loudness-Normalized Viral Music w/ Sidechain Ducking + SFX) ---
    af_parts: list[str] = []
    if has_narrator and narrator_idx is not None and narrator_track is not None:
        # Mathematically zero voice overlap: narrator runs [0, speech_dur], silent breath gap [speech_dur, intro_dur], speaker unmutes at intro_dur!
        af_parts.extend(
            [
                f"[{narrator_idx}:a]asetpts=PTS-STARTPTS,atrim=0:{narrator_track.speech_duration_sec:.3f},asetpts=PTS-STARTPTS,"
                f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo,"
                f"atrim=0:{narrator_track.speech_duration_sec:.3f},apad=whole_dur={intro_dur:.3f},atrim=0:{intro_dur:.3f}[a_narr]",
                f"[{audio_inp_idx}:a]asetpts=PTS-STARTPTS,atrim=start={audio_trim_sec:.3f}:duration={main_dur:.3f},asetpts=PTS-STARTPTS,"
                "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo[a_spk]",
                "[a_narr][a_spk]concat=n=2:v=0:a=1,aresample=48000,aformat=channel_layouts=stereo,asplit=2[a_voice][a_sc]",
            ]
        )
    elif has_teaser:
        t_a_start = audio_trim_sec + teaser_offset_sec
        af_parts.extend(
            [
                f"[{audio_inp_idx}:a]asetpts=PTS-STARTPTS,asplit=2[a_raw_t][a_raw_m]",
                f"[a_raw_t]atrim=start={t_a_start:.3f}:duration={t_dur:.3f},asetpts=PTS-STARTPTS[a_tease]",
                f"[a_raw_m]atrim=start={audio_trim_sec:.3f}:duration={main_dur:.3f},asetpts=PTS-STARTPTS[a_main]",
                "[a_tease][a_main]concat=n=2:v=0:a=1,"
                "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo,asplit=2[a_voice][a_sc]",
            ]
        )
    else:
        af_parts.append(
            f"[{audio_inp_idx}:a]asetpts=PTS-STARTPTS,atrim=start={audio_trim_sec:.3f}:duration={main_dur:.3f},asetpts=PTS-STARTPTS,"
            f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo,asplit=2[a_voice][a_sc]"
        )
    mix_inputs = ["[a_voice]"]

    if music_idx is not None:
        fade_out_start = max(0.5, total_dur - 1.2)
        # Normalize EVERY track to -16 LUFS first so executive_piano, dark_tension & future_tech all hit equally rich volume!
        af_parts.append(
            f"[{music_idx}:a]atrim=0:{total_dur:.2f},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11,highpass=f=35,lowpass=f=12500,volume=0.28,"
            f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_start:.2f}:d=1.2[a_music_raw]"
        )
        af_parts.append(
            "[a_music_raw][a_sc]sidechaincompress=threshold=0.03:ratio=4.5:attack=15:release=260:makeup=1[a_music_duck]"
        )
        mix_inputs.append("[a_music_duck]")

    if boom_idx is not None:
        af_parts.append(
            f"[{boom_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.24[a_boom]"
        )
        mix_inputs.append("[a_boom]")

    if whoosh_idx is not None:
        whoosh_times_ms: list[int] = []
        if has_narrator:
            whoosh_times_ms.append(max(0, int((intro_dur - 0.14) * 1000)))
        elif has_teaser:
            whoosh_times_ms.append(max(0, int((t_dur - 0.12) * 1000)))
        for cue, _inp in broll_inputs[:2]:
            whoosh_times_ms.append(max(0, int((cue.offset_sec + t_dur) * 1000)))
        if len(whoosh_times_ms) == 1:
            d0 = whoosh_times_ms[0]
            af_parts.append(
                f"[{whoosh_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.20,adelay={d0}|{d0}[a_whoosh0]"
            )
            mix_inputs.append("[a_whoosh0]")
        elif len(whoosh_times_ms) > 1:
            n_w = len(whoosh_times_ms)
            split_lbls = "".join(f"[w_in{i}]" for i in range(n_w))
            af_parts.append(f"[{whoosh_idx}:a]aresample=48000,aformat=channel_layouts=stereo,asplit={n_w}{split_lbls}")
            for i, d_ms in enumerate(whoosh_times_ms):
                af_parts.append(f"[w_in{i}]volume=0.20,adelay={d_ms}|{d_ms}[a_whoosh{i}]")
                mix_inputs.append(f"[a_whoosh{i}]")

    if len(mix_inputs) > 1:
        af_parts.append(
            f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=2:normalize=0,"
            f"alimiter=limit=0.95[a_out]"
        )
        cur_a = "a_out"
    else:
        cur_a = "a_voice"

    filter_complex = ";".join(vf_parts + af_parts)

    cmd.extend(
        [
            "-filter_complex",
            filter_complex,
            "-map",
            f"[{cur_v}]",
            "-map",
            f"[{cur_a}]",
            "-t",
            f"{total_dur:.2f}",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "19",
            "-maxrate",
            "6200k",
            "-bufsize",
            "12400k",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "30",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            output_mp4.name,
        ]
    )

    proc = subprocess.run(cmd, cwd=str(output_mp4.parent.resolve()), capture_output=True, text=True, timeout=900)
    if proc.returncode != 0 or not output_mp4.is_file():
        err_lines = [ln for ln in proc.stderr.splitlines() if any(k in ln.lower() for k in ("error", "invalid", "failed", "cannot", "unable"))]
        summary = "\n".join(err_lines[-12:]) if err_lines else proc.stderr[-1000:]
        raise RuntimeError(f"ffmpeg v3 render failed:\n{summary}")
    return output_mp4
