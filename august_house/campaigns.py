"""CAMPAIGNS — Content Rewards Paid Clipping Config & Pending Submission Tracker."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CampaignSpec:
    id: str
    name: str
    enabled: bool
    daily_slots: int
    cpm_usd: float
    pillar: str
    source_channel: str
    min_duration_seconds: int
    max_duration_seconds: int
    lookback_videos: int
    title_must_include: tuple[str, ...]
    mandatory_description_footer: str
    required_hashtags: tuple[str, ...]
    submit_url: str
    submit_window_minutes: int = 30
    burn_watermark: bool = True


def load_campaigns_config(path: Path) -> tuple[str, list[CampaignSpec]]:
    """Return (youtube_channel_id, enabled_campaigns) from config/campaigns.json."""
    if not path.is_file():
        return "", []
    raw = json.loads(path.read_text(encoding="utf-8"))
    yt_channel_id = str(raw.get("youtube_channel_id") or "").strip()
    specs: list[CampaignSpec] = []
    for item in raw.get("campaigns") or []:
        spec = CampaignSpec(
            id=str(item["id"]).strip(),
            name=str(item["name"]).strip(),
            enabled=bool(item.get("enabled", False)),
            daily_slots=max(0, int(item.get("daily_slots", 1))),
            cpm_usd=float(item.get("cpm_usd", 1.0)),
            pillar=str(item.get("pillar", "wealth_mindset")).strip(),
            source_channel=str(item["source_channel"]).strip(),
            min_duration_seconds=int(item.get("min_duration_seconds", 180)),
            max_duration_seconds=int(item.get("max_duration_seconds", 14400)),
            lookback_videos=int(item.get("lookback_videos", 20)),
            title_must_include=tuple(str(k).strip() for k in (item.get("title_must_include") or []) if str(k).strip()),
            mandatory_description_footer=str(item.get("mandatory_description_footer") or "").strip(),
            required_hashtags=tuple(
                re.sub(r"[^A-Za-z0-9_]", "", str(t))
                for t in (item.get("required_hashtags") or [])
                if str(t).strip()
            ),
            submit_url=str(item.get("submit_url") or "").strip(),
            submit_window_minutes=int(item.get("submit_window_minutes", 30)),
            burn_watermark=bool(item.get("burn_watermark", True)),
        )
        if spec.enabled and spec.daily_slots > 0:
            specs.append(spec)
    return yt_channel_id, specs


def _title_tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 3}


class PendingSubmissionsStore:
    """Tracks scheduled paid campaign clips awaiting YouTube publication & Content Rewards submission."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = {"pending": [], "notified_video_ids": []}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data["pending"] = list(loaded.get("pending") or [])
                    self.data["notified_video_ids"] = list(loaded.get("notified_video_ids") or [])
            except Exception:
                pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Keep only the most recent 100 notified IDs and 40 pending entries
        self.data["notified_video_ids"] = self.data["notified_video_ids"][-100:]
        self.data["pending"] = self.data["pending"][-40:]
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def add_pending(
        self,
        *,
        campaign: CampaignSpec,
        youtube_title: str,
        scheduled_utc: str,
        source_video_id: str,
    ) -> None:
        self.data["pending"].append(
            {
                "campaign_id": campaign.id,
                "campaign_name": campaign.name,
                "cpm_usd": campaign.cpm_usd,
                "submit_url": campaign.submit_url,
                "submit_window_minutes": campaign.submit_window_minutes,
                "youtube_title": youtube_title,
                "scheduled_utc": scheduled_utc,
                "source_video_id": source_video_id,
                "created_utc": datetime.now(timezone.utc).isoformat(),
                "notified": False,
            }
        )
        self.save()

    def is_notified(self, video_id: str) -> bool:
        return video_id in self.data["notified_video_ids"]

    def mark_notified(self, video_id: str, matched_pending_idx: int | None = None) -> None:
        if video_id not in self.data["notified_video_ids"]:
            self.data["notified_video_ids"].append(video_id)
        if matched_pending_idx is not None and 0 <= matched_pending_idx < len(self.data["pending"]):
            self.data["pending"][matched_pending_idx]["notified"] = True
            self.data["pending"][matched_pending_idx]["published_video_id"] = video_id
        self.save()

    def match_pending_campaign(self, published_title: str) -> tuple[int | None, dict[str, Any] | None]:
        """Match a newly published YouTube Short title against unnotified paid campaign clips."""
        pub_tokens = _title_tokens(published_title)
        if not pub_tokens:
            return None, None
        best_idx: int | None = None
        best_score = 0.0
        for idx, item in enumerate(self.data["pending"]):
            if item.get("notified"):
                continue
            cand_tokens = _title_tokens(str(item.get("youtube_title") or ""))
            if not cand_tokens:
                continue
            overlap = len(pub_tokens & cand_tokens) / max(1, min(len(pub_tokens), len(cand_tokens)))
            if overlap >= 0.55 and overlap > best_score:
                best_score = overlap
                best_idx = idx
        if best_idx is not None:
            return best_idx, self.data["pending"][best_idx]
        return None, None
