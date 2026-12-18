#!/usr/bin/env python3
"""Reads Prometheus and Grafana through the Kubernetes API server's service proxy (kubectl, no port-forward).

  scripts/prom.py query '<title>|<unit>|<PromQL>' ...   one line per series, the value formatted for the unit
  scripts/prom.py targets                              every scrape target and its health
  scripts/prom.py panels <dashboard uid>               runs each panel's queries through Grafana and says which have data
  scripts/prom.py alerts [n]                           alerts firing or pending, and the alert log's last n notifications

Units: reqps, ratio, s, bytes, cores, count. The functions are also used by scripts/baseline.py.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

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


def parse_time(text: str) -> float:
    """An RFC 3339 time as Prometheus and Alertmanager write it (nanoseconds, Z) as a Unix time."""
    text = re.sub(r"(\.\d{6})\d+", r"\1", text).replace("Z", "+00:00")
    return datetime.fromisoformat(text).timestamp()


def alert_log(tail: int = 5000) -> list[dict]:
    """The notifications the alert log received, one dict per alert (see app/slo_demo/alertlog.py)."""
    result = subprocess.run(["kubectl", "--namespace", "monitoring", "logs", "deployment/alert-log", "--tail", str(tail)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"kubectl logs deployment/alert-log: {result.stderr.strip()}")
    records = []
    for line in result.stdout.splitlines():
        with contextlib.suppress(ValueError):
            record = json.loads(line)
            if isinstance(record, dict) and record.get("event") == "alert":
                records.append(record)
    return records


def print_alerts(count: int) -> None:
    alerts = kubectl_raw("get", f"{PROMETHEUS}/api/v1/alerts")["data"]["alerts"]
    print(f"    alerts in Prometheus, firing or pending: {len(alerts) or 'none'}")
    now = time.time()
    for alert in sorted(alerts, key=lambda a: (a["labels"].get("alertname", ""), a["labels"].get("severity", ""))):
        since = now - parse_time(alert["activeAt"]) if alert.get("activeAt") else 0
        print(f"      {alert['state']:<8} {alert['labels'].get('alertname', ''):<36} "
              f"{alert['labels'].get('severity', ''):<7} for {since / 60:.1f} min")
    records = alert_log()[-count:]
    print(f"    the alert log, last {count} notifications: {len(records) or 'none received yet'}")
    for r in records:
        print(f"      {r['received']}  {r['receiver']:<7} {r['status']:<9} {r['alertname']:<36} {r['severity']}")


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


# A panel whose description starts with this has no data while nothing fires (ALERTS has no series then).
QUIET = "Empty while no alert fires."


def panel_data(uid: str, since: str = "now-5m") -> list[tuple[str, int, int, bool]]:
    """For each panel with queries: its title, how many of its queries returned data through Grafana, how many it has,
    and whether it is empty while no alert fires. Proves the dashboard is provisioned, its data source works and its
    queries match the metrics. The dashboard's own variables take their default values: Grafana's query API fills in
    only its built-in ones ($__rate_interval)."""
    rows = []
    with port_forward("grafana", 80) as grafana:
        dashboard = http_json(f"{grafana}/api/dashboards/uid/{uid}")["dashboard"]
        variables = {v["name"]: str(v.get("current", {}).get("value", ""))
                     for v in (dashboard.get("templating") or {}).get("list") or []}
        fill = re.compile(r"\$\{?(" + "|".join(map(re.escape, variables)) + r")\b\}?") if variables else None
        for panel in dashboard["panels"]:
            targets = panel.get("targets") or []
            if not targets:
                continue
            queries = [{**t, "datasource": t.get("datasource") or panel.get("datasource"), "intervalMs": 15000,
                        "maxDataPoints": 300} for t in targets]
            for q in queries:
                if fill and "expr" in q:
                    q["expr"] = fill.sub(lambda m: variables[m.group(1)], q["expr"])
            results = http_json(f"{grafana}/api/ds/query", {"from": since, "to": "now", "queries": queries})["results"]
            with_data = 0
            for target in targets:
                frames = results.get(target["refId"], {}).get("frames", [])
                if any(frame["data"]["values"] and any(v is not None for v in frame["data"]["values"][-1])
                       for frame in frames):
                    with_data += 1
            rows.append((panel["title"], with_data, len(targets), panel.get("description", "").startswith(QUIET)))
    return rows


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "query":
        print_queries(argv[1:])
    elif argv == ["targets"]:
        print_targets()
    elif argv[:1] == ["alerts"] and len(argv) <= 2:
        print_alerts(int(argv[1]) if len(argv) == 2 else 10)
    elif len(argv) == 2 and argv[0] == "panels":
        rows = panel_data(argv[1])
        states = []
        for title, with_data, total, quiet in rows:
            # An alerts panel's queries return data only while their alerts fire: any of them may be empty.
            if quiet:
                state = "ok" if with_data else "quiet"
            else:
                state = "ok" if with_data == total else "NO DATA"
            states.append(state)
            print(f"    {state:<8} {with_data}/{total} queries  {title}")
        shown, quiet = states.count("ok"), states.count("quiet")
        print(f"    {shown} of {len(rows)} panels show data" + (f"; {quiet} empty while no alert fires" if quiet else ""))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
