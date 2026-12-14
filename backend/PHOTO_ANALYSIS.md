# Claim photo analysis pilot

The opt-in worker uses [Is It AI DINOv3](https://huggingface.co/oscaritocyber/is-it-ai)
for a staff-only generation score. The publisher describes a noncommercial
project with custom DINOv3 terms. Review the license before wider use.
The default provider remains local metadata. Existing editor tags, fingerprints,
routing, priority and compensation are unchanged. No migration is needed.
The new detector identity can reprocess a backlog. Check staging first.

Version 2 adds a second staff score from four native 256px patches in the
original upload. The worker respects EXIF orientation, composites transparency
onto white and omits the second score for short edges below 384px. It uses
the same ONNX session for both scores. Only the local detector receives
original bytes. The HTTP and vision providers keep receiving bounded JPEGs.
The second score reports possible synthetic detail. It cannot identify a
particular edit, localize damage or verify morphing. Neither score drives
a flag. See the [paired validation](benchmarks/edit_comparison.md#paired-validation).

For the primary score the worker verifies the model SHA-256, processes one 256px view at a time
and averages the logits across up to three resized squares and four native
patches when the short edge is at least 384px. The worker stores
`1 + 9 × sigmoid(mean_logit + 0.132)` rounded to one decimal. This scale ranks
generation evidence. The staff report displays both scores as 11 minus the stored
value, including historical results. On screen, 10/10 means few AI signals and
1/10 means strong AI signals. Neither is a probability of authenticity. Editing can
leave no software tags and benign adjustments can leave tags.

## Local evaluation

From backend with the project's test environment configured, keep weights
and photos outside Git. Use real/, generated/ and edited/ subdirectories
containing the dataset paths in the manifest. Omit --manifest for new data.

```sh
hf download oscaritocyber/is-it-ai model.onnx --revision 428d99a590b8304ca15303595d9bca003b6a605d --local-dir "$HOME/claim-dino"
python -m pip install -r requirements-dinov3.txt
export CLAIM_DINOV3_MODEL_PATH="$HOME/claim-dino/model.onnx"
python -m scripts.benchmark_dinov3 /path/to/photos --manifest benchmarks/detectra_v3_claims.csv
```

Add `--native-original` to reproduce the experimental original-file decisions.
See [edit results](benchmarks/edit_comparison.md) and the earlier
[generation comparison](benchmarks/claim_model_comparison.md).

For the paired set, keep paths below paired_real/ and paired_edit/ and
replace the manifest with benchmarks/paired_validation.csv. Run once with
and once without --native-original. For an API-to-worker test set
TEST_CLAIM_PHOTO_DATASET to the original 300-photo root and set
TEST_POSTGRES_URL to a disposable test database created with schema.sql.
Run `python -m pytest tests/test_claim_photo_worker.py -k dinov3_worker`.
This uses a real ONNX session in the worker subprocess, the first three
manifest entries, a small fallback image and a loopback Bedrock substitute.
Without the dataset variable, it uses two synthetic fixtures.

## Phase 2 results, 14 December 2026

Detectra v3 missed the 90% target. Keep its output experimental and out of
automated claim decisions. The publisher reports 97.0% balanced accuracy on
WildRF-test and 99.4% on its modern-generator evaluation at 0.65.
[Model card](https://huggingface.co/TensorFold/detectra-v1/tree/2bbc31161daa46932e05ee6f96e7016ee817bbde)

| Input | Genuine flagged / 100 | Generated caught / 100 | Edited caught / 100 | Balanced accuracy vs generated | Balanced accuracy vs edited |
| --- | ---: | ---: | ---: | ---: | ---: |
| Worker JPEG | 2 | 0 | 2 | 49.0% | 50.0% |
| Original file, reference resize and crop | 2 | 2 | 3 | 50.0% | 50.5% |

[Per-image manifest and scores](benchmarks/detectra_v3_claims.csv) use the
following pinned Hugging Face datasets. The manifest contains relative paths
and SHA-256 hashes of worker JPEGs. The datasets stay outside Git.

- Real and edited rows use [TristanYan/FraudBench](https://huggingface.co/datasets/TristanYan/FraudBench/tree/27d94c1a4c4b087845f8a8e916473cdd6a5c6011)
  (CC BY-NC-SA 4.0, academic evaluation). Sampled 100 Negative review images
  and 100 DeepFake images across electronics, cell phones and accessories,
  appliances, office products and video games. The edited set uses 100 distinct
  source image paths, cycling through six generators.
- Generated rows use [JoyCN/ai-generated-ecommerce-images](https://huggingface.co/datasets/JoyCN/ai-generated-ecommerce-images/tree/0ede5c4c360e58a1010bd63169abee81e374684d)
  (CC0). Sampled 50 damaged electronics and 50 damaged phone screens.

Sampling used Python 3.12 seed 861 before scoring. The 300 prepared JPEGs
had distinct hashes. Multiple photos can belong to one review. Dataset labels
are taken as supplied. Source and format differences limit generalization.

The worker used prepare_photo_jpeg and DetectraDetector.predict. The original
comparison followed the [reference scorer](https://github.com/ashhart/Detectra/blob/main/eval/score.py)
using the same ONNX weights, bilinear short-edge resize to 440 and a 384 center
crop. Compare raw sigmoid outputs at >= 0.65 before rounding for display.
Balanced accuracy averages genuine specificity and each synthetic group's recall.
Mean local worker preprocessing and inference took 0.519 seconds per photo.

Even selecting the best threshold on these same worker scores only reached
59% for generation and 52.5% for edits. These are optimistic in-sample ceilings,
not validation scores. Reserve fresh product reviews for testing a replacement.

## EC2 trial

Build the current release's intellisupport-backend:prod first. Set
DINOV3_HOST_PATH to the absolute host path of the downloaded ONNX file.
From the repository root use the existing deployment env file and add
`-f docker-compose.dinov3.yml` after `-f docker-compose.prod.yml` with
`--profile claim-photo-processing`. Build claim-photo-worker before starting
the paired API and worker. The override mounts the model read-only on the
worker. Omit the override and recreate both services to return to the default
metadata provider.

On a staging t3.small, measure peak worker memory, CPU credits, retries and
queue latency during concurrent full-size uploads. Keep headroom under the
640 MiB worker limit. If memory is tight, trial a 4 GiB t3.medium and adjust
the container limit based on measurements. Both sizes have two vCPUs.
