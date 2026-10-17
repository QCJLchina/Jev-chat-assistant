from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom


@dataclass(frozen=True)
class Message:
    side: str
    text: str


@dataclass(frozen=True)
class ChatSnapshot:
    title: str
    messages: list[Message]
    raw_text: str = ""
    background: str = ""
    review_sources: list[dict] = field(default_factory=list, compare=False, repr=False)
    review_preview: Any = field(default=None, compare=False, repr=False)


@dataclass
class Analysis:
    true_intent: str = ""
    danger_level: float | None = None
    need: str = ""
    best_action: str = ""
    should_reply_now: float | None = None
    tension_resolved: float | None = None
    latency_ms: int = 0
