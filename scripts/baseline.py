#!/usr/bin/env python3
"""The baseline: steady load with no injected faults for a fixed time, measured by Prometheus from the service's
OpenTelemetry metrics (server side), by the load generator's own reports (client side) and by cAdvisor (resource use).
Writes the numbers, the timings and the raw output to docs/baseline.md.

  scripts/baseline.py [--minutes 10] [--rate 20] [--warmup 60] [--output docs/baseline.md]

Needs the stack from `make up`. Takes the warm-up plus the given minutes; prints a line a minute.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("KUBECONFIG", str(ROOT / ".kube" / "config"))
os.environ["PATH"] = f"{ROOT / 'bin'}{os.pathsep}{os.environ['PATH']}"

import prom  # noqa: E402  (scripts/prom.py, found through the path set above)

WORK = 'job="slo-demo", http_route="/work"'
PODS = 'container!="", namespace=~"demo|monitoring"'


class Output:
    """Prints each line and keeps it for the raw output section of the report."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, line: str = "") -> None:
        print(line, flush=True)
        self.lines.append(line)


def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, cwd=ROOT)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(command)}: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def restarts() -> dict[str, int]:
    pods = json.loads(run(["kubectl", "get", "pods", "--all-namespaces", "--output", "json"]))["items"]
    return {f"{p['metadata']['namespace']}/{p['metadata']['name']}":
            sum(c.get("restartCount", 0) for c in p["status"].get("containerStatuses") or []) for p in pods}


def by_label(expr: str, label: str, at: float) -> dict[str, float]:
    return {s["metric"].get(label, "-"): float(s["value"][1]) for s in prom.query(expr, at)}


def by_pod(expr: str, at: float) -> dict[str, float]:
    return {f"{s['metric']['namespace']}/{s['metric']['pod']}": float(s["value"][1]) for s in prom.query(expr, at)}


def ms(value: float | None) -> str:
    return "no data" if value is None else f"{value * 1000:.1f} ms"


def mib(value: float | None) -> str:
    return "no data" if value is None else f"{value / 2**20:.0f} MiB"


