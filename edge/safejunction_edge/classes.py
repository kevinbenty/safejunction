"""Road-user classes shared by the edge app and the server.

The numeric ids are part of the 24-byte event format. Never renumber them;
only append new classes.
"""

PEDESTRIAN = 0
BICYCLE = 1
MOTORCYCLE = 2
CAR = 3
AUTO_RICKSHAW = 4
BUS = 5
TRUCK = 6
UNKNOWN = 15

NAMES = {
    PEDESTRIAN: "pedestrian",
    BICYCLE: "bicycle",
    MOTORCYCLE: "motorcycle",
    CAR: "car",
    AUTO_RICKSHAW: "auto_rickshaw",
    BUS: "bus",
    TRUCK: "truck",
    UNKNOWN: "unknown",
}

# Vulnerable road users: anyone not protected by a vehicle body.
VRU = {PEDESTRIAN, BICYCLE, MOTORCYCLE}

# Bounding-circle radius in metres (half the footprint diagonal, see SIZE below).
RADIUS = {
    PEDESTRIAN: 0.36,
    BICYCLE: 0.95,
    MOTORCYCLE: 1.08,
    CAR: 2.38,
    AUTO_RICKSHAW: 1.52,
    BUS: 5.64,
    TRUCK: 4.67,
    UNKNOWN: 1.68,
}

# Footprint (length, width) in metres, typical for Indian traffic. TTC and PET
# use these oriented rectangles; the circles above are only a fast pre-filter.
SIZE = {
    PEDESTRIAN: (0.5, 0.5),
    BICYCLE: (1.8, 0.6),
    MOTORCYCLE: (2.0, 0.8),
    CAR: (4.4, 1.8),
    AUTO_RICKSHAW: (2.7, 1.4),
    BUS: (11.0, 2.5),
    TRUCK: (9.0, 2.5),
    UNKNOWN: (3.0, 1.5),
}

# COCO-80 ids (stock YOLO models) mapped to SafeJunction classes.
# A stock model has no auto-rickshaw class; it usually labels one "car" or
# "motorcycle". Use a model fine-tuned on Indian traffic (e.g. the IDD dataset)
# and set detector.class_map in the config for production.
COCO_MAP = {0: PEDESTRIAN, 1: BICYCLE, 2: CAR, 3: MOTORCYCLE, 5: BUS, 7: TRUCK}


def name(cls: int) -> str:
    return NAMES.get(cls, "unknown")
