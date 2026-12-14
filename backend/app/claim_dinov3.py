"""Optional CPU-only generation scoring. Metadata alone drives existing flags."""

from hashlib import file_digest
from io import BytesIO
from math import ceil, exp, isfinite
from pathlib import Path
from statistics import fmean
from typing import Iterable, Literal

from PIL import Image, ImageOps
from pydantic import Field

from app.claim_photo_authenticity import (
    DINOV3_ID, DetectorInput, DetectorReport, LocalMetadataDetector,
)
from app.claim_photos import FORMATS, MAX_PIXELS

MODEL_SHA256 = "941db1975a2e0c45ecf898a214a39f34afdec441295e2d128628d08e2f40e16b"


class ScoredReport(DetectorReport):
    generation_score: float = Field(ge=1, le=10)
    native_patch_score: float | None = Field(default=None, ge=1, le=10)

    def for_storage(self) -> dict:
        findings = super().for_storage()
        findings["ai_generation"]["generation_score"] = self.generation_score
        if self.native_patch_score is not None:
            findings["digital_editing"]["native_patch_score"] = self.native_patch_score
        return findings


# oscaritocyber/is-it-ai, revision 428d99a, detector.json (model only).
MODEL_THRESHOLD = -0.132
VIEW_SIZE = 256


def _views(image: Image.Image):
    """Cover the long axis, then inspect four native patches when available."""
    width, height = image.size
    side = min(width, height)
    count = min(3, ceil(max(width, height) / side - 0.15))
    for index in range(count):
        fraction = index / (count - 1) if count > 1 else 0.5
        left = round((width - side) * fraction)
        top = round((height - side) * fraction)
        # Crop before scaling so even an extremely narrow upload stays bounded.
        yield image.resize(
            (VIEW_SIZE, VIEW_SIZE), Image.Resampling.BICUBIC,
            box=(left, top, left + side, top + side),
        )
    yield from _native_views(image)


def _native_views(image: Image.Image):
    width, height = image.size
    if min(width, height) >= 384:
        for y in (0.3, 0.7):
            for x in (0.3, 0.7):
                left = round((width - VIEW_SIZE) * x)
                top = round((height - VIEW_SIZE) * y)
                yield image.crop((left, top, left + VIEW_SIZE, top + VIEW_SIZE))


def _visible_pixels(view: Image.Image) -> Image.Image:
    if "A" not in view.getbands() and "transparency" not in view.info:
        return view.convert("RGB")
    rgba = view.convert("RGBA")
    pixels = Image.new("RGB", view.size, "white")
    pixels.paste(rgba, mask=rgba.getchannel("A"))
    return pixels


def generation_strength(logit: float) -> float:
    if not isfinite(logit):
        raise ValueError("Invalid generation model output.")
    # Center the display scale at the decision boundary. This is not a probability.
    logit -= MODEL_THRESHOLD
    tail = exp(-abs(logit))
    return 1 / (1 + tail) if logit >= 0 else tail / (1 + tail)


class DinoV3Detector:
    identity = DINOV3_ID
    input_kind: Literal["pixels_and_tags"] = "pixels_and_tags"

    def __init__(self, model_path: str):
        path = Path(model_path)
        if not path.is_file():
            raise ValueError("Set CLAIM_DINOV3_MODEL_PATH to the DINOv3 ONNX file.")
        with path.open("rb") as model:
            if file_digest(model, "sha256").hexdigest() != MODEL_SHA256:
                raise ValueError("DINOv3 model checksum mismatch.")
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        self.session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])

    def predict(self, jpeg: bytes) -> float:
        with Image.open(BytesIO(jpeg), formats=["JPEG"]) as source:
            return generation_strength(fmean(self.view_logits(source.convert("RGB"))))

    def view_logits(self, image: Image.Image) -> list[float]:
        return self._logits(_views(image))

    def _logits(self, views: Iterable[Image.Image]) -> list[float]:
        import numpy as np

        return [
            self.session.run(["logits"], {"views": np.asarray(view)[None]})[0].item()
            for view in views
        ]

    def native_strength(self, original: bytes) -> float | None:
        """Secondary generation evidence from unscaled pixels, never sent externally."""
        with Image.open(BytesIO(original), formats=FORMATS) as source:
            if source.width * source.height > MAX_PIXELS or getattr(source, "is_animated", False):
                raise ValueError("Unsupported original photo.")
            if min(source.size) < 384:
                return None
            ImageOps.exif_transpose(source, in_place=True)
            logits = self._logits(_visible_pixels(view) for view in _native_views(source))
            return generation_strength(fmean(logits))

    def detect(self, image: DetectorInput) -> ScoredReport:
        if not image.jpeg:
            raise ValueError("DINOv3 requires a prepared photo.")
        metadata = LocalMetadataDetector().detect(image)
        strength = self.predict(image.jpeg)
        native = self.native_strength(image.local_original) if image.local_original else None
        return ScoredReport(
            **self.identity.model_dump(),
            ai_generation=metadata.ai_generation,
            digital_editing=metadata.digital_editing,
            generation_score=round(1 + 9 * strength, 1),
            native_patch_score=round(1 + 9 * native, 1) if native is not None else None,
        )
