"""REFRAME — Smart Face-Centered Auto-Reframe & Split-Screen/Motion Tracker (OpenCV)."""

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

        # Merge consecutive segments with similar center_x (< 0.05 shift)
        merged: list[ReframeSegment] = []
        for seg in self.segments:
            if merged and abs(merged[-1].center_x_norm - seg.center_x_norm) < 0.05:
                prev = merged[-1]
                merged[-1] = ReframeSegment(
                    start_sec=prev.start_sec,
                    end_sec=seg.end_sec,
                    center_x_norm=round((prev.center_x_norm + seg.center_x_norm) / 2.0, 3),
                    has_face=(prev.has_face or seg.has_face),
                )
            else:
                merged.append(seg)

        # If too many cuts (> 16), pick the dominant cluster instead of averaging two sides into 0.5!
        if len(merged) > 16:
            face_segs = [s for s in merged if s.has_face] or merged
            left_dur = sum(s.end_sec - s.start_sec for s in face_segs if s.center_x_norm < 0.42)
            right_dur = sum(s.end_sec - s.start_sec for s in face_segs if s.center_x_norm > 0.58)
            mid_dur = sum(s.end_sec - s.start_sec for s in face_segs if 0.42 <= s.center_x_norm <= 0.58)

            if left_dur >= right_dur and left_dur >= mid_dur and left_dur > 0:
                target_xs = [s.center_x_norm for s in face_segs if s.center_x_norm < 0.42]
            elif right_dur >= left_dur and right_dur >= mid_dur and right_dur > 0:
                target_xs = [s.center_x_norm for s in face_segs if s.center_x_norm > 0.58]
            else:
                target_xs = [s.center_x_norm for s in face_segs]

            dom_x = round(float(median(target_xs)), 3)
            return f"max(0,min(iw-{out_w},iw*{dom_x:.3f}-{out_w}/2))"

        if len(merged) == 1:
            cx = merged[0].center_x_norm
            return f"max(0,min(iw-{out_w},iw*{cx:.3f}-{out_w}/2))"

        expr = f"max(0,min(iw-{out_w},iw*{merged[-1].center_x_norm:.3f}-{out_w}/2))"
        for seg in reversed(merged[:-1]):
            seg_expr = f"max(0,min(iw-{out_w},iw*{seg.center_x_norm:.3f}-{out_w}/2))"
            expr = f"if(lt(t,{seg.end_sec + time_shift:.2f}),{seg_expr},{expr})"
        return expr


def _detect_faces_wide(gray, frontal_cascade, profile_cascade) -> list[tuple[int, int, int, int]]:
    """Run frontal + profile + flipped profile Haar detection so side-facing speakers aren't missed."""
    faces = frontal_cascade.detectMultiScale(gray, scaleFactor=1.10, minNeighbors=4, minSize=(28, 28))
    if len(faces) > 0:
        return list(faces)

    faces = profile_cascade.detectMultiScale(gray, scaleFactor=1.10, minNeighbors=4, minSize=(28, 28))
    if len(faces) > 0:
        return list(faces)

    # Check horizontally flipped frame for right-facing profiles
    import cv2  # type: ignore

    flipped = cv2.flip(gray, 1)
    h_w = gray.shape[1]
    f_faces = profile_cascade.detectMultiScale(flipped, scaleFactor=1.10, minNeighbors=4, minSize=(28, 28))
    if len(f_faces) > 0:
        return [(h_w - x - fw, y, fw, fh) for (x, y, fw, fh) in f_faces]
    return []


def analyze_face_reframe(
    video_path: Path,
    *,
    duration_sec: float,
    start_offset_sec: float = 0.0,
    sample_fps: float = 2.0,
) -> ReframePlan:
    """Track active speaker face X-position per shot with motion fallback so crops never stall on empty center walls."""
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except Exception:
        return ReframePlan(
            segments=(ReframeSegment(0.0, duration_sec, 0.5, False),),
            face_present_ratio=0.0,
            no_face_windows=((0.0, duration_sec),),
        )

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return ReframePlan(
            segments=(ReframeSegment(0.0, duration_sec, 0.5, False),),
            face_present_ratio=0.0,
            no_face_windows=((0.0, duration_sec),),
        )

    samples: list[tuple[float, float | None, bool, float | None]] = []  # (t_sec, face_cx, is_cut, motion_cx)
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
                motion_cx: float | None = None
                if prev_small is not None and gray.shape == prev_small.shape:
                    abs_diff = cv2.absdiff(gray, prev_small)
                    diff = float(np.mean(abs_diff))
                    if diff > 26.0:
                        is_cut = True
                    else:
                        # Horizontal motion center: finds which side of a split-screen/interview is actually moving
                        col_energy = np.mean(abs_diff, axis=0)
                        total_e = float(np.sum(col_energy))
                        if total_e > 1200.0:
                            xs = np.linspace(0.0, 1.0, len(col_energy))
                            motion_cx = float(np.sum(xs * col_energy) / total_e)
                prev_small = gray

                faces = _detect_faces_wide(gray, frontal_cascade, profile_cascade)
                if faces:
                    x, _y, fw, _fh = max(faces, key=lambda f: f[2] * f[3])
                    # Wider clamp so left/right split-screen speakers are cleanly centered
                    cx_norm = max(0.08, min(0.92, (x + fw / 2.0) / 480.0))
                    samples.append((t_sec, cx_norm, is_cut, motion_cx))
                else:
                    samples.append((t_sec, None, is_cut, motion_cx))
            frame_idx += 1
    except Exception:
        pass
    finally:
        cap.release()

    if not samples:
        return ReframePlan(
            segments=(ReframeSegment(0.0, duration_sec, 0.5, False),),
            face_present_ratio=0.0,
            no_face_windows=((0.0, duration_sec),),
        )

    shots: list[list[tuple[float, float | None, float | None]]] = [[]]
    for t_sec, cx, is_cut, m_cx in samples:
        if is_cut and shots[-1]:
            shots.append([])
        shots[-1].append((t_sec, cx, m_cx))

    segments: list[ReframeSegment] = []
    no_face_windows: list[tuple[float, float]] = []
    last_known_x = 0.5

    for idx, shot in enumerate(shots):
        s_start = shot[0][0]
        s_end = shots[idx + 1][0][0] if idx + 1 < len(shots) else duration_sec
        xs = [cx for _t, cx, _m in shot if cx is not None]
        m_xs = [m for _t, _cx, m in shot if m is not None]

        if xs:
            cx_med = round(float(median(xs)), 3)
            last_known_x = cx_med
            segments.append(ReframeSegment(round(s_start, 2), round(s_end, 2), cx_med, True))
        elif m_xs:
            # No face detected, lock onto the active moving side instead of dead-center wall
            m_med = round(max(0.15, min(0.85, float(median(m_xs)))), 3)
            last_known_x = m_med
            segments.append(ReframeSegment(round(s_start, 2), round(s_end, 2), m_med, False))
            if s_end - s_start >= 2.5:
                no_face_windows.append((round(s_start, 2), round(s_end, 2)))
        else:
            segments.append(ReframeSegment(round(s_start, 2), round(s_end, 2), last_known_x, False))
            if s_end - s_start >= 2.5:
                no_face_windows.append((round(s_start, 2), round(s_end, 2)))

    face_ratio = sum(1 for _t, cx, _c, _m in samples if cx is not None) / max(1, len(samples))
    return ReframePlan(
        segments=tuple(segments),
        face_present_ratio=round(face_ratio, 2),
        no_face_windows=tuple(no_face_windows),
    )