def client_view(start: float, end: float) -> dict:
    """The load generator's 10-second reports that lie wholly inside the measured window, added up."""
    logs = run(["kubectl", "--namespace", "demo", "logs", "deployment/loadgen", f"--since-time={utc(start - 30)}"])
    reports = []
    for line in logs.splitlines():
        if line.startswith("{") and '"sent"' in line:
            report = json.loads(line)
            if report["ts"] - report["window_s"] >= start - 1 and report["ts"] <= end + 1:
                reports.append(report)
    if not reports:
        return {}
    responses: dict[str, int] = {}
    for report in reports:
        for status, count in report["responses"].items():
            responses[status] = responses.get(status, 0) + count
    seconds = sum(r["window_s"] for r in reports)

    def values(key: str) -> list[float]:
        return [r[key] for r in reports if r[key] is not None]

    return {
        "reports": len(reports), "seconds": seconds, "sent": sum(r["sent"] for r in reports),
        "skipped": sum(r["skipped"] for r in reports), "failed": sum(r["failed"] for r in reports),
        "responses": dict(sorted(responses.items())),
        "p50": statistics.median(values("p50_ms")), "p95": statistics.median(values("p95_ms")),
        "p99": statistics.median(values("p99_ms")), "p99_max": max(values("p99_ms")), "max": max(values("max_ms")),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--minutes", type=int, default=10)
    parser.add_argument("--rate", type=float, default=20)
    parser.add_argument("--warmup", type=int, default=60)
    parser.add_argument("--output", default="docs/baseline.md")
    args = parser.parse_args()
    window = f"{args.minutes}m"
    out = Output()
    began = time.time()

    out(f"$ make baseline MINUTES={args.minutes} RATE={args.rate:g}")
    out(f"{utc(began)} no faults, load {args.rate:g} req/s")
    for setting in (["faults", "0", "0"], ["load", f"{args.rate:g}"]):
        for line in run(["scripts/settings.sh", *setting]).splitlines():
            out(f"    {line.strip()}")
    before = restarts()
    out(f"{utc(time.time())} warm-up {args.warmup} s")
    time.sleep(args.warmup)

    start = time.time()
    end = start + args.minutes * 60
    out(f"{utc(start)} measuring for {args.minutes} min; each line is the last minute (the recording rules)")
    for minute in range(1, args.minutes + 1):
        time.sleep(max(0.0, start + minute * 60 - time.time()))
        rps = prom.scalar("sum(status_class:slo_demo_requests:rate1m)")
        errors = prom.scalar('(sum(status_class:slo_demo_requests:rate1m{status_class="5xx"}) or vector(0))'
                             " / sum(status_class:slo_demo_requests:rate1m)")
        p99 = prom.scalar("histogram_quantile(0.99, sum by (le) (le:http_server_request_duration_seconds_bucket:rate1m))")
        out(f"{utc(time.time())} minute {minute:>2}: {prom.fmt(rps, 'reqps')}, 5xx {prom.fmt(errors, 'ratio')}, "
            f"p99 {prom.fmt(p99, 's')}")
    time.sleep(max(0.0, end + 20 - time.time()))  # the last scrape of the window is in Prometheus
    out(f"{utc(time.time())} done; querying Prometheus at {utc(end)} over [{window}]")

    # Server side: the service's own metrics, as Prometheus has them.
    total = prom.scalar(f"sum(increase(slo_demo_requests_total{{{WORK}}}[{window}]))", end)
    rate = prom.scalar(f"sum(rate(slo_demo_requests_total{{{WORK}}}[{window}]))", end)
    classes = by_label(f"sum by (status_class) (increase(slo_demo_requests_total{{{WORK}}}[{window}]))",
                       "status_class", end)
    error_ratio = prom.scalar(f'(sum(rate(slo_demo_requests_total{{{WORK}, status_class="5xx"}}[{window}])) '
                              f"or vector(0)) / sum(rate(slo_demo_requests_total{{{WORK}}}[{window}]))", end)
    quantiles = {q: prom.scalar(f"histogram_quantile({q}, sum by (le) "
                                f"(rate(http_server_request_duration_seconds_bucket{{{WORK}}}[{window}])))", end)
                 for q in ("0.5", "0.95", "0.99")}
    mean = prom.scalar(f"sum(rate(http_server_request_duration_seconds_sum{{{WORK}}}[{window}])) / "
                       f"sum(rate(http_server_request_duration_seconds_count{{{WORK}}}[{window}]))", end)
    by_instance = by_label(f"sum by (instance) (rate(slo_demo_requests_total{{{WORK}}}[{window}]))", "instance", end)

    # Resource use: cAdvisor, through the kubelet. Averages use range selectors, which see only the samples inside
    # the window: cAdvisor's samples carry their own timestamps, so Prometheus writes no staleness marker when a pod
    # goes away, and an instant selector (in a subquery) would still see a pod deleted up to five minutes before.
    cpu = by_pod(f"sum by (namespace, pod) (rate(container_cpu_usage_seconds_total{{{PODS}}}[{window}]))", end)
    mem_avg = by_pod(f"sum by (namespace, pod) (avg_over_time(container_memory_working_set_bytes{{{PODS}}}"
                     f"[{window}]))", end)
    mem_max = by_pod(f"max_over_time(sum by (namespace, pod) (container_memory_working_set_bytes{{{PODS}}})"
                     f"[{window}:15s])", end)
    ns_cpu = by_label(f'sum by (namespace) (rate(container_cpu_usage_seconds_total{{container!=""}}[{window}]))',
                      "namespace", end)
    ns_mem = by_label(f'sum by (namespace) (avg_over_time(container_memory_working_set_bytes{{container!=""}}'
                      f"[{window}]))", "namespace", end)
    node_cpu = prom.scalar(f'sum(rate(container_cpu_usage_seconds_total{{id="/"}}[{window}]))', end)
    node_mem = prom.scalar(f'sum(avg_over_time(container_memory_working_set_bytes{{id="/"}}[{window}]))', end)
    node_mem_max = prom.scalar(f'sum(max_over_time(container_memory_working_set_bytes{{id="/"}}[{window}]))', end)
    series = prom.scalar("sum(prometheus_tsdb_head_series)", end)
    samples = prom.scalar(f"sum(rate(prometheus_tsdb_head_samples_appended_total[{window}]))", end)
    points = prom.scalar(f"sum(rate(otelcol_receiver_accepted_metric_points[{window}]))", end)

    client = client_view(start, end)
    after = restarts()
    restarted = {pod: after[pod] - before.get(pod, 0) for pod in after if after[pod] != before.get(pod, 0)}
    docker = run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}, CPU {{.CPUPerc}}", "slo-control-plane"])
    docker_info = run(["docker", "info", "--format", "{{.ServerVersion}}|{{.NCPU}}|{{.MemTotal}}|{{.OperatingSystem}}"])
    node = json.loads(run(["kubectl", "get", "nodes", "--output", "json"]))["items"][0]["status"]["nodeInfo"]
    finished = time.time()

    out()
    out(f"server side, {window} to {utc(end)}:")
    out(f"    requests {total:,.0f} ({prom.fmt(rate, 'reqps')}); by status class "
        + ", ".join(f"{k} {v:,.0f}" for k, v in sorted(classes.items())))
    out(f"    error ratio {prom.fmt(error_ratio, 'ratio')}; p50 {ms(quantiles['0.5'])}, p95 {ms(quantiles['0.95'])}, "
        f"p99 {ms(quantiles['0.99'])}, mean {ms(mean)}")
    out("    by pod: " + ", ".join(f"{k} {v:.2f} req/s" for k, v in sorted(by_instance.items())))
    if client:
        out(f"client side ({client['reports']} reports, {client['seconds']:.0f} s): sent {client['sent']:,}, "
            f"responses {client['responses']}, failed {client['failed']}, skipped {client['skipped']}; "
            f"per-report median p50 {client['p50']:.1f} ms, p95 {client['p95']:.1f} ms, p99 {client['p99']:.1f} ms; "
            f"worst p99 {client['p99_max']:.1f} ms; max {client['max']:.1f} ms")
    out("resource use (cAdvisor), CPU averaged over the window, memory average / maximum:")
    for pod in sorted(mem_avg, key=lambda p: -mem_avg[p]):
        out(f"    {pod:<52} {cpu.get(pod, 0):.3f} cores  {mib(mem_avg[pod])} / {mib(mem_max.get(pod))}")
    out(f"    {'these pods':<52} {sum(cpu.values()):.3f} cores  {mib(sum(mem_avg.values()))}")
    for ns in sorted(ns_cpu, key=lambda n: -ns_mem.get(n, 0)):
        out(f"    namespace {ns:<42} {ns_cpu[ns]:.3f} cores  {mib(ns_mem.get(ns))}")
    out(f"    {'whole node (cgroup /)':<52} {node_cpu:.3f} cores  {mib(node_mem)} / {mib(node_mem_max)}")
    out(f"    docker stats {docker}")
    out(f"prometheus head series {series:.0f}, {samples:.1f} samples/s appended; collector {points:.1f} metric points/s")
    out(f"pod restarts during the run: {restarted or 'none'}")
    out(f"{utc(finished)} finished in {finished - began:.0f} s")

    idle_file = ROOT / ".cache" / "idle-memory.txt"
    idle = idle_file.read_text().split() if idle_file.is_file() else []
    if idle:
        out(f"idle node memory when make up created the cluster ({idle[0]}): {idle[1]}")
    docker_version, cpus, memory, os_name = docker_info.split("|")
    write_report(Path(args.output), args, {
        "began": began, "start": start, "end": end, "finished": finished, "window": window, "total": total,
        "rate": rate, "classes": classes, "error_ratio": error_ratio, "quantiles": quantiles, "mean": mean,
        "by_instance": by_instance, "cpu": cpu, "mem_avg": mem_avg, "mem_max": mem_max, "ns_cpu": ns_cpu,
        "ns_mem": ns_mem, "node_cpu": node_cpu, "node_mem": node_mem, "node_mem_max": node_mem_max,
        "series": series, "samples": samples, "points": points, "client": client, "restarted": restarted,
        "docker": docker, "docker_version": docker_version, "cpus": cpus, "memory": int(memory), "os": os_name,
        "kubelet": node["kubeletVersion"], "runtime": node["containerRuntimeVersion"],
        "idle": idle[1] if idle else None,
    }, out.lines)
    print(f"wrote {args.output}")
    return 0


