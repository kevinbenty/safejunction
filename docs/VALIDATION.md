# Validation plan (before a city relies on the numbers)

The software is tested against synthetic data. These steps check it against
reality. Each has a pass criterion; do not skip to the next step until it passes.

## 1. Hailo pipeline on the board (week 1)

* Compile the chosen YOLO model to `.hef` with on-chip NMS (Hailo Model Zoo).
* Run `detectors.HailoDetector` on 10 test images and compare boxes with the
  Ultralytics version of the same model.
* **Pass**: same detections within 2 px and score within 0.05; the full pipeline
  sustains 10 fps for 24 hours at below 80 °C in the enclosure.

## 2. Detection on Indian traffic (weeks 1–4)

* Fine-tune on the India Driving Dataset (IDD) plus about 2 000 labelled frames
  from the pilot cameras (blur faces and plates before labelling).
* **Pass**: mAP@0.5 ≥ 0.7 overall and recall ≥ 0.85 for pedestrians,
  motorcycles and auto-rickshaws on a held-out set from the pilot junctions,
  by day and at night.

## 3. Counts and speeds (weeks 3–5)

* At 3 junctions, compare the hourly counts with manual counts (2 hours, peak and
  off-peak), and the speeds with a radar gun or a GNSS test vehicle.
* **Pass**: counts within 10%, and speeds within 1.5 m/s for 90% of samples.
  If counts are off, the rates are off by the same amount.

## 4. Conflicts against trained observers (weeks 4–8)

* Record 20 hours of video at 3 junctions on an offline laptop, with the
  city's permission and signs at the site. Delete it after the study.
* Two trained observers mark conflicts with the Swedish Traffic Conflict
  Technique, independently. Run the pipeline on the same video
  (`source.type: file`).
* **Pass**: SafeJunction finds ≥ 80% of the conflicts both observers agree on,
  and ≥ 70% of its severe events are confirmed by an observer.
* Tune `ttc_max`, `pet_max` and `min_speed` on half the hours, and report the
  result on the other half.

## 5. Conflicts against crashes (months 3–12)

* Correlate the junction ranking with 3–5 years of police crash records (FIR
  data) for the pilot junctions.
* **Pass**: positive rank correlation (Spearman) between severe conflicts per
  1 000 users and injury crashes per year. With 50 junctions, ρ ≥ 0.3 is the
  minimum useful result.

## 6. First intervention study (months 4–12)

* Pick 5 high-risk junctions for low-cost fixes and 5 similar ones as controls.
  Record 8 weeks before and 8 weeks after, leaving out the works period.
* Report the ratio of rate ratios with its 95% CI from the dashboard.
