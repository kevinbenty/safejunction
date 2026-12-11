# Architecture

## Edge pipeline (per frame, 10 Hz)

1. **Frame** from the camera. It lives in memory only and is replaced by the
   next frame. No code path writes it to disk or the network.
2. **Detection**: YOLO on the Hailo-8L returns boxes and classes. The class set
   includes auto-rickshaws, so the model must be fine-tuned on Indian traffic.
3. **Ground projection**: the bottom centre of each box goes through the
   site homography to metres. Everything after this works in real units.
4. **Tracking**: one constant-velocity Kalman filter per road user. Association
   is ByteTrack-style: confident boxes first, then weak boxes for tracks still
   unmatched, which bridges partial occlusion in dense traffic. A track counts
   once it has 3 hits; confirmed tracks give the exposure counts.
5. **Conflicts**:
   * **TTC**: each user is an oriented rectangle (length × width by class,
     heading from velocity). Bounding circles give the earliest possible contact,
     then time is stepped in 50 ms until the rectangles overlap. Circles alone
     flagged cars passing in adjacent opposing lanes; rectangles do not.
   * **PET**: the road is a 1 m grid. When a user enters a cell that another user
     left less than `pet_max` ago, at a crossing angle of 30–150°, that is a PET
     observation.
   * Filters: the faster user must move at least 3 m/s (queues are not
     near-misses), and the midpoint must lie inside the calibrated zone.
   * **Encounters**: one pair can be in conflict for many frames. The minimum
     value is kept and one event is emitted when the encounter ends, followed by
     a 5 s cooldown for that pair.
6. **Record**: 24 bytes (see `events.py`): kind, severity, VRU flag, classes,
   value in ms, speeds, position in decimetres, crossing angle, sequence number
   and CRC-8. About 1 000 events a day is 24 kB a day.
7. **Outbox and uplink**: records go to SQLite first and are deleted only when
   the broker acknowledges them (MQTT QoS 1), so a 4G outage loses nothing.
   Hourly class counts and a heartbeat go the same way.

## Server

* **Ingest** subscribes to `sj/+/+`, decodes and checks CRCs, and inserts with
  `ON CONFLICT DO NOTHING` on (device, time, seq), so re-sent messages are
  harmless. Sequence gaps are counted per device as lost records.
* **Database**: junctions, devices, events, counts, interventions. Plain
  PostgreSQL is enough for a 50-junction pilot (about 20 million rows a year at
  1 000 events per junction per day). TimescaleDB can be added later.
* **Statistics**: rates are conflicts per 1 000 road users with Poisson
  confidence intervals. Before/after uses the rate ratio with an exact
  conditional binomial test. With control junctions it also reports the ratio
  of rate ratios, which removes city-wide trends such as monsoon, festivals or
  school holidays.
* **API** (FastAPI, bearer token) and a static dashboard: ranking, heatmap,
  conflict pairs, daily rate with intervention markers, before/after tool and
  box health.

## Privacy by design

* No image, plate, face or cross-junction identifier ever leaves the box. Track
  ids are not transmitted.
* The calibration tool shows the snapshot on screen and does not save it.
* Each box can only publish to its own MQTT topics (broker ACL), over TLS.
* The record format is public (`events.py`), so anyone can audit what is sent.

## Known limits

* Flat-ground homography: steep or curved roads need several planes.
* Bottom-centre ground points are biased for tall vehicles seen from the side.
  Mount the camera at 6 m or higher, looking down.
* Constant-velocity TTC misses intent (a driver about to brake). Thresholds come
  from the literature and must be validated locally (docs/VALIDATION.md).
* Night and heavy rain reduce detection. Check counts against manual counts in
  those conditions before trusting rates.
