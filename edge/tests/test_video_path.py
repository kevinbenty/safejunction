"""Exercise the camera/video branch of main.run with a generated video and a
stub detector (thresholding coloured blocks), so no model is needed."""
import copy

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from safejunction_edge import classes as C  # noqa: E402
from safejunction_edge import config as cfgmod  # noqa: E402
from safejunction_edge import detectors  # noqa: E402
from safejunction_edge.events import decode_batch  # noqa: E402
from safejunction_edge.main import run  # noqa: E402
from safejunction_edge.uplink import read_file_uplink  # noqa: E402

PX_PER_M = 10.0          # top-down camera: 10 px per metre, origin at image centre
W = H = 600


class BlobDetector(detectors.Detector):
    def detect(self, frame):
        out = []
        for colour, cls in (((0, 0, 255), C.CAR), ((255, 0, 0), C.MOTORCYCLE)):
            mask = cv2.inRange(frame, np.array(colour) - 60, np.array(colour) + 60)
            n, _, st, _ = cv2.connectedComponentsWithStats(mask)
            for i in range(1, n):
                x, y, w, h, area = st[i]
                if area > 20:
                    out.append(((x, y, x + w, y + h), cls, 0.9))
        return out


def make_video(path, seconds=8, fps=25):
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (W, H))
    for k in range(seconds * fps):
        t = k / fps
        img = np.zeros((H, W, 3), np.uint8)
        # car eastbound along y=0 at 10 m/s, motorcycle northbound along x=0 at 10 m/s,
        # timed to arrive at the centre together
        cx = -40 + 10 * t
        my = -40 + 10 * t
        cpx, cpy = W / 2 + cx * PX_PER_M, H / 2
        mpx, mpy = W / 2, H / 2 - my * PX_PER_M
        cv2.rectangle(img, (int(cpx - 22), int(cpy - 9 - 9)), (int(cpx + 22), int(cpy + 9 - 9)), (0, 0, 255), -1)
        cv2.rectangle(img, (int(mpx - 4), int(mpy - 10 - 10)), (int(mpx + 4), int(mpy + 10 - 10)), (255, 0, 0), -1)
        vw.write(img)
    vw.release()


def test_video_file_branch(tmp_path, monkeypatch):
    video = tmp_path / "v.avi"
    make_video(video)
    monkeypatch.setattr(detectors, "build", lambda cfg: BlobDetector())
    cfg = copy.deepcopy(cfgmod.DEFAULTS)
    cfg["source"] = {"type": "file", "uri": str(video), "fps": 10, "start_ts": 1767225600}
    # pixels -> metres: x = (u - 300)/10, y = (300 - v)/10. Boxes' bottom centres are
    # drawn offset so the footpoint lands on the object's centre line.
    cfg["homography"] = np.array([[0.1, 0, -30.0], [0, -0.1, 30.0], [0, 0, 1.0]])
    cfg["uplink"].update(type="file", path=str(tmp_path / "up.bin"), outbox_db=str(tmp_path / "ob.sqlite"))
    pipe = run(cfg)
    assert sum(pipe.tracker.users_seen.values()) == 2
    recs = [r for t, p in read_file_uplink(str(tmp_path / "up.bin")) if t.endswith("/events")
            for r in decode_batch(p)]
    assert recs, "the two users meet head-on at the centre: expected a conflict"
    e = recs[0].event
    assert {e.cls_a, e.cls_b} == {C.CAR, C.MOTORCYCLE}
    assert abs(e.speed_a - 10) < 1.5 and abs(e.speed_b - 10) < 1.5
    assert abs(e.x) < 4 and abs(e.y) < 4
