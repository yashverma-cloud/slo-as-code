"""Fault settings, read from a directory that is normally a mounted ConfigMap, so they change without a redeploy.

The directory holds one file per setting:
  error_rate        share of /work requests answered with HTTP 500, from 0 to 1
  added_latency_ms  milliseconds added to every /work request, from 0 to 10000
A missing file means 0. A file that cannot be read as a valid value keeps the setting as it was, and is logged once.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

MAX_ADDED_LATENCY_MS = 10_000


@dataclass(frozen=True)
class Faults:
    error_rate: float = 0.0
    added_latency_ms: int = 0

    def describe(self) -> str:
        return f"error_rate={self.error_rate:g} added_latency_ms={self.added_latency_ms}"


def parse_error_rate(text: str) -> float:
    value = float(text.strip())
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f"error_rate must be a number from 0 to 1, got {text.strip()!r}")
    return value


def parse_added_latency_ms(text: str) -> int:
    value = int(text.strip())
    if not 0 <= value <= MAX_ADDED_LATENCY_MS:
        raise ValueError(f"added_latency_ms must be a whole number from 0 to {MAX_ADDED_LATENCY_MS}, got {text.strip()!r}")
    return value


class FaultReader:
    """Reads the settings from a directory, keeping the last valid value of each when a file is invalid."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.current = Faults()
        self._reported: set[str] = set()  # invalid contents already logged, so a bad value is not logged every second

    def _read(self, name: str, parse, current):
        path = self.directory / name
        try:
            text = path.read_bytes().decode("utf-8", errors="replace")
        except FileNotFoundError:
            return type(current)(0)
        try:
            return parse(text)
        except ValueError as err:
            if f"{name}={text}" not in self._reported:
                self._reported.add(f"{name}={text}")
                log.warning("ignoring %s: %s (keeping %s)", path, err, current)
            return current

    def read(self) -> Faults:
        """Reads both files and returns the settings now in force."""
        self.current = Faults(
            error_rate=self._read("error_rate", parse_error_rate, self.current.error_rate),
            added_latency_ms=self._read("added_latency_ms", parse_added_latency_ms, self.current.added_latency_ms),
        )
        return self.current


def status_class(status_code: int) -> str:
    """The status class of an HTTP status code: 2xx, 3xx, 4xx or 5xx (anything else is "other")."""
    return f"{status_code // 100}xx" if 100 <= status_code <= 599 else "other"
