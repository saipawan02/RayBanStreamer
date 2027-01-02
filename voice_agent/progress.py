"""Decide which workflow updates are worth interrupting the wearer for."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable

QUIET_SECONDS = 6.0  # A task that answers sooner needs no update.
REPEAT_SECONDS = 20.0  # Gap before repeating the generic update.
MAX_WORDS = 12
STILL_WORKING = "Still working on it."


def short_update(text: str) -> str:
    """Return the first sentence, or nothing when it is too long to speak briefly."""
    sentence = re.split(r"(?<=[.!?])\s+", " ".join(text.split()), maxsplit=1)[0]
    return sentence if len(sentence.split()) <= MAX_WORDS else ""


class ProgressSpeaker:
    """Speak significant changes at once, and other updates only after a long silence."""

    def __init__(self, speak: Callable[[str], None], cancel: threading.Event) -> None:
        self._speak = speak
        self._cancel = cancel
        self._changed = threading.Condition()
        self._closed = False
        self._pending = ""
        self._generic_spoken = False
        self._last_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, daemon=True, name="progress-speaker")

    def __enter__(self) -> ProgressSpeaker:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        # Taking the lock guarantees no update is queued after the final reply.
        with self._changed:
            self._closed = True
            self._changed.notify()

    def next_step(self) -> None:
        """Drop an unspoken update once the workflow has moved past it."""
        with self._changed:
            self._pending = ""

    def update(self, text: str, *, significant: bool = False) -> None:
        text = short_update(text)
        if not text:
            return
        with self._changed:
            if significant:
                self._say(text)
            else:
                self._pending = text
            self._changed.notify()

    def _say(self, text: str) -> None:
        if self._closed or self._cancel.is_set():
            return
        self._pending = ""
        self._last_at = time.monotonic()
        self._speak(text)

    def _run(self) -> None:
        with self._changed:
            while not self._closed and not self._cancel.is_set():
                gap = (REPEAT_SECONDS if self._generic_spoken and not self._pending
                       else QUIET_SECONDS)
                remaining = self._last_at + gap - time.monotonic()
                if remaining > 0:
                    self._changed.wait(remaining)
                    continue
                if not self._pending:
                    self._generic_spoken = True
                self._say(self._pending or STILL_WORKING)
