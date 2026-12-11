"""Site calibration: compute the camera's image-to-ground homography.

On site:
  1. Mark 4-8 points on the road surface spread over the junction (paint dots,
     crosswalk corners, lane-marking ends). Measure their ground positions in
     metres from a chosen origin (junction centre), with tape or RTK-GNSS.
     x points east, y points north.
  2. Write them in a CSV: name,x,y
  3. Run:  python tools/calibrate.py --source 0 --points points.csv --config config.yaml
     Click each point in the CSV order on the live snapshot. Press Enter when done,
     Backspace to undo, Esc to quit.
  4. Draw the analysis zone: click its corners in the second window, Enter to finish.
The tool writes the homography and zone into config.yaml and prints the RMS
reprojection error. Re-measure if it is above 0.3 m.

The snapshot is shown on screen only and is not saved.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from safejunction_edge.geometry import (homography_from_points, reprojection_error,  # noqa: E402
                                        to_ground)


def grab(source):
    import cv2
    cap = cv2.VideoCapture(int(source) if str(source).isdigit() else source)
    for _ in range(10):                      # let auto-exposure settle
        ok, frame = cap.read()
    cap.release()
    if not ok:
        raise SystemExit(f"cannot read a frame from {source!r}")
    return frame


def click_points(frame, names, title):
    import cv2
    pts = []

    def on_mouse(ev, x, y, *_):
        if ev == cv2.EVENT_LBUTTONDOWN and (names is None or len(pts) < len(names)):
            pts.append((x, y))

    cv2.namedWindow(title, cv2.WINDOW_NORMAL)
    cv2.setMouseCallback(title, on_mouse)
    while True:
        img = frame.copy()
        for i, (x, y) in enumerate(pts):
            cv2.circle(img, (x, y), 6, (0, 200, 255), -1)
            label = names[i] if names else str(i + 1)
            cv2.putText(img, label, (x + 8, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)
        if names is None and len(pts) > 1:
            cv2.polylines(img, [np.array(pts, np.int32)], True, (0, 255, 0), 2)
        hint = (f"click: {names[len(pts)]}" if names and len(pts) < len(names)
                else "Enter = done, Backspace = undo, Esc = quit")
        cv2.putText(img, hint, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
        cv2.imshow(title, img)
        k = cv2.waitKey(30) & 0xFF
        if k == 27:
            raise SystemExit("cancelled")
        if k == 8 and pts:
            pts.pop()
        if k == 13 and (names is None or len(pts) == len(names)):
            break
    cv2.destroyWindow(title)
    return pts


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", required=True, help="camera index, RTSP URL or a still image")
    ap.add_argument("--points", required=True, help="CSV with name,x,y in metres")
    ap.add_argument("--config", required=True, help="config.yaml to update")
    a = ap.parse_args(argv)

    with open(a.points, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.reader(f) if r and not r[0].startswith("#")]
    if rows and rows[0][0].lower() == "name":
        rows = rows[1:]
    names = [r[0] for r in rows]
    ground = [(float(r[1]), float(r[2])) for r in rows]
    if len(ground) < 4:
        raise SystemExit("need at least 4 points")

    if Path(a.source).suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}:
        import cv2
        frame = cv2.imread(a.source)
    else:
        frame = grab(a.source)

    img_pts = click_points(frame, names, "calibration points")
    H = homography_from_points(img_pts, ground)
    err = reprojection_error(H, img_pts, ground)
    print(f"RMS reprojection error: {err:.3f} m" + ("  (too high: re-measure)" if err > 0.3 else "  (ok)"))

    zone_px = click_points(frame, None, "analysis zone")
    zone = [[round(float(x), 2), round(float(y), 2)] for x, y in to_ground(H, zone_px)] if len(zone_px) >= 3 else []

    cfg_path = Path(a.config)
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    cfg["homography"] = [[float(v) for v in row] for row in H]
    cfg.setdefault("conflicts", {})["zone"] = zone
    cfg["calibration"] = {"rms_error_m": round(err, 3), "points": len(ground)}
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    print(f"wrote homography and zone ({len(zone)} corners) to {cfg_path}")


if __name__ == "__main__":
    main()
