"""Evaluate generation scores on real/, generated/ and optional edited/ photos."""

import argparse
import csv
from hashlib import sha256
from pathlib import Path
from statistics import fmean
from time import perf_counter

from app.claim_dinov3 import DinoV3Detector
from app.claim_photo_export import prepare_photo_jpeg
from app.config import settings


def samples(dataset, manifest):
    if manifest:
        with manifest.open(newline="", encoding="utf8") as stream:
            for row in csv.DictReader(stream):
                label = row["label"]
                group = {"paired_real": "real", "paired_edit": "edited"}.get(label, label)
                relative = row.get("dataset_path") or row["path"]
                yield group, dataset / label / relative, row["worker_jpeg_sha256"]
        return
    for label in ("real", "generated", "edited"):
        for path in sorted((dataset / label).rglob("*")):
            if path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                yield label, path, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--manifest", type=Path, help="Check worker hashes and preserve CSV order")
    parser.add_argument("--native-original", action="store_true",
                        help="Experimental four-patch test on original files only")
    args = parser.parse_args()
    model = DinoV3Detector(settings.claim_dinov3_model_path)
    seen = set()
    positives = {"real": [], "generated": [], "edited": []}
    decisions = sha256()
    started = perf_counter()
    for label, path, expected in samples(args.dataset, args.manifest):
        data = path.read_bytes()
        jpeg = prepare_photo_jpeg(data)
        digest = sha256(jpeg).hexdigest()
        if expected and digest != expected:
            parser.error(f"Prepared image differs from manifest at {path}")
        if digest in seen:
            parser.error(f"Repeated prepared image at {path}")
        seen.add(digest)
        if args.native_original:
            strength = model.native_strength(data)
            if strength is None:
                parser.error(f"Too small for four native crops at {path}")
            positive = strength >= 0.5
        else:
            positive = model.predict(jpeg) >= 0.5
        positives[label].append(positive)
        decisions.update(bytes([positive]))

    if not positives["real"] or not (positives["generated"] or positives["edited"]):
        parser.error("Supply genuine photos and at least one synthetic group")
    for label, values in positives.items():
        if values:
            print(f"{label}: {sum(values)}/{len(values)} flagged")
            if label != "real":
                accuracy = (1 - fmean(positives["real"]) + fmean(values)) / 2
                print(f"Balanced accuracy vs real: {accuracy:.1%}")
    print(f"Decision SHA-256: {decisions.hexdigest()}")
    print(f"Elapsed including verification: {(perf_counter() - started) / len(seen):.3f}s/photo")


if __name__ == "__main__":
    main()
