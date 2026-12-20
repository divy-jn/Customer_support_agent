"""Loopback provider for subprocess tests, independent of the main API and pytest."""

import json
import os
from urllib.error import HTTPError
from urllib.request import urlopen


class FakeVision:
    """Only the test order number reaches the loopback controller."""

    def __init__(self, model_id):
        self.model_id = model_id

    def analyze(self, facts, photos):
        try:
            with urlopen(f"{os.environ['TEST_PHOTO_VISION_URL']}/{facts.order_number}", timeout=20) as response:
                outcome = response.read().decode()
        except HTTPError as exc:
            if exc.code == 504:
                raise TimeoutError("Synthetic vision timeout.") from exc
            raise
        return json.dumps({
            "product_model": {
                "status": "contradicted" if outcome == "flagged" else "supported",
                "observation": "Synthetic product label.", "photo_positions": [1],
            },
            "reported_issue": {
                "status": "supported" if outcome == "verified" else "inconclusive",
                "observation": "Synthetic issue evidence." if outcome == "verified" else "Issue is outside the frame.",
                "photo_positions": [1] if outcome == "verified" else [],
            },
            "invoice_label": {"status": "inconclusive", "observation": "No visible slip.", "photo_positions": []},
        })
