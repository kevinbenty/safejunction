"""The 24-byte conflict record: the only data about road users that leaves a box.

It carries no image, no plate, no face and no track id that could follow a
person across junctions. Positions are relative to the junction's own origin.

Layout, little-endian, 24 bytes:

  off size field
   0   1   version            (1)
   1   1   flags              bit0 kind (0 TTC, 1 PET); bit1-2 severity; bit3 VRU
   2   2   device_id
   4   4   unix time, seconds
   8   2   milliseconds        0-999
  10   1   class of user A     (classes.py)
  11   1   class of user B
  12   2   TTC or PET, ms
  14   1   speed A, units of 0.2 m/s (max 51 m/s)
  15   1   speed B
  16   2   x, decimetres (signed)
  18   2   y, decimetres (signed)
  20   1   angle between headings, degrees 0-180
  21   2   sequence number      (wraps at 65536; lets the server spot gaps)
  23   1   CRC-8 of bytes 0-22
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

from .conflicts import Event

VERSION = 1
FMT = "<BBHIHBBHBBhhBHB"
SIZE = struct.calcsize(FMT)
assert SIZE == 24


def crc8(data: bytes, poly: int = 0x07) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ poly) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def _clip(v, lo, hi):
    return max(lo, min(hi, v))


def encode(ev: Event, device_id: int, seq: int) -> bytes:
    flags = (ev.kind & 1) | ((ev.severity & 3) << 1) | ((1 if ev.vru else 0) << 3)
    sec = int(ev.ts)
    ms = int(round((ev.ts - sec) * 1000))
    if ms == 1000:
        sec, ms = sec + 1, 0
    body = struct.pack(
        FMT[:-1],
        VERSION, flags, device_id & 0xFFFF, sec & 0xFFFFFFFF, ms,
        ev.cls_a & 0xFF, ev.cls_b & 0xFF,
        _clip(int(round(ev.value * 1000)), 0, 65535),
        _clip(int(round(ev.speed_a / 0.2)), 0, 255),
        _clip(int(round(ev.speed_b / 0.2)), 0, 255),
        _clip(int(round(ev.x * 10)), -32768, 32767),
        _clip(int(round(ev.y * 10)), -32768, 32767),
        _clip(int(round(ev.angle)), 0, 180),
        seq & 0xFFFF,
    )
    return body + bytes([crc8(body)])


@dataclass
class Record:
    device_id: int
    seq: int
    event: Event


def decode(buf: bytes) -> Record:
    if len(buf) != SIZE:
        raise ValueError(f"record must be {SIZE} bytes, got {len(buf)}")
    if crc8(buf[:-1]) != buf[-1]:
        raise ValueError("CRC mismatch")
    (ver, flags, dev, sec, ms, ca, cb, val, sa, sb, x, y, ang, seq, _crc) = struct.unpack(FMT, buf)
    if ver != VERSION:
        raise ValueError(f"unsupported record version {ver}")
    ev = Event(ts=sec + ms / 1000.0, kind=flags & 1, value=val / 1000.0,
               severity=(flags >> 1) & 3, cls_a=ca, cls_b=cb,
               speed_a=sa * 0.2, speed_b=sb * 0.2, x=x / 10.0, y=y / 10.0, angle=float(ang))
    return Record(dev, seq, ev)


def decode_batch(payload: bytes) -> list[Record]:
    """An uplink message is a concatenation of records."""
    if len(payload) % SIZE:
        raise ValueError("payload length is not a multiple of 24")
    return [decode(payload[i:i + SIZE]) for i in range(0, len(payload), SIZE)]
