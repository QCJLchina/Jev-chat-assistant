"""Bounded, draft-only OCR evidence. Never serialize images into model input."""
from __future__ import annotations

import base64
import io
import threading

from .models import Rect

MAX_PREVIEW_PIXELS = 4_000_000
MAX_CROP_PIXELS = 1_000_000
MAX_ENCODED_BYTES = 2_000_000


class ReviewPreview:
    def __init__(self, image, area: Rect, sources: list[dict]):
        self._lock = threading.RLock()
        self._image = None
        self._area = area
        self._sources = {s['id']: s for s in sources}
        if area.width * area.height > MAX_PREVIEW_PIXELS:
            return
        try:
            from PIL import Image
            frame = image if isinstance(image, Image.Image) else Image.fromarray(image)
            if frame.size != (area.width, area.height):
                return
            self._image = frame.convert('RGB')
        except (TypeError, ValueError, AttributeError):
            pass

    @property
    def available(self):
        with self._lock:
            return self._image is not None

    def close(self):
        with self._lock:
            if self._image is not None:
                self._image.close()
            self._image = None
            self._sources.clear()

    def crop(self, message_id: str):
        with self._lock:
            source = self._sources.get(message_id)
            if source is None:
                raise ValueError('unknown source')
            if self._image is None:
                return None
            left, top, right, bottom = source['bounds']
            x1, y1 = max(0, left - self._area.left - 6), max(0, top - self._area.top - 6)
            x2, y2 = min(self._area.width, right - self._area.left + 6), min(self._area.height, bottom - self._area.top + 6)
            if x2 <= x1 or y2 <= y1 or (x2 - x1) * (y2 - y1) > MAX_CROP_PIXELS:
                return None
            with self._image.crop((x1, y1, x2, y2)) as crop, io.BytesIO() as stream:
                crop.save(stream, format='PNG')
                data = stream.getvalue()
                if len(data) > MAX_ENCODED_BYTES:
                    return None
                return 'data:image/png;base64,' + base64.b64encode(data).decode('ascii')
