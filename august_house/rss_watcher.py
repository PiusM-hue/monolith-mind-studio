"""RSS WATCHER — Public YouTube Feed Monitor for 1-Tap Content Rewards Submission Alerts."""

from __future__ import annotations

import argparse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from august_house.campaigns import PendingSubmissionsStore, load_campaigns_config
from august_house.config import StudioConfig
from august_house.publisher import send_telegram_text

ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}


def fetch_channel_rss_entries(channel_id: str) -> list[dict[str, str]]:
    """Fetch recent uploads from YouTube's public Atom RSS feed (zero API keys, zero cookies)."""
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    req = urllib.request.Request(url, headers={"User-Agent": "MonolithMindWatcher/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        xml_bytes = resp.read()
    root = ET.fromstring(xml_bytes)
    entries: list[dict[str, str]] = []
    for entry in root.findall("atom:entry", ATOM_NS):
        vid_el = entry.find("yt:videoId", ATOM_NS)
        title_el = entry.find("atom:title", ATOM_NS)
        pub_el = entry.find("atom:published", ATOM_NS)
        if vid_el is None or not vid_el.text:
            continue
        vid = vid_el.text.strip()
        entries.append(
            {
                "video_id": vid,
                "title": (title_el.text or "").strip() if title_el is not None else vid,
                "published": (pub_el.text or "").strip() if pub_el is not None else "",
                "shorts_url": f"https://www.youtube.com/shorts/{vid}",
                "watch_url": f"https://www.youtube.com/watch?v={vid}",
            }
        )
    return entries


def check_and_notify_live_shorts(
    *,
    campaigns_path: Path = Path("config/campaigns.json"),
    pending_path: Path = Path("state/pending_submissions.json"),
    max_age_minutes: int = 90,
) -> list[dict[str, Any]]:
    """Check YouTube RSS for newly published Shorts and ping Telegram with 1-tap Content Rewards submit links."""
    cfg = StudioConfig.load()
    yt_channel_id, _enabled = load_campaigns_config(campaigns_path)
    if not yt_channel_id:
        raise RuntimeError("youtube_channel_id missing in config/campaigns.json")

    store = PendingSubmissionsStore(pending_path)
    entries = fetch_channel_rss_entries(yt_channel_id)
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(minutes=max_age_minutes)
    alerts_sent: list[dict[str, Any]] = []

    for entry in entries:
        vid = entry["video_id"]
        if store.is_notified(vid):
            continue

        # Ignore old pre-existing channel videos outside max_age_minutes
        pub_str = entry["published"]
        if pub_str:
            try:
                pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
                if pub_dt < cutoff:
                    store.mark_notified(vid)
                    continue
            except ValueError:
                pass

        match_idx, match = store.match_pending_campaign(entry["title"])
        if match is not None:
            msg = (
                f"[{cfg.studio_name}] LIVE ON YOUTUBE — SUBMIT WITHIN {match['submit_window_minutes']} MIN!\n\n"
                f"Campaign: {match['campaign_name']} (${match['cpm_usd']:.2f} / 1K views)\n"
                f"Title: {entry['title']}\n\n"
                f"1. Copy Live Short URL:\n{entry['shorts_url']}\n\n"
                f"2. Open Submit Page & Paste:\n{match['submit_url']}"
            )
            send_telegram_text(cfg, msg)
            store.mark_notified(vid, matched_pending_idx=match_idx)
            alerts_sent.append({"video_id": vid, "campaign": match["campaign_id"], "url": entry["shorts_url"]})
            print(f"[WATCHER] Alerted paid campaign Short: {entry['title']} -> {entry['shorts_url']}")
        else:
            # Growth Short went live — notify cleanly without nagging for submission
            msg = (
                f"[{cfg.studio_name}] Growth Short Now Live!\n"
                f"Title: {entry['title']}\n"
                f"URL: {entry['shorts_url']}"
            )
            send_telegram_text(cfg, msg)
            store.mark_notified(vid)
            alerts_sent.append({"video_id": vid, "campaign": "growth", "url": entry["shorts_url"]})
            print(f"[WATCHER] Alerted growth Short: {entry['title']} -> {entry['shorts_url']}")

    if not alerts_sent:
        print(f"[WATCHER] Checked {len(entries)} RSS entries for {yt_channel_id} — no brand-new Shorts right now.")
    return alerts_sent


def main() -> None:
    parser = argparse.ArgumentParser(description="Monolith Mind — YouTube RSS Live-Link Watcher for Content Rewards")
    parser.add_argument("--max-age-minutes", type=int, default=90, help="Ignore uploads older than N minutes")
    args = parser.parse_args()
    check_and_notify_live_shorts(max_age_minutes=args.max_age_minutes)


if __name__ == "__main__":
    main()
