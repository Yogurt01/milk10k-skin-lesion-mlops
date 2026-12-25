"""Load generator for the drift demo: POST /predict at a fixed rate in two phases (extensions design §2.8).

Phase `reference-like`: the 479 MILK10k test lesions of the main project (MILK10K_DATA_DIR, the prepared dataset of
its full parity test), the dermoscopic and the clinical image, their real metadata from test_metadata.csv.
Phase `shifted`: the HAM10000 images of the sample package (DP_DATA_DIR/<dataset>), dermoscopic only, sex and age
from the package metadata, the site left out (optional, sent as missing) and fitzpatrick_type=3: a stated
placeholder, because HAM10000 has no skin type and the API requires one. Images whose sex is empty (47 of 10,015) are
left out, because the API requires sex.

No image is chosen by its prediction: each phase takes its images in a fixed shuffled order (seed 7) and starts again
from the first after the last. At most 2 requests are in flight (the API's prediction slots). Per phase, the script
prints the status codes, the predicted class counts and the PSI of the whole phase against the reference (the same
smoothed measure as the Flink job), as a cross-check of the dashboard. Standard library only.

    python events/loadgen.py --phase reference-like --minutes 10 --phase shifted --minutes 10
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

CLASSES = ("AKIEC", "BCC", "BEN_OTH", "BKL", "DF", "INF", "MAL_OTH", "MEL", "NV", "SCCKA", "VASC")
METADATA = ("age_approx", "sex", "anatomical_site_general", "fitzpatrick_type")
PLACEHOLDER_FITZPATRICK = "3"
SEED = 7


def milk10k_requests(data_dir: Path) -> list[tuple[dict, dict[str, Path]]]:
    with open(data_dir / "test_metadata.csv", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for row in rows:
        form = {k: str(row[k]).strip() for k in METADATA if str(row.get(k) or "").strip()}
        files = {"derm_image": data_dir / row["derm_image_path"]}
        clinical = row.get("clinical_image_path", "").strip()
        if clinical and (data_dir / clinical).is_file():
            files["clinical_image"] = data_dir / clinical
        out.append((form, files))
    return out


def ham10000_requests(package_dir: Path) -> list[tuple[dict, dict[str, Path]]]:
    with open(package_dir / "isic_metadata_collection66.csv", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for row in rows:
        if not row["sex"].strip():
            continue  # the API requires sex
        form = {"sex": row["sex"].strip(), "fitzpatrick_type": PLACEHOLDER_FITZPATRICK}
        if row["age_approx"].strip():
            form["age_approx"] = row["age_approx"].strip()
        out.append((form, {"derm_image": package_dir / "images" / f"{row['isic_id']}.jpg"}))
    return out


def shuffled(requests: list, seed: int = SEED) -> list:
    order = list(requests)
    random.Random(seed).shuffle(order)
    return order


def multipart(form: dict, files: dict[str, Path]) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for key, value in form.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    for key, path in files.items():
        head = (f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="{key}.jpg"\r\n'
                "Content-Type: image/jpeg\r\n\r\n")  # fmt: skip
        parts.append(head.encode() + path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def psi(counts: dict[str, int], reference: dict[str, int], smoothing: float = 0.5) -> float:
    def smooth(c):
        total = sum(c.values()) + smoothing * len(CLASSES)
        return {k: (c.get(k, 0) + smoothing) / total for k in CLASSES}

    p, q = smooth(counts), smooth(reference)
    return sum((p[k] - q[k]) * math.log(p[k] / q[k]) for k in CLASSES)


def read_reference(path: Path) -> dict[str, int]:
    lines = [line for line in path.read_text().splitlines() if not line.startswith("#")]
    return {row["class"]: int(row["count"]) for row in csv.DictReader(lines)}


def run_phase(name: str, requests: list, minutes: float, rate: float, url: str, in_flight: int) -> dict:
    statuses, classes, lock = Counter(), Counter(), threading.Lock()
    slots = threading.Semaphore(in_flight)

    def send(form, files):
        try:
            body, content_type = multipart(form, files)
            req = urllib.request.Request(url, data=body, headers={"Content-Type": content_type}, method="POST")
            with urllib.request.urlopen(req, timeout=60) as resp:
                answer = json.loads(resp.read())
                with lock:
                    statuses[resp.status] += 1
                    classes[answer["diagnosis"]] += 1
        except urllib.error.HTTPError as exc:
            with lock:
                statuses[exc.code] += 1
        except Exception as exc:  # connection refused, timeout
            with lock:
                statuses[type(exc).__name__] += 1
        finally:
            slots.release()

    started = time.monotonic()
    print(f"{datetime.now(UTC):%H:%M:%S} phase {name}: start ({len(requests)} images, {rate}/s, {minutes} min)",
          flush=True)  # fmt: skip
    sent = 0
    with ThreadPoolExecutor(max_workers=in_flight) as pool:
        while time.monotonic() - started < minutes * 60:
            due = started + sent / rate
            time.sleep(max(0.0, due - time.monotonic()))
            slots.acquire()  # at most `in_flight` requests at once
            pool.submit(send, *requests[sent % len(requests)])
            sent += 1
    print(f"{datetime.now(UTC):%H:%M:%S} phase {name}: end, {sent} sent, statuses {dict(statuses)}", flush=True)
    return {"phase": name, "sent": sent, "statuses": dict(statuses), "classes": dict(classes)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--phase", action="append", choices=("reference-like", "shifted"), required=True)
    parser.add_argument("--minutes", action="append", type=float, required=True)
    parser.add_argument("--rate", type=float, default=1.0, help="requests per second")
    parser.add_argument("--in-flight", type=int, default=2)
    parser.add_argument("--url", default="http://127.0.0.1:8000/predict")
    parser.add_argument("--dataset", default="isic2018_task3_train")
    parser.add_argument(
        "--reference", type=Path, default=Path(__file__).resolve().parents[1] / "reference" / "prediction_reference.csv"
    )
    parser.add_argument("--summary", type=Path, help="write the per-phase results as JSON")
    args = parser.parse_args(argv)
    if len(args.phase) != len(args.minutes):
        parser.error("give one --minutes per --phase")
    sources = {}
    if "reference-like" in args.phase:
        if not os.environ.get("MILK10K_DATA_DIR"):
            parser.error("set MILK10K_DATA_DIR to the prepared MILK10k dataset (test_metadata.csv)")
        sources["reference-like"] = shuffled(milk10k_requests(Path(os.environ["MILK10K_DATA_DIR"])))
    if "shifted" in args.phase:
        if not os.environ.get("DP_DATA_DIR"):
            parser.error("set DP_DATA_DIR (dataplatform/.env)")
        sources["shifted"] = shuffled(ham10000_requests(Path(os.environ["DP_DATA_DIR"]) / args.dataset))
    reference = read_reference(args.reference)
    results = []
    for name, minutes in zip(args.phase, args.minutes, strict=True):
        result = run_phase(name, sources[name], minutes, args.rate, args.url, args.in_flight)
        result["psi_whole_phase"] = psi(result["classes"], reference)
        n = sum(result["classes"].values())
        shares = {c: round(result["classes"].get(c, 0) / n, 4) for c in CLASSES} if n else {}
        print(f"phase {name}: {n} predictions, PSI of the whole phase {result['psi_whole_phase']:.4f}; shares {shares}",
              flush=True)  # fmt: skip
        results.append(result)
    if args.summary:
        args.summary.write_text(json.dumps(results, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
