"""Frame sources. Frames live only in memory and are dropped after detection."""
from __future__ import annotations

import time


class VideoSource:
    """USB/CSI camera (integer uri), RTSP URL, or a video file.

    Yields (t, wall_ts, frame): t is a monotonic clock in seconds for the maths,
    wall_ts is unix time for stamping events. For a file, both come from the
    file's own frame rate, starting at `start_ts`, so a replay is repeatable.
    """

    def __init__(self, uri, fps: float = 10, width=None, height=None, start_ts=None):
        import cv2
        self.cv2 = cv2
        self.uri = uri
        self.fps = fps
        self.is_file = isinstance(uri, str) and not uri.startswith(("rtsp://", "http://", "https://"))
        self.cap = cv2.VideoCapture(int(uri) if str(uri).isdigit() else uri)
        if not self.cap.isOpened():
            raise RuntimeError(f"cannot open video source {uri!r}")
        if width and height and not self.is_file:
            self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self.start_ts = start_ts if start_ts is not None else time.time()

    def __iter__(self):
        cv2 = self.cv2
        if self.is_file:
            src_fps = self.cap.get(cv2.CAP_PROP_FPS) or 25.0
            step = max(1, round(src_fps / self.fps))
            idx = 0
            while True:
                ok, frame = self.cap.read()
                if not ok:
                    return
                if idx % step == 0:
                    t = idx / src_fps
                    yield t, self.start_ts + t, frame
                idx += 1
        else:
            period = 1.0 / self.fps
            next_t = time.monotonic()
            fails = 0
            while True:
                ok, frame = self.cap.read()
                if not ok:
                    fails += 1
                    if fails > 50:
                        raise RuntimeError("camera stopped delivering frames")
                    time.sleep(0.1)
                    continue
                fails = 0
                now = time.monotonic()
                if now < next_t:
                    continue            # drain the buffer so we always use a fresh frame
                next_t = now + period
                yield now, time.time(), frame

    def close(self):
        self.cap.release()
