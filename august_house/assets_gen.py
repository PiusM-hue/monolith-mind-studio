"""Asset generator for Monolith Mind: sleek Mono [Gold Brain] PNG logo + YouTube avatar + 4 mood tracks + SFX."""

from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path


def _write_wav(path: Path, samples: list[float], sample_rate: int = 44100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max((abs(s) for s in samples), default=1.0) or 1.0
    scale = 0.85 / peak
    raw = bytearray()
    for s in samples:
        val = max(-32767, min(32767, int(s * scale * 32767)))
        raw.extend(struct.pack("<h", val))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(raw))


def generate_audio_library(audio_dir: Path) -> None:
    """Generate 4 distinct royalty-free cinematic mood tracks + whoosh & boom SFX."""
    sr = 44100
    dur = 65  # 65s seamless bed (covers any 30-58s clip without looping artifacts)
    n = sr * dur

    # 1. dark_tension.wav — Deep cinematic Hans-Zimmer-style D-minor pulse & dark pad
    s1: list[float] = []
    for i in range(n):
        t = i / sr
        pulse = 0.65 + 0.35 * math.sin(2 * math.pi * 0.5 * t)  # slow 0.5 Hz heartbeat
        sub = 0.55 * math.sin(2 * math.pi * 73.42 * t)  # D2 sub bass
        fifth = 0.28 * math.sin(2 * math.pi * 110.0 * t + 0.3 * math.sin(0.25 * t))  # A2
        min3 = 0.16 * math.sin(2 * math.pi * 174.61 * t) * (0.5 + 0.5 * math.sin(2 * math.pi * 0.125 * t))  # F3
        shimmer = 0.08 * math.sin(2 * math.pi * 293.66 * t) * (0.5 + 0.5 * math.cos(2 * math.pi * 0.2 * t))
        s1.append((sub + fifth + min3 + shimmer) * pulse)
    _write_wav(audio_dir / "dark_tension.wav", s1, sr)

    # 2. future_tech.wav — Sleek atmospheric A-minor synth pad with gentle futuristic pulse
    s2: list[float] = []
    arp_notes = [220.0, 261.63, 329.63, 392.0, 329.63, 261.63]  # Am7 gentle arpeggio
    for i in range(n):
        t = i / sr
        step = int(t * 2.0) % len(arp_notes)
        frac = (t * 2.0) % 1.0
        env = math.exp(-3.5 * frac)
        pad = 0.45 * math.sin(2 * math.pi * 110.0 * t) + 0.25 * math.sin(2 * math.pi * 164.81 * t)
        arp = 0.20 * math.sin(2 * math.pi * arp_notes[step] * t) * env
        air = 0.10 * math.sin(2 * math.pi * 440.0 * t) * (0.5 + 0.5 * math.sin(2 * math.pi * 0.15 * t))
        s2.append(pad + arp + air)
    _write_wav(audio_dir / "future_tech.wav", s2, sr)

    # 3. modern_pulse.wav — Clean muted rhythmic business groove (C-minor subtle pluck)
    s3: list[float] = []
    bass_seq = [65.41, 65.41, 77.78, 98.0]  # C2, C2, Eb2, G2
    for i in range(n):
        t = i / sr
        bar = int(t / 2.0) % len(bass_seq)
        beat_frac = (t * 1.5) % 1.0
        pluck_env = math.exp(-4.5 * beat_frac)
        bass = 0.55 * math.sin(2 * math.pi * bass_seq[bar] * t) * (0.55 + 0.45 * pluck_env)
        chord = 0.18 * math.sin(2 * math.pi * 261.63 * t) + 0.14 * math.sin(2 * math.pi * 311.13 * t)
        top = 0.12 * math.sin(2 * math.pi * 392.0 * t) * pluck_env
        s3.append(bass + chord + top)
    _write_wav(audio_dir / "modern_pulse.wav", s3, sr)

    # 4. executive_piano.wav — Warm slow ambient minor-9th chords for mindset/story clips
    s4: list[float] = []
    chords = [
        (130.81, 196.0, 246.94, 293.66),  # Cmaj9
        (110.0, 164.81, 220.0, 261.63),   # Am7
        (87.31, 130.81, 174.61, 220.0),   # Fmaj7
        (98.0, 146.83, 196.0, 246.94),    # G6
    ]
    for i in range(n):
        t = i / sr
        c_idx = int(t / 4.0) % len(chords)
        c_frac = (t % 4.0) / 4.0
        swell = math.sin(math.pi * c_frac) ** 0.7
        val = sum(math.sin(2 * math.pi * f * t) * w for f, w in zip(chords[c_idx], (0.45, 0.25, 0.18, 0.14)))
        s4.append(val * swell)
    _write_wav(audio_dir / "executive_piano.wav", s4, sr)

    # 5. sfx_boom.wav — Subtle cinematic low-end impact for hook/punchline (1.2s)
    boom: list[float] = []
    for i in range(int(sr * 1.2)):
        t = i / sr
        freq = 95.0 * math.exp(-3.2 * t) + 36.0
        env = math.exp(-3.8 * t) * min(1.0, t / 0.015)
        boom.append(math.sin(2 * math.pi * freq * t) * env)
    _write_wav(audio_dir / "sfx_boom.wav", boom, sr)

    # 6. sfx_whoosh.wav — Soft airy transition whoosh for B-roll cuts (0.45s)
    rng = random.Random(7)
    whoosh: list[float] = []
    prev = 0.0
    w_len = int(sr * 0.45)
    for i in range(w_len):
        t = i / sr
        progress = i / w_len
        env = math.sin(math.pi * progress) ** 1.6
        alpha = 0.06 + 0.22 * math.sin(math.pi * progress)
        noise = rng.uniform(-1.0, 1.0)
        prev = prev + alpha * (noise - prev)
        whoosh.append(prev * env)
    _write_wav(audio_dir / "sfx_whoosh.wav", whoosh, sr)


