# Pretrained claim photo detector comparison

**Is It AI (DINOv3) classified 229 of 300 photos correctly.** It achieved
80.75% balanced accuracy and 76.33% overall accuracy. It flagged six genuine
images and missed 57 of 100 edits. The authors describe the project as
noncommercial and publish the weights under the custom DINOv3 license.
[Model card](https://huggingface.co/oscaritocyber/is-it-ai)

For a research demo, evaluate the model-only score as a staff review aid.
The best Apache 2.0 model here reached 62% balanced accuracy. No model
met 90% across the combined task. Extra memory alone cannot correct missed edits.

## Same 300 worker JPEGs

Each category has 100 photos. The first count is false positives. Higher
counts in the next two columns mean more synthetic evidence detected.
Balanced accuracy weights real and synthetic equally, splitting synthetic
weight equally between fully generated and edited photos. Overall accuracy
divides correct decisions by 300. Always predicting synthetic gets 66.67%
overall but only 50% balanced accuracy on this sample.

| Model | Model card license | Genuine flagged | Generated detected | Edits detected | Overall | Balanced | Local peak MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Is It AI DINOv3 | DINOv3 | 6 | 92 | 43 | 76.33% | 80.75% | 185 |
| MetaProof v3 | CC BY-NC-SA 4.0 | 2 | 58 | 22 | 59.33% | 69.00% | 210 |
| Tamarillo Small | Apache 2.0 | 11 | 51 | 19 | 53.00% | 62.00% | 568 |
| Tamarillo Tiny | Apache 2.0 | 3 | 33 | 11 | 47.00% | 59.50% | 196 |
| Haywood SwinV2 | Apache 2.0 | 1 | 27 | 10 | 45.33% | 58.75% | 1224 |
| SMOGY | CC BY-NC 4.0 | 0 | 11 | 8 | 39.67% | 54.75% | 234 |
| Imager-1 Tiny | Apache 2.0* | 50 | 68 | 44 | 54.00% | 53.00% | 465 |
| CapCheck | Apache 2.0 | 94 | 97 | 95 | 66.00% | 51.00% | 191 |
| Detectra v3 | MIT | 2 | 0 | 2 | 33.33% | 49.50% | prior run |

[Raw per-image scores](claim_model_scores.csv) follow the [original manifest](detectra_v3_claims.csv).
The worker JPEG SHA-256 matched for every row. Source revisions, dataset terms
and sampling are in the [Phase 2 notes](../PHOTO_ANALYSIS.md). The sample
includes multiple images from some reviews and the genuine and fully generated
groups come from different sources. These results select a candidate. A new
test set with disjoint reviews is needed to estimate future performance.

## Winner breakdown

- Generated images detected included 49/50 damaged phone screens and 43/50 damaged electronics.
- AI edits detected included 12/16 Qwen Image Edit Max, 8/17 GPT Image 2,
  7/17 Grok Imagine, 7/17 Nano Banana 2, 5/17 Qwen Image 2.0 Pro and 4/16 Wan 2.7.
- Against the 100 genuine photos, balanced accuracy was 93% for fully generated
  images and 68.5% for edits. Sweeping the threshold after seeing the answers
  on all 300 gave a best combined 81%. That is an optimistic ceiling on this sample.

## EC2 check

Repeated all 300 images with the DINOv3 model alone on the current t3.small
(2 vCPUs, 2 GiB), in a temporary container capped at 0.85 CPU and 440 MiB.
Source bytes, prepared JPEGs and all 300 classification decisions matched
the local run. Including JPEG preparation, mean latency was 1.176 s per image,
p95 was 1.531 s, and peak process RSS was 325.3 MiB. Model loading and dataset
download are excluded from latency. The API health check passed during the
run and the temporary container was removed. This tests sequential throughput
in isolation. Combined peak load inside the existing photo worker remains untested.

## Method

One CPU inference thread per local process. Peak working set is for an isolated
Windows process, measured separately for each model. Some models ran concurrently.
DINOv3 used three separate local processes, one per category, with the largest
peak reported. Local numbers exclude the rest of the production worker.

- ONNX Runtime 1.32.0, NumPy 2.5.2, Pillow 12.3.0. For each two-class ONNX
  classifier use the pinned processor resize and normalization, then softmax
  and a 0.5 cutoff for the artificial class. CapCheck uses index 1. SMOGY,
  Haywood and Tamarillo use index 0. Tamarillo temperatures were 1.6642
  (Tiny) and 1.1704 (Small).
- MetaProof used a short side capped at 256, JPEG quality 90, CLIP resize
  and center crop to 224, and p_ai >= 0.5. Optional border trimming was omitted.
- DINOv3 scores are mean raw logits over one to three square views plus four
  native crops when the short edge is at least 384. Run each view singly.
  Use the [published model-only cutoff](https://huggingface.co/oscaritocyber/is-it-ai/blob/428d99a590b8304ca15303595d9bca003b6a605d/detector.json)
  of -0.132. The separate hybrid check (logit >= 0.035 or spectral peak >= 4.886)
  flagged 4 genuine, 92 generated and 39 edited photos, for 80.75% balanced
  accuracy and 75% overall. No spectral peak crossed the cutoff.
- *Imager-1 Tiny is exploratory. The card describes one logit but the
  downloaded ResNet-50 weights have a two-output head. Use class 1 softmax
  at 0.385 with the documented ImageNet transform. The publisher notes
  separate training-data restrictions. Detectra uses the prior 0.65 results.
- Each model file was checked against its repository SHA-256. No tuning,
  training or production claim decisions were performed.

## Pinned alternative weights

- [SMOGY](https://huggingface.co/onnx-community/SMOGY-Ai-images-detector-ONNX/blob/3c65d8c3464715af0ae7bcd776740935a7d6217d/onnx/model_uint8.onnx)
- [CapCheck](https://huggingface.co/onnx-community/ai-image-detection-ONNX/blob/e3cfe99f2841930a040a6281682c10c989965603/onnx/model_uint8.onnx)
- [Haywood SwinV2](https://huggingface.co/SoldadoXara/ai-image-detector-deploy-ONNX/blob/0df8696b5db0ab5bd72baeab571fec55d65128e7/onnx/model_uint8.onnx)
- [MetaProof v3](https://huggingface.co/1anc6/metaproof-detector/blob/a37a3e7f3169089fa42ccb2d8a1a660b4cdceee6/detector.onnx)
- [Tamarillo Tiny](https://huggingface.co/Tamarillo/ai-image-forensics-guard-tiny/blob/da96bda9092052c878308736283e19a1896e0dd6/onnx/model.onnx)
- [Tamarillo Small](https://huggingface.co/Tamarillo/ai-image-forensics-guard-small/blob/dafed390ca3191baac207fe7b23ec5d3f6d61922/onnx/model_fp16.onnx)
- [Is It AI DINOv3](https://huggingface.co/oscaritocyber/is-it-ai/blob/428d99a590b8304ca15303595d9bca003b6a605d/model.onnx)
- [Imager-1 Tiny](https://huggingface.co/Imagers/Imager-1-tiny/blob/3aeaac59675cbcfcdaf3750a75fa9fa5dfc0ff10/model_imager-1-tiny.safetensors)
