"""Persistent processed-video tracker so August House never clips the same video twice."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class StudioState:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.data: dict[str, Any] = {"processed": {}}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("processed"), dict):
                    self.data = loaded
            except Exception:
                pass

    def is_processed(self, video_id: str) -> bool:
        return video_id in self.data["processed"]

    def mark_processed(
        self,
        *,
        video_id: str,
        title: str,
        channel: str,
        url: str,
        clips_created: int,
    ) -> None:
        self.data["processed"][video_id] = {
            "title": title,
            "channel": channel,
            "url": url,
            "clips_created": clips_created,
            "processed_utc": datetime.now(timezone.utc).isoformat(),
        }
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
