"""Object detectors. Each returns [(box_xyxy_pixels, sj_class, score), ...].

* HailoDetector: production path on Raspberry Pi 5 + Hailo-8L (AI Kit / AI HAT).
  Needs a YOLO model compiled to .hef with on-chip NMS (Hailo Model Zoo or
  Dataflow Compiler) and the hailo_platform package from HailoRT.
  NOT TESTED in this repo: it is written against the HailoRT 4.x Python API
  and must be checked on a real board (see docs/VALIDATION.md, step 1).
* UltralyticsDetector: CPU/GPU fallback for development and for replaying
  recorded video on a laptop.
"""
from __future__ import annotations

import contextlib

import numpy as np

from . import classes as C


class Detector:
    def detect(self, frame) -> list:
        raise NotImplementedError

    def close(self):
        pass


def _map_class(cls_id: int, class_map) -> int | None:
    table = class_map or C.COCO_MAP
    return table.get(int(cls_id))


class UltralyticsDetector(Detector):
    def __init__(self, model="yolov8n.pt", conf=0.15, imgsz=640, class_map=None, device=None):
        from ultralytics import YOLO
        self.model = YOLO(model)
        self.conf = conf
        self.imgsz = imgsz
        self.class_map = class_map
        self.device = device

    def detect(self, frame):
        res = self.model.predict(frame, conf=self.conf, imgsz=self.imgsz, verbose=False,
                                 device=self.device)[0]
        out = []
        for box, cls_id, score in zip(res.boxes.xyxy.cpu().numpy(), res.boxes.cls.cpu().numpy(),
                                      res.boxes.conf.cpu().numpy()):
            sj = _map_class(cls_id, self.class_map)
            if sj is not None:
                out.append((tuple(float(v) for v in box), sj, float(score)))
        return out


class HailoDetector(Detector):
    def __init__(self, model: str, conf=0.15, class_map=None):
        from hailo_platform import (HEF, ConfigureParams, FormatType, HailoStreamInterface,
                                    InferVStreams, InputVStreamParams, OutputVStreamParams,
                                    VDevice)
        import cv2
        self.cv2 = cv2
        self.conf = conf
        self.class_map = class_map
        self.hef = HEF(model)
        self.device = VDevice()
        params = ConfigureParams.create_from_hef(self.hef, interface=HailoStreamInterface.PCIe)
        self.ng = self.device.configure(self.hef, params)[0]
        in_params = InputVStreamParams.make(self.ng, format_type=FormatType.UINT8)
        out_params = OutputVStreamParams.make(self.ng, format_type=FormatType.FLOAT32)
        info = self.hef.get_input_vstream_infos()[0]
        self.in_name = info.name
        self.in_h, self.in_w = info.shape[0], info.shape[1]
        self._stack = contextlib.ExitStack()
        self._stack.enter_context(self.ng.activate(self.ng.create_params()))
        self.pipe = self._stack.enter_context(InferVStreams(self.ng, in_params, out_params))

    def _letterbox(self, frame):
        h, w = frame.shape[:2]
        s = min(self.in_w / w, self.in_h / h)
        nw, nh = int(round(w * s)), int(round(h * s))
        img = self.cv2.resize(frame, (nw, nh))
        img = self.cv2.cvtColor(img, self.cv2.COLOR_BGR2RGB)
        canvas = np.full((self.in_h, self.in_w, 3), 114, dtype=np.uint8)
        px, py = (self.in_w - nw) // 2, (self.in_h - nh) // 2
        canvas[py:py + nh, px:px + nw] = img
        return canvas, s, px, py

    def detect(self, frame):
        img, s, px, py = self._letterbox(frame)
        res = self.pipe.infer({self.in_name: img[None]})
        # HailoRT on-chip NMS output: per image, a list indexed by class id of
        # arrays (n, 5) = [y_min, x_min, y_max, x_max, score], normalised 0-1.
        per_class = next(iter(res.values()))[0]
        out = []
        for cls_id, arr in enumerate(per_class):
            sj = _map_class(cls_id, self.class_map)
            if sj is None:
                continue
            for y1, x1, y2, x2, score in np.asarray(arr).reshape(-1, 5):
                if score < self.conf:
                    continue
                box = ((x1 * self.in_w - px) / s, (y1 * self.in_h - py) / s,
                       (x2 * self.in_w - px) / s, (y2 * self.in_h - py) / s)
                out.append((box, sj, float(score)))
        return out

    def close(self):
        self._stack.close()
        self.device.release()


def build(cfg: dict) -> Detector:
    d = cfg["detector"]
    if d["type"] == "hailo":
        return HailoDetector(d["model"], d["conf"], d.get("class_map"))
    if d["type"] == "ultralytics":
        return UltralyticsDetector(d["model"], d["conf"], d.get("imgsz", 640), d.get("class_map"),
                                   d.get("device"))
    raise ValueError(f"unknown detector type {d['type']!r}")
