# Edited product photos, 14 December 2026

The staff generation score uses the worker JPEG and all views. The opt-in worker now displays a separate original-patch score for staff.
Keep it out of automated routing. No detector here establishes fraud.

[Scores](edit_scores.csv) join to the [300-image manifest](detectra_v3_claims.csv)
by prepared JPEG SHA-256. Each row below scores all 300. Edit accuracy is
(100 − genuine flagged + edits detected) / 200. The 100 generated images
are a separate check. No images carry an explicit morph label, so this
study cannot measure morph detection. See [dataset details](../PHOTO_ANALYSIS.md).

| Model and input | Genuine flagged | Edits detected | Generated detected | Edit accuracy |
| --- | ---: | ---: | ---: | ---: |
| DINOv3 original, native patches | 12 | 64 | 92 | 76.0% |
| DINOv3 original, all views | 6 | 54 | 92 | 74.0% |
| DINOv3 worker, all views | 6 | 43 | 92 | 68.5% |
| DINOv3 worker, native patches | 14 | 49 | 92 | 67.5% |
| AuthentiLens B0 worker | 70 | 78 | 77 | 54.0% |
| Claim integrity v9 worker, center only | 0 | 8 | 20 | 54.0% |
| Claim integrity v5 worker | 1 | 4 | 56 | 51.5% |
| Detectra v3 worker (previous) | 2 | 2 | 0 | 50.0% |

DINOv3 uses mean logits at −0.132. Native uses only the four 256px crops
at 30% and 70% of the available offsets along each axis. All views adds
resized squares. Using this generation threshold for edits is exploratory.
The best variant was selected on this sample. It missed 36 edits and
doubled false positives compared with the worker. All genuine files were
JPEG. The native variant flagged 27/34 JPEG and 37/66 PNG edits. File
format and generator effects may confound results.

The other new models were screened locally on CPU with the same prepared
JPEGs. [AuthentiLens](https://huggingface.co/iamgarvit/authentilens-weights/tree/f6cbed5c90a5b2a1f7919a1794ae50d1228ad0eb)
uses the EfficientNet-B0 classifier alone, 224 square, ImageNet normalization,
class 0 at 0.5. [Claim integrity](https://huggingface.co/obuladinnesai/claim-photo-integrity-detector-v5/tree/14cfe90af4cfed26e9cad7e860c389f0c617203d)
v5 uses ViT, 224 square, 0.5 mean and standard deviation, class 1 at 0.5.
The v9 LocNet screen used one 512 center crop, JPEG quality 90 and the
full-image cutoff 4.19133. It can miss off-center edits and does not
evaluate full localization. Local peaks were 356, 803 and 705 MiB,
respectively. No EC2 throughput claim for these three.

## EC2 verification

Current t3.small, disposable container limited to 0.85 CPU and 440 MiB,
one ONNX Runtime thread. Original-file native scoring took 224.32 seconds
for all 300 (0.748 seconds per photo, peak process RSS 258.3 MiB), including
decode, excluding download, verification and load. The server ran only
the four native crops. The benchmark CLI also prepares and verifies worker JPEGs.
The combined two-score worker has not been load tested on EC2.
Every decision matched locally. SHA-256 of one byte per prediction in
manifest order was f4adfa36c5544b9d7d690adfc4368ad7a302af487d2b8395328ca4856364fe8f.
The [earlier worker-input EC2 test](claim_model_comparison.md) measured
1.176 seconds and 325.3 MiB. The production app remained unchanged.

## Paired validation

[200 fresh images](paired_validation.csv) from the same
[FraudBench revision](https://huggingface.co/datasets/TristanYan/FraudBench/tree/27d94c1a4c4b087845f8a8e916473cdd6a5c6011)
use 100 source reviews across 12 categories outside the first benchmark.
Each Positive photo is paired with one DeepFake counterpart by category,
review and filename. The generator cycles through the six available models.
See the [dataset paper](https://arxiv.org/abs/2605.08820) for label context.
All 500 prepared JPEG hashes were distinct. Inputs use the same frozen weights
and 0.5 strength cutoff, before rounding. No training on either sample.

| Test | Genuine flagged | Edits detected | Balanced accuracy |
| --- | ---: | ---: | ---: |
| Fresh pairs, worker JPEG | 20/100 | 30/100 | 55.0% |
| Fresh pairs, native patches | 23/100 | 44/100 | 60.5% |
| Both files within 5 MiB, worker JPEG | 16/84 | 27/84 | 56.5% |
| Both files within 5 MiB, native patches | 20/84 | 43/84 | 63.7% |

Offline benchmarks include 16 oversized files in each dataset. No upload
limits were changed. The patch score ranked the edit above its own source
in 81 pairs, compared with 68 for the JPEG score. This comparison needs a
known source image and is not single-upload accuracy. The patch score missed
56 edits and flagged 23 originals. It remains experimental. Category,
damage, file format and compression can affect the results. Use a fresh
test split if tuning a future model. No morph ground truth is available.