def _draw_gold_brain(
    draw: object,
    cx: float,
    cy: float,
    scale: float,
    *,
    gold: tuple[int, int, int, int] = (255, 215, 0, 255),
    cutout: tuple[int, int, int, int] = (12, 12, 18, 255),
) -> None:
    """Draw a crisp, unmistakable luxury geometric Gold Brain icon centered at (cx, cy)."""
    s = scale

    def circ(dx: float, dy: float, r: float, fill: tuple[int, int, int, int]) -> None:
        x0, y0 = cx + (dx - r) * s, cy + (dy - r) * s
        x1, y1 = cx + (dx + r) * s, cy + (dy + r) * s
        draw.ellipse([x0, y0, x1, y1], fill=fill)

    def rline(pts: list[tuple[float, float]], w: float) -> None:
        px = [(cx + x * s, cy + y * s) for x, y in pts]
        lw = max(2, int(round(w * s)))
        draw.line(px, fill=cutout, width=lw, joint="curve")
        r = lw / 2.0
        for x, y in (px[0], px[-1]):
            draw.ellipse([x - r, y - r, x + r, y + r], fill=cutout)

    # Symmetrical left & right hemispheres built from smooth organic lobes
    for side in (-1.0, 1.0):
        circ(side * 0.23, -0.33, 0.25, gold)  # upper crown
        circ(side * 0.44, -0.15, 0.25, gold)  # frontal lobe
        circ(side * 0.47, 0.13, 0.25, gold)   # temporal lobe
        circ(side * 0.25, 0.33, 0.24, gold)   # lower base
        circ(side * 0.26, 0.0, 0.30, gold)    # core bridge

    # Crisp center fissure (contained cleanly inside the brain silhouette)
    rline([(0.0, -0.52), (0.0, 0.52)], 0.085)

    # Clean executive neural fold lines (symmetrical, modern AI-mind aesthetic)
    for side in (-1.0, 1.0):
        # Upper fold branching outward from center
        rline([(side * 0.04, -0.26), (side * 0.24, -0.26), (side * 0.34, -0.36)], 0.068)
        # Middle fold curving from outer edge inward
        rline([(side * 0.52, -0.02), (side * 0.31, -0.02), (side * 0.22, 0.08)], 0.068)
        # Lower fold branching outward from center
        rline([(side * 0.04, 0.24), (side * 0.24, 0.24), (side * 0.36, 0.16)], 0.068)


