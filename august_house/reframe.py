"""REFRAME — Smart Face-Centered Auto-Reframe & Whiteboard/No-Face Detector (OpenCV)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from statistics import median


@dataclass(frozen=True)
class ReframeSegment:
    start_sec: float
    end_sec: float
    center_x_norm: float  # 0.0 (left) .. 1.0 (right), 0.5 = center
    has_face: bool


@dataclass(frozen=True)
class ReframePlan:
    segments: tuple[ReframeSegment, ...]
    face_present_ratio: float
    no_face_windows: tuple[tuple[float, float], ...]

    def build_crop_x_expr(self, out_w: int, *, time_shift: float = 0.0) -> str:
        """Build a piecewise ffmpeg crop x-expression locking onto speaker faces per scene."""
        if not self.segments:
            return f"(iw-{out_w})/2"

        # Merge consecutive segments with similar center_x (< 0.04 shift) to keep filter compact
        merged: list[ReframeSegment] = []
        for seg in self.segments:
            if merged and abs(merged[-1].center_x_norm - seg.center_x_norm) < 0.04:
                prev = merged[-1]
                merged[-1] = ReframeSegment(
                    start_sec=prev.start_sec,
                    end_sec=seg.end_sec,
                    center_x_norm=round((prev.center_x_norm + seg.center_x_norm) / 2.0, 3),
                    has_face=(prev.has_face or seg.has_face),
                )
            else:
                merged.append(seg)

        # Cap expression complexity at 16 pieces for rock-solid ffmpeg parsing
        if len(merged) > 16:
            med_x = round(median(s.center_x_norm for s in merged), 3)
            return f"max(0,min(iw-{out_w},iw*{med_x:.3f}-{out_w}/2))"

        if len(merged) == 1:
            cx = merged[0].center_x_norm
            return f"max(0,min(iw-{out_w},iw*{cx:.3f}-{out_w}/2))"

        # Build nested if(lt(t, end + time_shift), expr_i, ...)
        expr = f"max(0,min(iw-{out_w},iw*{merged[-1].center_x_norm:.3f}-{out_w}/2))"
        for seg in reversed(merged[:-1]):
            seg_expr = f"max(0,min(iw-{out_w},iw*{seg.center_x_norm:.3f}-{out_w}/2))"
            expr = f"if(lt(t,{seg.end_sec + time_shift:.2f}),{seg_expr},{expr})"
        return expr


def analyze_face_reframe(
    video_path: Path,
    *,
    duration_sec: float,
    start_offset_sec: float = 0.0,
    sample_fps: float = 2.0,
) -> ReframePlan:
    """Track active speaker face X-position per shot so heads are NEVER chopped off edges."""
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except Exception:
        return ReframePlan(
            segments=(ReframeSegment(0.0, duration_sec, 0.5, True),),
            face_present_ratio=1.0,
            no_face_windows=(),
        )

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return ReframePlan(
            segments=(ReframeSegment(0.0, duration_sec, 0.5, True),),
            face_present_ratio=1.0,
            no_face_windows=(),
        )

    samples: list[tuple[float, float | None, bool]] = []  # (t_sec, face_cx_norm, is_scene_cut)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        if fps <= 1.0 or fps > 120.0:
            fps = 24.0
        step = max(1, int(round(fps / sample_fps)))

        frontal_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        profile_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")

        prev_small = None
        frame_idx = 0

        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            raw_t = frame_idx / fps
            t_sec = raw_t - start_offset_sec
            if t_sec > duration_sec + 0.5:
                break
            if t_sec >= 0.0 and frame_idx % step == 0:
                h, w = frame.shape[:2]
                scale = 480.0 / max(1, w)
                small = cv2.resize(frame, (480, max(1, int(h * scale))))
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

                is_cut = False
                if prev_small is not None and gray.shape == prev_small.shape:
                    diff = float(np.mean(cv2.absdiff(gray, prev_small)))
                    if diff > 26.0:
                        is_cut = True
                prev_small = gray

                faces = frontal_cascade.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=5, minSize=(36, 36))
                if len(faces) == 0:
                    faces = profile_cascade.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=5, minSize=(36, 36))

                if len(faces) > 0:
                    x, _y, fw, _fh = max(faces, key=lambda f: f[2] * f[3])
                    cx_norm = max(0.22, min(0.78, (x + fw / 2.0) / 480.0))
                    samples.append((t_sec, cx_norm, is_cut))
                else:
                    samples.append((t_sec, None, is_cut))
            frame_idx += 1
    except Exception:
        pass
    finally:
        cap.release()

    if not samples:
        return ReframePlan(
            segments=(ReframeSegment(0.0, duration_sec, 0.5, True),),
            face_present_ratio=1.0,
            no_face_windows=(),
        )

    # Group samples into contiguous shots separated by scene cuts
    shots: list[list[tuple[float, float | None]]] = [[]]
    for t_sec, cx, is_cut in samples:
        if is_cut and shots[-1]:
            shots.append([])
        shots[-1].append((t_sec, cx))

    segments: list[ReframeSegment] = []
    no_face_windows: list[tuple[float, float]] = []
    last_known_x = 0.5

    for idx, shot in enumerate(shots):
        s_start = shot[0][0]
        s_end = shots[idx + 1][0][0] if idx + 1 < len(shots) else duration_sec
        xs = [cx for _t, cx in shot if cx is not None]
        if xs:
            cx_med = round(float(median(xs)), 3)
            last_known_x = cx_med
            segments.append(ReframeSegment(round(s_start, 2), round(s_end, 2), cx_med, True))
        else:
            segments.append(ReframeSegment(round(s_start, 2), round(s_end, 2), last_known_x, False))
            if s_end - s_start >= 2.5:
                no_face_windows.append((round(s_start, 2), round(s_end, 2)))

    face_ratio = sum(1 for _t, cx, _c in samples if cx is not None) / max(1, len(samples))
    return ReframePlan(
        segments=tuple(segments),
        face_present_ratio=round(face_ratio, 2),
        no_face_windows=tuple(no_face_windows),
    )
