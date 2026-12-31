"""Load optional labeled robot examples for glasses-frame identification."""

from __future__ import annotations

import base64
from pathlib import Path


REFERENCE_DIR = Path(__file__).parent / "skills" / "robot_vision" / "references"
MAX_REFERENCE_BYTES = 512_000
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def reference_parts(skills) -> list[dict]:
    """Return labeled images only for registered visual skills with a local reference."""
    parts: list[dict] = []
    for skill in skills:
        stem = getattr(skill, "visual_reference", "")
        if not getattr(skill, "visually_identifiable", False) or not stem:
            continue
        for suffix, mime_type in IMAGE_TYPES.items():
            path = REFERENCE_DIR / f"{stem}{suffix}"
            try:
                if not path.is_file() or path.stat().st_size > MAX_REFERENCE_BYTES:
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            if not data or (mime_type == "image/jpeg" and not data.startswith(b"\xff\xd8")):
                continue
            if mime_type == "image/png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
                continue
            parts.extend((
                {"type": "text", "text": f"Labeled reference image of {skill.identifier}:"},
                {"type": "image", "data": base64.b64encode(data).decode("ascii"),
                 "mime_type": mime_type},
            ))
            break
    return parts
