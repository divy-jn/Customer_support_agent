"""Create bounded metadata-free JPEG derivatives for backend providers."""

from io import BytesIO

from PIL import Image, ImageOps

from app.claim_photos import FORMATS, MAX_PIXELS

MAX_PHOTO_EDGE = 2400
MAX_PROVIDER_IMAGE_BYTES = 3_500_000


def prepare_photo_jpeg(original: bytes) -> bytes:
    with Image.open(BytesIO(original), formats=FORMATS) as image:
        if image.width * image.height > MAX_PIXELS or getattr(image, "is_animated", False):
            raise ValueError("Unsupported image for a provider.")
        ImageOps.exif_transpose(image, in_place=True)
        image.thumbnail((MAX_PHOTO_EDGE, MAX_PHOTO_EDGE), Image.Resampling.LANCZOS)
        with image.convert("RGBA") as source, Image.new("RGB", image.size, "white") as pixels:
            with source.getchannel("A") as alpha:
                pixels.paste(source, mask=alpha)
            # A new pixel buffer keeps EXIF and GPS out of the request. Keep the best
            # quality that fits the provider's image budget for unusually detailed photos.
            for quality in (91, 82, 72):
                with BytesIO() as output:
                    pixels.save(output, "JPEG", quality=quality, optimize=True)
                    if output.tell() <= MAX_PROVIDER_IMAGE_BYTES:
                        return output.getvalue()
    raise ValueError("Prepared image exceeds the provider upload budget.")