def write_report(path: Path, args: argparse.Namespace, m: dict, raw: list[str]) -> None:
    env = dict(line.split("=", 1) for line in (ROOT / "versions.env").read_text().splitlines()
               if line and not line.startswith("#") and "=" in line)
    q = m["quantiles"]
    client = m["client"]
    lines = [
        "# Baseline: steady load, no injected faults",
        "",
        f"Measured on {utc(m['start'])[:10]} by `make baseline` (scripts/baseline.py), which wrote this file. "
        f"Load: {args.rate:g} requests per second from the load generator (open loop, one connection per request), "
        f"for {args.minutes} minutes after a {args.warmup}-second warm-up. Faults: error_rate 0, added_latency_ms 0.",
        "",
        f"Machine: one kind node, Kubernetes {m['kubelet']} ({m['runtime']}), on Docker {m['docker_version']} "
        f"({m['os']}): {m['cpus']} CPUs and {m['memory'] / 2**30:.1f} GiB shared by everything. "
        f"Stack: Prometheus {env['PROMETHEUS_VERSION']}, Alertmanager {env['ALERTMANAGER_VERSION']}, "
        f"OpenTelemetry Collector {env['OTELCOL_VERSION']}, Grafana {env['GRAFANA_VERSION']}, the service on "
        f"Python {env['PYTHON_IMAGE'].split(':')[1].split('-')[0]} (2 replicas).",
        "",
        f"Timings: started {utc(m['began'])}, measured {utc(m['start'])} to {utc(m['end'])}, finished "
        f"{utc(m['finished'])} ({m['finished'] - m['began']:.0f} s in all).",
        "",
        "## The service, server side",
        "",
        "From the service's OpenTelemetry metrics, through the collector, as Prometheus has them; queried at the end "
        f"of the window over [{m['window']}]. The percentiles are estimated from the latency histogram's buckets "
        "(5, 10, 25, 50 ms and up), so they are interpolated within a bucket, not exact.",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Requests | {m['total']:,.0f} ({m['rate']:.2f} per second) |",
        "| By status class | " + ", ".join(f"{k}: {v:,.0f}" for k, v in sorted(m["classes"].items())) + " |",
        f"| Error ratio (5xx) | {m['error_ratio'] * 100:.3f} % |",
        f"| Latency p50 / p95 / p99 | {ms(q['0.5'])} / {ms(q['0.95'])} / {ms(q['0.99'])} |",
        f"| Mean latency | {ms(m['mean'])} |",
        "| Per pod | " + ", ".join(f"{k}: {v:.2f} req/s" for k, v in sorted(m["by_instance"].items())) + " |",
        "",
    ]
    if client:
        lines += [
            "## The service, client side",
            "",
            f"From the load generator's {client['reports']} ten-second reports inside the window ({client['seconds']:.0f} s). "
            "Its latencies include opening a connection for every request. A percentile cannot be added up across "
            "reports, so this gives the median of the reports' values and the worst one.",
            "",
            "| Measure | Value |",
            "|---|---|",
            f"| Sent | {client['sent']:,} ({client['sent'] / client['seconds']:.2f} per second) |",
            "| Responses | " + ", ".join(f"{k}: {v:,}" for k, v in client["responses"].items()) + " |",
            f"| Failed (timeout or connection error) / skipped (too many in flight) | {client['failed']} / {client['skipped']} |",
            f"| Latency p50 / p95 / p99, median report | {client['p50']:.1f} / {client['p95']:.1f} / {client['p99']:.1f} ms |",
            f"| Worst report's p99; slowest request | {client['p99_max']:.1f} ms; {client['max']:.1f} ms |",
            "",
        ]
    lines += [
        "## Resource use",
        "",
        "cAdvisor through the kubelet: CPU averaged over the window, memory (working set) average and maximum.",
        "",
        "| Pod | CPU (cores) | Memory avg | Memory max |",
        "|---|---|---|---|",
    ]
    for pod in sorted(m["mem_avg"], key=lambda p: -m["mem_avg"][p]):
        lines.append(f"| {pod} | {m['cpu'].get(pod, 0):.3f} | {mib(m['mem_avg'][pod])} | {mib(m['mem_max'].get(pod))} |")
    lines += [
        f"| **These pods** | **{sum(m['cpu'].values()):.3f}** | **{mib(sum(m['mem_avg'].values()))}** | |",
        "",
        "| Namespace | CPU (cores) | Memory avg |",
        "|---|---|---|",
    ]
    for ns in sorted(m["ns_cpu"], key=lambda n: -m["ns_mem"].get(n, 0)):
        lines.append(f"| {ns} | {m['ns_cpu'][ns]:.3f} | {mib(m['ns_mem'].get(ns))} |")
    lines += [
        f"| **Whole node** (cgroup /) | **{m['node_cpu']:.3f}** | **{mib(m['node_mem'])}** (max {mib(m['node_mem_max'])}) |",
        "",
        *([f"The node used {m['idle']} when `make up` created it, before anything was installed (`docker stats`, "
           "15 s after the control plane was ready).", ""] if m["idle"] else []),
        f"`docker stats` on the node at the end: {m['docker']}. Prometheus held {m['series']:.0f} series in its head "
        f"block and appended {m['samples']:.1f} samples a second; the collector accepted {m['points']:.1f} metric "
        f"points a second. Pod restarts during the run: {m['restarted'] or 'none'}.",
        "",
        "## Raw output",
        "",
        "```text",
        *raw,
        "```",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
