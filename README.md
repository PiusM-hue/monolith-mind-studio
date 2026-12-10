# Monolith Mind — Autonomous Daily YouTube Shorts Studio

Automated 3-pillar short-form video clipping & publishing studio for **Monolith Mind** (`@MonolithMindHQ`), covering **AI & Future**, **Business & Scale**, and **Wealth & Mindset**.

## $0/Month Autonomous Cloud Pipeline
1. **3-Pillar Scout (`august_house/scout.py`):** Discovers fresh high-view long-form podcasts daily across 3 pillars (`ai_future`, `business_scale`, `wealth_mindset`), prevents duplicates via `state/processed_videos.json`, and pulls sync-locked 1440p/4K HLS streams.
2. **Viral Curator (`august_house/curator.py`):** Gemini selects high-retention 30–58s moments with strict pillar relevance, mic-drop endings, color-coded power words, Pixabay B-roll cues, mood rotation, and a **2.5s Climax Teaser** cold open.
3. **Word-Sync & Face-Tracking (`transcribe.py`, `reframe.py`):** Millisecond YouTube `json3` word timestamps, sentence-boundary snapping, and OpenCV face-centered vertical reframing.
4. **v3.5 Cinema Editor (`editor.py`, `broll.py`, `assets_gen.py`):** `1080×1920` Dark Luxury color grade, 2.5s teaser splice, 2-tier authority + hook card, active-word karaoke captions, top-right **Mono [Gold Brain]** badge, HD Pixabay B-roll cutaways, and `-16 LUFS` normalized Mixkit music with sidechain ducking + SFX.
5. **AI Creative Director (`inspector.py`):** Gemini Vision audits 5 keyframes + spoken hooks/endings and rejects clips scoring below `8/10`.
6. **Auto-Publisher (`publisher.py`):** Uploads via Buffer's `tus` API (`uploads.buffer.com/uploads`) and schedules **3 separate YouTube Shorts slots/day** (`13:00`, `17:00`, `21:00 UTC` = `4 PM`, `8 PM`, `12 AM` EAT) + Telegram preview delivery.
