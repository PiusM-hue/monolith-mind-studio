"""SCOUT v3 — 3-Pillar Discovery, Transcript Extraction & True 4K (2160p/1440p) Direct Slice Pull."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from august_house.campaigns import CampaignSpec, load_campaigns_config
from august_house.state import StudioState
from august_house.transcribe import WordToken, parse_json3_words


@dataclass(frozen=True)
class SourceVideo:
    video_id: str
    title: str
    channel: str
    url: str
    duration_sec: int
    view_count: int
    pillar: str = "general"
    campaign_id: str = ""


@dataclass(frozen=True)
class TranscriptSegment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class DownloadedSlice:
    video_path: Path
    audio_path: Path
    video_trim_sec: float
    audio_trim_sec: float
    resolution: tuple[int, int]
    preroll_sec: float = 0.0


def _cookies_file() -> str | None:
    raw = os.environ.get("YOUTUBE_COOKIES_PATH", "").strip()
    if raw and Path(raw).is_file() and Path(raw).stat().st_size > 20:
        return raw
    return None


def _js_runtime_args() -> list[str]:
    args: list[str] = []
    if shutil.which("node"):
        args.extend(["--js-runtimes", "node", "--remote-components", "ejs:github"])
    elif shutil.which("deno"):
        args.extend(["--js-runtimes", "deno", "--remote-components", "ejs:github"])
    cookies = _cookies_file()
    if cookies:
        args.extend(["--cookies", cookies])
    return args


def _parse_vtt_timestamp(raw: str) -> float:
    parts = raw.strip().replace(",", ".").split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(parts[0])


def parse_vtt_transcript(vtt_text: str) -> list[TranscriptSegment]:
    """Parse WebVTT subtitles (including YouTube rolling auto-captions) into clean segments."""
    segments: list[TranscriptSegment] = []
    time_re = re.compile(
        r"(?P<start>(?:\d{2}:)?\d{2}:\d{2}[\.,]\d{3})\s*-->\s*(?P<end>(?:\d{2}:)?\d{2}:\d{2}[\.,]\d{3})"
    )
    tag_re = re.compile(r"<[^>]+>")

    lines = vtt_text.splitlines()
    i = 0
    last_text = ""
    while i < len(lines):
        m = time_re.search(lines[i])
        if not m:
            i += 1
            continue
        start = _parse_vtt_timestamp(m.group("start"))
        end = _parse_vtt_timestamp(m.group("end"))
        i += 1
        text_lines: list[str] = []
        while i < len(lines) and lines[i].strip() != "":
            cleaned = tag_re.sub("", lines[i]).strip()
            cleaned = (
                cleaned.replace("&amp;", "&")
                .replace("&quot;", '"')
                .replace("&#39;", "'")
                .replace("&nbsp;", " ")
            )
            if cleaned:
                text_lines.append(cleaned)
            i += 1

        joined = " ".join(text_lines).strip()
        joined = re.sub(r"\s+", " ", joined)
        if not joined or joined == last_text or end <= start:
            continue
        if last_text and joined.startswith(last_text):
            joined = joined[len(last_text) :].strip()
        if not joined:
            continue
        segments.append(TranscriptSegment(start=round(start, 2), end=round(end, 2), text=joined))
        last_text = joined
    return segments


def discover_pillar_videos(
    sources_path: Path,
    state: StudioState,
    *,
    count: int = 3,
) -> list[SourceVideo]:
    """Pick 1 fresh high-traction video from EACH distinct content pillar (3 creators/day)."""
    import yt_dlp  # type: ignore

    cfg = json.loads(sources_path.read_text(encoding="utf-8"))
    min_dur = int(cfg.get("min_duration_seconds", 360))
    max_dur = int(cfg.get("max_duration_seconds", 14400))
    limit = int(cfg.get("lookback_videos_per_channel", 6))
    pillars = list(cfg.get("pillars") or ["ai_future", "business_scale", "wealth_mindset"])

    by_pillar: dict[str, list[SourceVideo]] = {p: [] for p in pillars}
    all_candidates: list[SourceVideo] = []

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": limit,
        "ignoreerrors": True,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        for ch in cfg.get("channels", []):
            ch_name = ch["name"]
            pillar = str(ch.get("pillar") or "general")
            info = ydl.extract_info(ch["url"], download=False)
            if not info:
                continue
            for entry in (info.get("entries") or []):
                if not entry or not entry.get("id"):
                    continue
                vid = str(entry["id"])
                if state.is_processed(vid):
                    continue
                dur = int(entry.get("duration") or 0)
                if dur and not (min_dur <= dur <= max_dur):
                    continue
                views = int(entry.get("view_count") or 0)
                url = entry.get("url") or f"https://www.youtube.com/watch?v={vid}"
                if not url.startswith("http"):
                    url = f"https://www.youtube.com/watch?v={vid}"
                sv = SourceVideo(
                    video_id=vid,
                    title=str(entry.get("title") or vid),
                    channel=ch_name,
                    url=url,
                    duration_sec=dur,
                    view_count=views,
                    pillar=pillar,
                )
                all_candidates.append(sv)
                by_pillar.setdefault(pillar, []).append(sv)

    selected: list[SourceVideo] = []
    seen_ids: set[str] = set()
    for p in pillars:
        cands = sorted(by_pillar.get(p) or [], key=lambda v: v.view_count, reverse=True)
        for c in cands:
            if c.video_id not in seen_ids:
                selected.append(c)
                seen_ids.add(c.video_id)
                break
        if len(selected) >= count:
            break

    # Fill any missing slot from remaining highest-traction candidates
    if len(selected) < count:
        for c in sorted(all_candidates, key=lambda v: v.view_count, reverse=True):
            if c.video_id not in seen_ids:
                selected.append(c)
                seen_ids.add(c.video_id)
            if len(selected) >= count:
                break

    if not selected:
        raise RuntimeError("No unclipped long-form videos found in watchlist.")
    return selected


def _scan_campaign_candidates(
    camp: CampaignSpec,
    state: StudioState,
    seen_ids: set[str],
) -> list[SourceVideo]:
    """Scan a paid campaign YouTube channel for unclipped candidate episodes sorted by views."""
    import yt_dlp  # type: ignore

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": camp.lookback_videos,
    }
    cands: list[SourceVideo] = []
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        try:
            info = ydl.extract_info(camp.source_channel, download=False)
        except Exception as err:
            print(f"  [SCOUT WARN] Campaign {camp.id} channel scan failed: {err}")
            info = None
    if not info:
        return cands

    for entry in (info.get("entries") or []):
        if not entry or not entry.get("id"):
            continue
        vid = str(entry["id"])
        if vid in seen_ids or state.is_processed(vid):
            continue
        title = str(entry.get("title") or vid)
        if camp.title_must_include:
            t_low = title.lower()
            if not any(kw.lower() in t_low for kw in camp.title_must_include):
                continue
        dur = int(entry.get("duration") or 0)
        if dur and not (camp.min_duration_seconds <= dur <= camp.max_duration_seconds):
            continue
        views = int(entry.get("view_count") or 0)
        url = entry.get("url") or f"https://www.youtube.com/watch?v={vid}"
        if not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid}"
        cands.append(
            SourceVideo(
                video_id=vid,
                title=title,
                channel=camp.name,
                url=url,
                duration_sec=dur,
                view_count=views,
                pillar=camp.pillar,
                campaign_id=camp.id,
            )
        )

    cands.sort(key=lambda v: v.view_count, reverse=True)
    return cands


def discover_campaign_and_growth_videos(
    sources_path: Path,
    campaigns_path: Path,
    state: StudioState,
    *,
    total_count: int = 3,
) -> tuple[list[SourceVideo], dict[str, CampaignSpec]]:
    """Fill paid Content Rewards campaign slots first, then fill remaining slots with viral growth videos."""
    _yt_id, enabled_campaigns = load_campaigns_config(campaigns_path)
    enabled_campaigns.sort(key=lambda c: c.cpm_usd, reverse=True)
    campaign_map: dict[str, CampaignSpec] = {c.id: c for c in enabled_campaigns}
    selected: list[SourceVideo] = []
    seen_ids: set[str] = set()

    for camp in enabled_campaigns:
        if len(selected) >= total_count:
            break
        want = min(camp.daily_slots, total_count - len(selected))
        if want <= 0:
            continue
        cands = _scan_campaign_candidates(camp, state, seen_ids)
        for c in cands[:want]:
            selected.append(c)
            seen_ids.add(c.video_id)

    remaining = total_count - len(selected)
    if remaining > 0:
        growth_videos = discover_pillar_videos(sources_path, state, count=remaining + 3)
        for gv in growth_videos:
            if gv.video_id not in seen_ids:
                selected.append(gv)
                seen_ids.add(gv.video_id)
            if len(selected) >= total_count:
                break

    if not selected:
        raise RuntimeError("No unclipped campaign or growth videos found.")
    return selected, campaign_map


def discover_slot_video_pools(
    sources_path: Path,
    campaigns_path: Path | None,
    state: StudioState,
    *,
    total_count: int = 3,
    backups_per_slot: int = 2,
) -> tuple[list[list[SourceVideo]], dict[str, CampaignSpec]]:
    """Build per-slot ordered episode pools (primary + backups) so the pipeline can chase 9/10+ hits."""
    pools: list[list[SourceVideo]] = []
    campaign_map: dict[str, CampaignSpec] = {}
    used_primaries: set[str] = set()

    if campaigns_path is not None and campaigns_path.is_file():
        _yt_id, enabled_campaigns = load_campaigns_config(campaigns_path)
        enabled_campaigns.sort(key=lambda c: c.cpm_usd, reverse=True)
        campaign_map = {c.id: c for c in enabled_campaigns}
        for camp in enabled_campaigns:
            if len(pools) >= total_count:
                break
            want = min(camp.daily_slots, total_count - len(pools))
            if want <= 0:
                continue
            cands = _scan_campaign_candidates(camp, state, used_primaries)
            primaries = cands[:want]
            backups = cands[want:]
            for p in primaries:
                used_primaries.add(p.video_id)
            for s_idx, primary in enumerate(primaries):
                slot_pool = [primary]
                # Distribute backup episodes round-robin first so slots don't collide on backups
                for b_idx in range(backups_per_slot):
                    pick_pos = s_idx + b_idx * want
                    if pick_pos < len(backups):
                        slot_pool.append(backups[pick_pos])
                for extra in backups:
                    if len(slot_pool) >= 1 + backups_per_slot:
                        break
                    if all(x.video_id != extra.video_id for x in slot_pool):
                        slot_pool.append(extra)
                pools.append(slot_pool)

    remaining = total_count - len(pools)
    if remaining > 0:
        growth_cands = discover_pillar_videos(
            sources_path,
            state,
            count=max(remaining * (1 + backups_per_slot) + 2, 6),
        )
        fresh_growth = [g for g in growth_cands if g.video_id not in used_primaries]
        primaries = fresh_growth[:remaining]
        backups = fresh_growth[remaining:]
        for p in primaries:
            used_primaries.add(p.video_id)
        for s_idx, primary in enumerate(primaries):
            slot_pool = [primary]
            for b_idx in range(backups_per_slot):
                pick_pos = s_idx + b_idx * max(1, remaining)
                if pick_pos < len(backups):
                    slot_pool.append(backups[pick_pos])
            for extra in backups:
                if len(slot_pool) >= 1 + backups_per_slot:
                    break
                if all(x.video_id != extra.video_id for x in slot_pool):
                    slot_pool.append(extra)
            pools.append(slot_pool)

    if not pools:
        raise RuntimeError("No unclipped campaign or growth videos found.")
    return pools, campaign_map


def discover_fresh_video(sources_path: Path, state: StudioState) -> SourceVideo:
    """Backward-compatible helper returning the single top fresh video."""
    return discover_pillar_videos(sources_path, state, count=1)[0]


def fetch_video_metadata_and_transcript(
    url: str,
    *,
    pillar: str = "general",
) -> tuple[SourceVideo, list[TranscriptSegment], list[WordToken]]:
    """Fetch video metadata + English timestamped subtitles + exact millisecond json3 word tokens."""
    import time
    import yt_dlp  # type: ignore

    with tempfile.TemporaryDirectory() as tmp_dir:
        out_tmpl = str(Path(tmp_dir) / "%(id)s.%(ext)s")
        # Request a single English track first (with sleep_interval_subtitles) to avoid YouTube HTTP 429 bursts
        lang_attempts = (["en"], ["en-orig", "en-US", "en-GB"])
        info: dict[str, Any] | None = None
        last_err: Exception | None = None
        for langs in lang_attempts:
            ydl_opts: dict[str, Any] = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "ignore_no_formats_error": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": langs,
                "subtitlesformat": "json3/vtt",
                "sleep_interval_subtitles": 2,
                "outtmpl": out_tmpl,
            }
            if shutil.which("node"):
                ydl_opts["js_runtimes"] = {"node": {}}
                ydl_opts["remote_components"] = ["ejs:github"]
            cookies = _cookies_file()
            if cookies:
                ydl_opts["cookiefile"] = cookies
            for retry in range(2):
                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        info = ydl.extract_info(url, download=True)
                    last_err = None
                    break
                except Exception as err:
                    last_err = err
                    if "429" in str(err) and retry == 0:
                        time.sleep(5.0)
                        continue
                    break
            if list(Path(tmp_dir).glob("*.json3")) or list(Path(tmp_dir).glob("*.vtt")):
                break
        if info is None:
            if last_err is not None:
                raise last_err
            raise RuntimeError(f"Could not extract metadata for {url}")

        vid = str(info["id"])
        meta = SourceVideo(
            video_id=vid,
            title=str(info.get("title") or vid),
            channel=str(info.get("channel") or info.get("uploader") or "Unknown"),
            url=f"https://www.youtube.com/watch?v={vid}",
            duration_sec=int(info.get("duration") or 0),
            view_count=int(info.get("view_count") or 0),
            pillar=pillar,
        )

        json3_files = sorted(Path(tmp_dir).glob("*.json3"))
        vtt_files = sorted(Path(tmp_dir).glob("*.vtt"))

        word_tokens: list[WordToken] = []
        segments: list[TranscriptSegment] = []

        if json3_files:
            word_tokens = parse_json3_words(json3_files[0].read_text(encoding="utf-8", errors="replace"))
            # Group words into clean ~12-word transcript segments for Gemini Curator
            cur_words: list[WordToken] = []
            for wt in word_tokens:
                cur_words.append(wt)
                ends_sent = wt.word.rstrip('"\')').endswith((".", "?", "!"))
                if len(cur_words) >= 14 or (ends_sent and len(cur_words) >= 5):
                    segments.append(
                        TranscriptSegment(
                            start=round(cur_words[0].start, 2),
                            end=round(cur_words[-1].end, 2),
                            text=" ".join(x.word for x in cur_words),
                        )
                    )
                    cur_words = []
            if cur_words:
                segments.append(
                    TranscriptSegment(
                        start=round(cur_words[0].start, 2),
                        end=round(cur_words[-1].end, 2),
                        text=" ".join(x.word for x in cur_words),
                    )
                )

        if not segments and vtt_files:
            vtt_text = vtt_files[0].read_text(encoding="utf-8", errors="replace")
            segments = parse_vtt_transcript(vtt_text)

        if not segments:
            raise RuntimeError(f"No English subtitles/auto-captions found for {meta.title} ({vid}).")
        return meta, segments, word_tokens


def probe_video_resolution(path: Path) -> tuple[int, int]:
    """Return (width, height) of a local video file using ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height",
        "-of",
        "csv=p=0:s=x",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if proc.returncode == 0 and "x" in proc.stdout:
        w_s, h_s = proc.stdout.strip().splitlines()[0].split("x")
        return int(w_s), int(h_s)
    return 0, 0


