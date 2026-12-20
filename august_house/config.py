"""Configuration loader for August House (zero external dependencies)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(env_path: str | Path = ".env") -> None:
    path = Path(env_path)
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


@dataclass(frozen=True)
class StudioConfig:
    studio_name: str
    niche: str
    clips_per_day: int
    min_clip_seconds: int
    max_clip_seconds: int
    gemini_api_key: str
    gemini_model: str
    pixabay_api_key: str
    pexels_api_key: str
    assets_dir: Path
    sources_config_path: Path
    state_path: Path
    output_dir: Path
    video_width: int
    video_height: int
    burn_watermark: bool
    watermark_text: str
    buffer_api_key: str
    buffer_channel_ids: tuple[str, ...]
    post_slots_utc: tuple[str, ...]
    telegram_bot_token: str
    telegram_chat_id: str

    @classmethod
    def load(cls, env_path: str | Path = ".env") -> "StudioConfig":
        load_dotenv(env_path)
        return cls(
            studio_name=os.environ.get("STUDIO_NAME", "Monolith Mind").strip(),
            niche=os.environ.get("NICHE", "Mindset, Discipline & Mental Toughness").strip(),
            clips_per_day=int(os.environ.get("CLIPS_PER_DAY", "2")),
            min_clip_seconds=int(os.environ.get("MIN_CLIP_SECONDS", "30")),
            max_clip_seconds=int(os.environ.get("MAX_CLIP_SECONDS", "58")),
            gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
            pixabay_api_key=os.environ.get("PIXABAY_API_KEY", "").strip(),
            pexels_api_key=os.environ.get("PEXELS_API_KEY", "").strip(),
            assets_dir=Path(os.environ.get("ASSETS_DIR", "assets")),
            sources_config_path=Path(os.environ.get("SOURCES_CONFIG_PATH", "config/sources.json")),
            state_path=Path(os.environ.get("STATE_PATH", "state/processed_videos.json")),
            output_dir=Path(os.environ.get("OUTPUT_DIR", "renders")),
            video_width=int(os.environ.get("VIDEO_WIDTH", "1080")),
            video_height=int(os.environ.get("VIDEO_HEIGHT", "1920")),
            burn_watermark=os.environ.get("BURN_WATERMARK", "true").strip().lower() in {"1", "true", "yes"},
            watermark_text=os.environ.get("WATERMARK_TEXT", "MONOLITH MIND").strip(),
            buffer_api_key=os.environ.get("BUFFER_API_KEY", "").strip(),
            buffer_channel_ids=tuple(
                c.strip() for c in os.environ.get("BUFFER_CHANNEL_IDS", "").split(",") if c.strip()
            ),
            post_slots_utc=tuple(
                s.strip() for s in os.environ.get("POST_SLOTS_UTC", "05:00,13:00").split(",") if s.strip()
            ),
            telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        )
