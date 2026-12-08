"""Open-loop load generator: GET requests to TARGET_URL at a steady rate, read every second from RATE_FILE.

Open loop: a request starts on schedule whether or not the earlier ones have finished, as users arrive; a slow service
does not slow the load down. Each request opens its own connection (Connection: close), so the Kubernetes Service
spreads requests over the pods, not long-lived connections.

Every REPORT_SECONDS it prints one JSON line: the rate it is set to, requests started, responses by status code,
failures (no response: connection errors and timeouts), requests skipped because MAX_IN_FLIGHT were open, and the
latency percentiles of the responses that arrived in that window. scripts/baseline.py reads these lines.
A health endpoint on HEALTH_PORT answers 200 while the scheduling loop is running.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("loadgen")

MAX_RATE = 1000.0


def parse_rate(text: str) -> float:
    """A rate in requests per second, from 0 (paused) to MAX_RATE."""
    value = float(text.strip())
    if not math.isfinite(value) or not 0.0 <= value <= MAX_RATE:
        raise ValueError(f"rate must be a number from 0 to {MAX_RATE:g}, got {text.strip()!r}")
    return value


def percentile(sorted_values: list[float], q: float) -> float | None:
    """Nearest-rank percentile of an ascending list (q from 0 to 1); None for an empty list."""
    if not sorted_values:
        return None
    return sorted_values[max(0, math.ceil(q * len(sorted_values)) - 1)]


@dataclass
class Window:
    started: float = field(default_factory=time.time)
    sent: int = 0
    skipped: int = 0
    failed: int = 0
    responses: dict[str, int] = field(default_factory=dict)
    latencies: list[float] = field(default_factory=list)

    def add_response(self, status: int, seconds: float) -> None:
        self.responses[str(status)] = self.responses.get(str(status), 0) + 1
        self.latencies.append(seconds)

    def report(self, rate: float, in_flight: int) -> dict:
        now = time.time()
        latencies = sorted(self.latencies)

        def ms(value: float | None) -> float | None:
            return None if value is None else round(value * 1000, 2)

        return {
            "time": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ts": round(now, 3),
            "window_s": round(now - self.started, 3),
            "rate": rate,
            "sent": self.sent,
            "skipped": self.skipped,
            "responses": dict(sorted(self.responses.items())),
            "failed": self.failed,
            "in_flight": in_flight,
            "p50_ms": ms(percentile(latencies, 0.50)),
            "p95_ms": ms(percentile(latencies, 0.95)),
            "p99_ms": ms(percentile(latencies, 0.99)),
            "max_ms": ms(latencies[-1] if latencies else None),
        }


class LoadGenerator:
    def __init__(self, target_url: str, rate_file: Path, report_seconds: float, timeout_seconds: float,
                 max_in_flight: int) -> None:
        url = urlsplit(target_url)
        if url.scheme != "http" or not url.hostname:
            raise ValueError(f"TARGET_URL must be an http:// URL, got {target_url!r}")
        self.host = url.hostname
        self.port = url.port or 80
        path = (url.path or "/") + (f"?{url.query}" if url.query else "")
        self.request = (f"GET {path} HTTP/1.1\r\nHost: {url.netloc}\r\nUser-Agent: slo-demo-loadgen\r\n"
                        "Connection: close\r\n\r\n").encode()
        self.rate_file = rate_file
        self.report_seconds = report_seconds
        self.timeout_seconds = timeout_seconds
        self.max_in_flight = max_in_flight
        self.rate = 0.0
        self.window = Window()
        self.in_flight = 0
        self.last_tick = time.monotonic()
        self._address: tuple[str, float] | None = None  # resolved address and when it was resolved
        self._reported_invalid: set[str] = set()
        self._tasks: set[asyncio.Task] = set()

    def read_rate(self) -> None:
        try:
            text = self.rate_file.read_bytes().decode("utf-8", errors="replace")
        except FileNotFoundError:
            text = "0"
        try:
            rate = parse_rate(text)
        except ValueError as err:
            if text not in self._reported_invalid:
                self._reported_invalid.add(text)
                log.warning("ignoring %s: %s (keeping %g)", self.rate_file, err, self.rate)
            return
        if rate != self.rate:
            print(json.dumps({"event": "rate", "rate": rate, "previous": self.rate}), flush=True)
            self.rate = rate

    async def address(self) -> str:
        """The target's address, resolved again every 30 s (a Service's address only changes if it is recreated)."""
        now = time.monotonic()
        if self._address is None or now - self._address[1] > 30:
            infos = await asyncio.get_running_loop().getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
            self._address = (str(infos[0][4][0]), now)
            return self._address[0]
        return self._address[0]

    async def fetch(self) -> int:
        reader, writer = await asyncio.open_connection(await self.address(), self.port)
        try:
            writer.write(self.request)
            await writer.drain()
            status = int((await reader.readline()).split()[1])
            await reader.read()  # the rest of the response, until the server closes the connection
            return status
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def send_one(self) -> None:
        self.in_flight += 1
        start = time.perf_counter()
        try:
            status = await asyncio.wait_for(self.fetch(), self.timeout_seconds)
        except (OSError, TimeoutError, ValueError, IndexError):
            self.window.failed += 1
        else:
            self.window.add_response(status, time.perf_counter() - start)
        finally:
            self.in_flight -= 1

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        next_send = next_read = loop.time()
        next_report = loop.time() + self.report_seconds
        while True:
            now = loop.time()
            self.last_tick = time.monotonic()
            if now >= next_read:
                self.read_rate()
                next_read = now + 1
            if now >= next_report:
                print(json.dumps(self.window.report(self.rate, self.in_flight)), flush=True)
                self.window = Window()
                next_report += self.report_seconds
            if self.rate <= 0:
                await asyncio.sleep(0.2)
                next_send = loop.time()
                continue
            if next_send < now - 1:
                next_send = now  # more than a second behind (the loop stalled): carry on from now, no burst
            if next_send > now:
                await asyncio.sleep(min(next_send - now, 0.2))
                continue
            if self.in_flight >= self.max_in_flight:
                self.window.skipped += 1
            else:
                self.window.sent += 1
                task = asyncio.create_task(self.send_one())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            next_send += 1 / self.rate


async def serve_health(generator: LoadGenerator, port: int) -> asyncio.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, asyncio.IncompleteReadError):
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            alive = time.monotonic() - generator.last_tick < 5
            body = b"ok" if alive else b"stalled"
            status = b"200 OK" if alive else b"503 Service Unavailable"
            writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Type: text/plain\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "0.0.0.0", port)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    generator = LoadGenerator(
        target_url=os.environ.get("TARGET_URL", "http://slo-demo.demo.svc:8080/work"),
        rate_file=Path(os.environ.get("RATE_FILE", "/etc/loadgen/rate")),
        report_seconds=float(os.environ.get("REPORT_SECONDS", "10")),
        timeout_seconds=float(os.environ.get("TIMEOUT_SECONDS", "5")),
        max_in_flight=int(os.environ.get("MAX_IN_FLIGHT", "500")),
    )
    server = await serve_health(generator, int(os.environ.get("HEALTH_PORT", "8081")))
    async with server:
        await generator.run()


if __name__ == "__main__":
    asyncio.run(main())