def _download_hls_range_python(
    m3u8_url: str,
    start_sec: float,
    end_sec: float,
    out_file: Path,
    *,
    max_workers: int = 6,
) -> tuple[float, int]:
    """Download ONLY the HLS chunks overlapping [start_sec, end_sec] via Python urllib (zero ffmpeg network hangs)."""
    req = urllib.request.Request(m3u8_url, headers={"User-Agent": "Mozilla/5.0"})
    text = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="replace")

    init_m = re.search(r'#EXT-X-MAP:URI="([^"]+)"', text)
    init_url = init_m.group(1) if init_m else None

    lines = text.splitlines()
    segs: list[tuple[float, float, str]] = []
    cur_t = 0.0
    i = 0
    while i < len(lines):
        if lines[i].startswith("#EXTINF:"):
            dur = float(lines[i].split(":")[1].split(",")[0])
            i += 1
            while i < len(lines) and lines[i].startswith("#"):
                i += 1
            if i < len(lines):
                if cur_t + dur >= start_sec and cur_t <= end_sec:
                    segs.append((cur_t, dur, lines[i].strip()))
                cur_t += dur
        i += 1

    if not segs:
        raise RuntimeError(f"No HLS segments matched range {start_sec:.1f}-{end_sec:.1f}s")

    first_t = segs[0][0]
    urls = ([init_url] if init_url else []) + [u for _, _, u in segs]

    def _fetch_chunk(chunk_url: str) -> bytes:
        for attempt in range(3):
            try:
                creq = urllib.request.Request(chunk_url, headers={"User-Agent": "Mozilla/5.0"})
                return urllib.request.urlopen(creq, timeout=40).read()
            except Exception:
                if attempt == 2:
                    raise
        return b""

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        blobs = list(pool.map(_fetch_chunk, urls))
    out_file.write_bytes(b"".join(blobs))
    return first_t, len(segs)


