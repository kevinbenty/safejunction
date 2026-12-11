"""Image-to-ground geometry.

A homography H (3x3) maps image pixels (u, v) to ground-plane metres (x, y)
for a flat road. It is computed once per site with tools/calibrate.py from
four or more points whose ground positions are measured on site (tape or GNSS).
"""
from __future__ import annotations

import numpy as np


def homography_from_points(img_pts, ground_pts) -> np.ndarray:
    """Least-squares homography (DLT) from >= 4 point pairs."""
    img = np.asarray(img_pts, dtype=float)
    gnd = np.asarray(ground_pts, dtype=float)
    if img.shape != gnd.shape or img.shape[0] < 4 or img.shape[1] != 2:
        raise ValueError("need >= 4 matching (u, v) and (x, y) points")
    rows = []
    for (u, v), (x, y) in zip(img, gnd):
        rows.append([-u, -v, -1, 0, 0, 0, u * x, v * x, x])
        rows.append([0, 0, 0, -u, -v, -1, u * y, v * y, y])
    _, _, vt = np.linalg.svd(np.asarray(rows))
    h = vt[-1].reshape(3, 3)
    return h / h[2, 2]


def to_ground(H: np.ndarray, pts) -> np.ndarray:
    """Map Nx2 pixel points to Nx2 ground points in metres."""
    p = np.asarray(pts, dtype=float).reshape(-1, 2)
    hom = np.hstack([p, np.ones((len(p), 1))]) @ np.asarray(H).T
    return hom[:, :2] / hom[:, 2:3]


def reprojection_error(H, img_pts, ground_pts) -> float:
    """RMS error in metres of the calibration points. Aim for < 0.3 m."""
    d = to_ground(H, img_pts) - np.asarray(ground_pts, dtype=float)
    return float(np.sqrt((d ** 2).sum(axis=1).mean()))


def footpoint(box) -> tuple[float, float]:
    """Ground contact point of a bounding box (x1, y1, x2, y2): bottom centre."""
    x1, _, x2, y2 = box
    return ((x1 + x2) / 2.0, y2)


def point_in_polygon(x: float, y: float, poly) -> bool:
    """Ray-casting test. poly is a list of (x, y) vertices."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi:
            inside = not inside
        j = i
    return inside
