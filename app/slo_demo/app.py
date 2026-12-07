"""The service: one endpoint that does a little work, with errors and latency injected on demand.

  GET /work     hashes a small buffer a few thousand times (about a millisecond of CPU), then waits the added
                latency and fails a share of requests with HTTP 500, as set in FAULTS_DIR (see faults.py)
  GET /healthz  liveness: the process answers
  GET /readyz   readiness: telemetry is set up and the fault settings have been read

Every request except the probes is counted and timed (telemetry.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import random
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .faults import FaultReader
from .telemetry import Telemetry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("slo_demo")

FAULTS_DIR = Path(os.environ.get("FAULTS_DIR", "/etc/slo-demo/faults"))
WORK_ROUNDS = int(os.environ.get("WORK_ROUNDS", "3000"))
PROBES = {"/healthz", "/readyz"}

faults = FaultReader(FAULTS_DIR)
telemetry: Telemetry | None = None
ready = False


async def watch_faults() -> None:
    """Re-reads the fault settings every second and logs every change (scripts/settings.sh waits for that line)."""
    while True:
        before = faults.current
        now = faults.read()
        if now != before:
            log.info("applied faults: %s", now.describe())
        await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global telemetry, ready
    metrics = Telemetry(lambda: faults.current)
    telemetry = metrics
    log.info("starting with faults: %s", faults.read().describe())
    watcher = asyncio.create_task(watch_faults())
    ready = True
    try:
        yield
    finally:
        ready = False
        watcher.cancel()
        metrics.shutdown()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def count_and_time(request: Request, call_next):
    if request.url.path in PROBES:
        return await call_next(request)
    start = time.perf_counter()
    status_code = 500  # if the handler raises, the server answers 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        route = request.scope.get("route")
        if telemetry is not None:
            telemetry.record(getattr(route, "path", "unmatched"), request.method, status_code, time.perf_counter() - start)


def do_work(rounds: int) -> str:
    digest = b"slo-demo"
    for _ in range(rounds):
        digest = hashlib.sha256(digest).digest()
    return digest.hex()[:16]


@app.get("/work")
async def work():
    settings = faults.current
    result = do_work(WORK_ROUNDS)
    if settings.added_latency_ms:
        await asyncio.sleep(settings.added_latency_ms / 1000)
    if settings.error_rate and random.random() < settings.error_rate:
        return JSONResponse({"error": "injected failure"}, status_code=500)
    return {"result": result}


@app.get("/healthz", response_class=PlainTextResponse)
async def healthz():
    return "ok"


@app.get("/readyz", response_class=PlainTextResponse)
async def readyz():
    if not ready:
        return PlainTextResponse("starting", status_code=503)
    return "ready"