def download_4k_clip_slice(
    *,
    url: str,
    start_sec: float,
    end_sec: float,
    output_path: Path,
    pad_after_sec: float = 8.0,
    pad_before_sec: float = 0.0,
) -> DownloadedSlice:
    """Download ONLY the exact 1440p/4K/1080p video & audio HLS chunks with ZERO keyframe sync drift.

    Keeps video & audio streams un-reencoded and un-trimmed so editor.py trims both at the
    exact decoded millisecond (0.00s lip-sync and caption-sync error!).
    When pad_before_sec > 0, pulls pre-roll footage before start_sec while keeping trim_sec anchored at start_sec.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    req_start = max(0.0, start_sec - max(0.0, pad_before_sec))
    actual_preroll = round(max(0.0, start_sec - req_start), 3)
    slice_dur = max(10.0, (end_sec - req_start) + pad_after_sec)
    slice_end = req_start + slice_dur
    js_args = _js_runtime_args()

    # Prefer 1440p (2560x1440, fast ~20MB + razor-sharp!) -> 4K 2160p -> 1080p HLS playlists
    format_selectors = [
        "bestvideo[height=1440][protocol^=m3u8]+bestaudio[protocol^=m3u8]",
        "bestvideo[height<=2160][height>=1440][protocol^=m3u8]+bestaudio[protocol^=m3u8]",
        "bestvideo[height<=1080][protocol^=m3u8]+bestaudio[protocol^=m3u8]",
    ]

    last_err = ""
    v_raw = output_path.with_name(f"{output_path.stem}_v.mp4")
    a_raw = output_path.with_name(f"{output_path.stem}_a.ts")

    for fmt in format_selectors:
        for p in (v_raw, a_raw):
            if p.is_file():
                p.unlink(missing_ok=True)

        url_cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--no-warnings",
            *js_args,
            "-f",
            fmt,
            "-g",
            url,
        ]
        uproc = subprocess.run(url_cmd, capture_output=True, text=True, timeout=120)
        stream_urls = [line.strip() for line in uproc.stdout.splitlines() if line.strip().startswith("http")]
        if uproc.returncode != 0 or len(stream_urls) < 2:
            last_err = uproc.stderr[-300:]
            continue

        try:
            v_t0, _vn = _download_hls_range_python(stream_urls[0], req_start, slice_end, v_raw)
            a_t0, _an = _download_hls_range_python(stream_urls[1], req_start, slice_end, a_raw)

            if v_raw.is_file() and a_raw.is_file() and v_raw.stat().st_size > 150_000 and a_raw.stat().st_size > 20_000:
                res = probe_video_resolution(v_raw)
                if res[1] >= 1080:
                    v_trim = round(max(0.0, start_sec - v_t0), 3)
                    a_trim = round(max(0.0, start_sec - a_t0), 3)
                    return DownloadedSlice(
                        video_path=v_raw,
                        audio_path=a_raw,
                        video_trim_sec=v_trim,
                        audio_trim_sec=a_trim,
                        resolution=res,
                        preroll_sec=round(min(actual_preroll, v_trim), 3),
                    )
            last_err = "Downloaded HLS chunks were too small or < 1080p."
        except Exception as err:
            last_err = str(err)

    # Fallback: direct yt-dlp --download-sections (handles authenticated DASH streams on cloud runners)
    dl_fallback = output_path.with_name(f"{output_path.stem}_dash.mp4")
    if dl_fallback.is_file():
        dl_fallback.unlink(missing_ok=True)
    fb_cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-warnings",
        "--no-part",
        *js_args,
        "--download-sections",
        f"*{req_start:.2f}-{slice_end:.2f}",
        "--force-keyframes-at-cuts",
        "-f",
        "bestvideo[height<=1440][height>=1080]+bestaudio/bestvideo[height<=2160]+bestaudio/best",
        "--merge-output-format",
        "mp4",
        "-o",
        str(dl_fallback),
        url,
    ]
    fb_proc = subprocess.run(fb_cmd, capture_output=True, text=True, timeout=420)
    if fb_proc.returncode == 0 and dl_fallback.is_file() and dl_fallback.stat().st_size > 150_000:
        res = probe_video_resolution(dl_fallback)
        return DownloadedSlice(
            video_path=dl_fallback,
            audio_path=dl_fallback,
            video_trim_sec=actual_preroll,
            audio_trim_sec=actual_preroll,
            resolution=res,
            preroll_sec=actual_preroll,
        )
    if fb_proc.stderr:
        last_err = fb_proc.stderr[-300:]

    raise RuntimeError(f"4K/HD slice download failed for {url}: {last_err}")


def download_source_video(*, url: str, output_path: Path) -> Path:
    """Download a full HD source video cleanly (legacy fallback)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    js_args = _js_runtime_args()
    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--quiet",
        "--no-warnings",
        "--no-part",
        *js_args,
        "-f",
        "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best",
        "--merge-output-format",
        "mp4",
        "-o",
        str(output_path),
        url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode == 0 and output_path.is_file() and output_path.stat().st_size > 100_000:
        return output_path
    raise RuntimeError(f"yt-dlp download failed: {proc.stderr[:400]}")
