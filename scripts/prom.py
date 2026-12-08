#!/usr/bin/env python3
"""Reads Prometheus and Grafana through the Kubernetes API server's service proxy (kubectl, no port-forward).

  scripts/prom.py query '<title>|<unit>|<PromQL>' ...   one line per series, the value formatted for the unit
  scripts/prom.py targets                              every scrape target and its health
  scripts/prom.py panels <dashboard uid>               runs each panel's queries through Grafana and says which have data

Units: reqps, ratio, s, bytes, cores, count. The functions are also used by scripts/baseline.py.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import subprocess
import sys
import urllib.parse
import urllib.request

PROMETHEUS = "/api/v1/namespaces/monitoring/services/http:prometheus-server:80/proxy"


def kubectl_raw(verb: str, path: str, body: str | None = None) -> dict:
    command = ["kubectl", verb, "--raw", path] + (["--filename", "-"] if body is not None else [])
    result = subprocess.run(command, input=body, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"kubectl {verb} --raw {path}: {result.stderr.strip()}")
    return json.loads(result.stdout)


def query(expr: str, at: float | None = None) -> list[dict]:
    """An instant query; at is a Unix time (default: now). Returns Prometheus's result list."""
    params = {"query": expr}
    if at is not None:
        params["time"] = f"{at:.3f}"
    data = kubectl_raw("get", f"{PROMETHEUS}/api/v1/query?{urllib.parse.urlencode(params)}")
    if data.get("status") != "success":
        raise RuntimeError(f"query failed: {expr}: {data}")
    return data["data"]["result"]


def scalar(expr: str, at: float | None = None) -> float | None:
    """The value of a query that returns one series (None if it returns none)."""
    result = query(expr, at)
    if not result:
        return None
    if len(result) > 1:
        raise RuntimeError(f"expected one series, got {len(result)}: {expr}")
    return float(result[0]["value"][1])


def fmt(value: float | None, unit: str) -> str:
    if value is None or math.isnan(value):
        return "no data"
    if unit == "reqps":
        return f"{value:.2f} req/s"
    if unit == "ratio":
        return f"{value * 100:.3f} %"
    if unit == "s":
        return f"{value * 1000:.1f} ms" if value < 1 else f"{value:.2f} s"
    if unit == "bytes":
        return f"{value / 2**20:.0f} MiB"
    if unit == "cores":
        return f"{value:.3f} cores"
    return f"{value:g}"


def series_name(metric: dict) -> str:
    labels = {k: v for k, v in metric.items() if k != "__name__"}
    return ", ".join(f"{k}={v}" for k, v in sorted(labels.items())) or "-"


def print_queries(specs: list[str]) -> None:
    for spec in specs:
        title, unit, expr = spec.split("|", 2)
        result = query(expr)
        if not result:
            print(f"    {title:<34} no data")
        for series in result:
            name = series_name(series["metric"])
            suffix = f"  ({name})" if name != "-" else ""
            print(f"    {title:<34} {fmt(float(series['value'][1]), unit)}{suffix}")


def print_targets() -> None:
    data = kubectl_raw("get", f"{PROMETHEUS}/api/v1/targets?state=active")
    for target in sorted(data["data"]["activeTargets"], key=lambda t: t["labels"].get("job", "")):
        error = f"  {target['lastError']}" if target.get("lastError") else ""
        print(f"    {target['labels'].get('job', '?'):<28} {target['health']:<8} {target['scrapeUrl']}{error}")


@contextlib.contextmanager
def port_forward(service: str, port: int):
    """A port-forward to a monitoring service on a free local port, for as long as the block runs. Grafana's query API
    needs a Content-Type header, which a POST through `kubectl create --raw` does not send."""
    proc = subprocess.Popen(["kubectl", "--namespace", "monitoring", "port-forward", f"svc/{service}", f":{port}"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        line = proc.stdout.readline() if proc.stdout else ""  # "Forwarding from 127.0.0.1:41234 -> 3000"
        match = re.search(r"127\.0\.0\.1:(\d+)", line)
        if not match:
            raise RuntimeError(f"port-forward to {service} failed: {line.strip()} {proc.stderr.read() if proc.stderr else ''}")
        yield f"http://127.0.0.1:{match.group(1)}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def http_json(url: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def panel_data(uid: str, since: str = "now-5m") -> list[tuple[str, int, int]]:
    """For each panel with queries: its title, how many of its queries returned data through Grafana, and how many it
    has. Proves the dashboard is provisioned, its data source works and its queries match the metrics."""
    rows = []
    with port_forward("grafana", 80) as grafana:
        dashboard = http_json(f"{grafana}/api/dashboards/uid/{uid}")["dashboard"]
        for panel in dashboard["panels"]:
            targets = panel.get("targets") or []
            if not targets:
                continue
            queries = [{**t, "datasource": t.get("datasource") or panel.get("datasource"), "intervalMs": 15000,
                        "maxDataPoints": 300} for t in targets]
            results = http_json(f"{grafana}/api/ds/query", {"from": since, "to": "now", "queries": queries})["results"]
            with_data = 0
            for target in targets:
                frames = results.get(target["refId"], {}).get("frames", [])
                if any(frame["data"]["values"] and any(v is not None for v in frame["data"]["values"][-1])
                       for frame in frames):
                    with_data += 1
            rows.append((panel["title"], with_data, len(targets)))
    return rows


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "query":
        print_queries(argv[1:])
    elif argv == ["targets"]:
        print_targets()
    elif len(argv) == 2 and argv[0] == "panels":
        rows = panel_data(argv[1])
        for title, with_data, total in rows:
            print(f"    {'ok' if with_data == total else 'NO DATA':<8} {with_data}/{total} queries  {title}")
        print(f"    {sum(1 for _, d, t in rows if d == t)} of {len(rows)} panels show data")
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