def _load_bold_font(size: int) -> object:
    from PIL import ImageFont  # type: ignore

    for candidate in (
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/bahnschrift.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def generate_monolith_mind_logo(logo_path: Path) -> Path:
    """Render a crisp 4x anti-aliased transparent PNG: frosted dark pill + 'Mono' + Gold Brain icon."""
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Pillow is required to render the logo PNG. Run: pip install pillow") from exc

    # Render at 4x resolution (1120x320) -> LANCZOS downscale to 280x80 for razor-sharp curves
    W, H = 1120, 320
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark-luxury frosted glass pill + thin gold rim
    pad = 16
    radius = 76
    pill_bg = (12, 12, 18, 212)
    gold_rim = (255, 215, 0, 185)
    gold_solid = (255, 215, 0, 255)
    draw.rounded_rectangle(
        [pad, pad, W - pad, H - pad],
        radius=radius,
        fill=pill_bg,
        outline=gold_rim,
        width=8,
    )

    # Crisp bold white "Mono" (capital M, lowercase ono)
    font = _load_bold_font(168)
    text = "Mono"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    brain_scale = 128.0
    brain_w = brain_scale * 1.50
    gap = 46
    total_content_w = tw + gap + brain_w
    start_x = (W - total_content_w) / 2.0

    text_y = (H - th) / 2.0 - bbox[1] - 4
    draw.text((start_x - bbox[0], text_y), text, font=font, fill=(255, 255, 255, 255))

    # Draw sleek metallic Gold Brain right after "Mono" (exact pill bg cutout so zero seam!)
    brain_cx = start_x + tw + gap + (brain_w / 2.0)
    brain_cy = H / 2.0
    _draw_gold_brain(draw, brain_cx, brain_cy, brain_scale, gold=gold_solid, cutout=pill_bg)

    final_img = img.resize((280, 80), Image.Resampling.LANCZOS)
    logo_path.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(logo_path, "PNG")
    return logo_path


def generate_youtube_avatar(avatar_path: Path) -> Path:
    """Render a crisp 800x800 luxury YouTube Profile Avatar for Monolith Mind."""
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Pillow is required to render the avatar PNG. Run: pip install pillow") from exc

    W = H = 1600
    bg = (11, 11, 16, 255)
    gold = (255, 215, 0, 255)
    img = Image.new("RGBA", (W, H), bg)
    draw = ImageDraw.Draw(img)

    # Subtle luxury circular gold accent ring (safe inside YouTube's circle crop)
    draw.ellipse([110, 110, W - 110, H - 110], outline=(255, 215, 0, 140), width=10)
    draw.ellipse([142, 142, W - 142, H - 142], outline=(255, 215, 0, 55), width=4)

    # Hero Gold Brain centerpiece
    _draw_gold_brain(draw, W / 2.0, H * 0.41, 410.0, gold=gold, cutout=bg)

    # Clean bold "Mono" wordmark + subtle gold "MONOLITH MIND" subtext
    font_main = _load_bold_font(235)
    t_main = "Mono"
    b1 = draw.textbbox((0, 0), t_main, font=font_main)
    draw.text(
        ((W - (b1[2] - b1[0])) / 2.0 - b1[0], H * 0.65 - b1[1]),
        t_main,
        font=font_main,
        fill=(255, 255, 255, 255),
    )

    font_sub = _load_bold_font(56)
    t_sub = "M O N O L I T H   M I N D"
    b2 = draw.textbbox((0, 0), t_sub, font=font_sub)
    draw.text(
        ((W - (b2[2] - b2[0])) / 2.0 - b2[0], H * 0.825 - b2[1]),
        t_sub,
        font=font_sub,
        fill=gold,
    )

    final_img = img.resize((800, 800), Image.Resampling.LANCZOS)
    avatar_path.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(avatar_path, "PNG")
    return avatar_path


# Backwards-compatible alias
generate_august_house_logo = generate_monolith_mind_logo


MIXKIT_TRACKS: dict[str, str] = {
    "dark_tension.mp3": "https://assets.mixkit.co/music/283/283.mp3",
    "executive_piano.mp3": "https://assets.mixkit.co/music/184/184.mp3",
    "modern_pulse.mp3": "https://assets.mixkit.co/music/188/188.mp3",
    "future_tech.mp3": "https://assets.mixkit.co/music/1167/1167.mp3",
}


def fetch_royalty_free_music(audio_dir: Path) -> None:
    """Download our 4 curated royalty-free Mixkit MP3 tracks if not already cached locally."""
    import urllib.request

    audio_dir.mkdir(parents=True, exist_ok=True)
    for filename, url in MIXKIT_TRACKS.items():
        out = audio_dir / filename
        if out.is_file() and out.stat().st_size > 100_000:
            continue
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        out.write_bytes(urllib.request.urlopen(req, timeout=45).read())


def main() -> None:
    import sys

    base = Path("assets")
    if "--fetch-music" in sys.argv:
        fetch_royalty_free_music(base / "audio")
        print("[ASSETS] Verified 4 curated royalty-free Mixkit MP3 tracks in assets/audio/")
        return
    if "--logo-only" in sys.argv:
        generate_monolith_mind_logo(base / "logo" / "monolith_mind_badge.png")
        generate_youtube_avatar(base / "logo" / "monolith_mind_avatar.png")
        print("[ASSETS] Generated Mono [Gold Brain] badge + 800x800 YouTube avatar in assets/logo/")
        return
    generate_audio_library(base / "audio")
    print("[ASSETS] Generated 4 mood music beds + 2 SFX in assets/audio/")
    generate_monolith_mind_logo(base / "logo" / "monolith_mind_badge.png")
    generate_youtube_avatar(base / "logo" / "monolith_mind_avatar.png")
    print("[ASSETS] Generated sleek Mono logo PNGs -> assets/logo/")


if __name__ == "__main__":
    main()
