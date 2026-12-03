"""Server-owned policy contract shared by guided order support."""

import json
from pathlib import Path

SUPPORT_POLICY = json.loads(Path(__file__).with_name("support_policy.json").read_text(encoding="utf-8"))
