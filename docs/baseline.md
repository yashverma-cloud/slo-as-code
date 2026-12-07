# Baseline: steady load, no injected faults

Measured on 2026-12-07 by `make baseline` (scripts/baseline.py), which wrote this file. Load: 20 requests per second from the load generator (open loop, one connection per request), for 10 minutes after a 60-second warm-up. Faults: error_rate 0, added_latency_ms 0.

Machine: one kind node, Kubernetes v1.37.0 (containerd://2.3.4), on Docker 29.1.3 (Ubuntu 26.04 LTS): 8 CPUs and 3.8 GiB shared by everything. Stack: Prometheus v3.16.0, Alertmanager v0.35.1, OpenTelemetry Collector 0.166.0, Grafana 13.3.2, the service on Python 3.14.10 (2 replicas).

Timings: started 2026-12-07T13:40:18Z, measured 2026-12-07T13:41:20Z to 2026-12-07T13:51:20Z, finished 2026-12-07T13:51:48Z (691 s in all).

## The service, server side

From the service's OpenTelemetry metrics, through the collector, as Prometheus has them; queried at the end of the window over [10m]. The percentiles are estimated from the latency histogram's buckets (5, 10, 25, 50 ms and up), so they are interpolated within a bucket, not exact.

| Measure | Value |
|---|---|
| Requests | 12,014 (20.02 per second) |
| By status class | 2xx: 12,014 |
| Error ratio (5xx) | 0.000 % |
| Latency p50 / p95 / p99 | 7.1 ms / 21.2 ms / 24.3 ms |
| Mean latency | 6.9 ms |
| Per pod | slo-demo-9b6f9b476-h5kkz: 10.04 req/s, slo-demo-9b6f9b476-lnbrw: 9.98 req/s |

## The service, client side

From the load generator's 59 ten-second reports inside the window (590 s). Its latencies include opening a connection for every request. A percentile cannot be added up across reports, so this gives the median of the reports' values and the worst one.

| Measure | Value |
|---|---|
| Sent | 11,800 (20.00 per second) |
| Responses | 200: 11,800 |
| Failed (timeout or connection error) / skipped (too many in flight) | 0 / 0 |
| Latency p50 / p95 / p99, median report | 10.0 / 20.0 / 22.9 ms |
| Worst report's p99; slowest request | 27.6 ms; 39.5 ms |

## Resource use

cAdvisor through the kubelet: CPU averaged over the window, memory (working set) average and maximum.

| Pod | CPU (cores) | Memory avg | Memory max |
|---|---|---|---|
| monitoring/grafana-5b69bf6dbf-xxbmr | 0.040 | 386 MiB | 392 MiB |
| monitoring/prometheus-server-6d7d6989d4-4hdb4 | 0.017 | 87 MiB | 91 MiB |
| demo/slo-demo-9b6f9b476-lnbrw | 0.101 | 56 MiB | 58 MiB |
| demo/slo-demo-9b6f9b476-h5kkz | 0.108 | 54 MiB | 55 MiB |
| monitoring/otel-collector-df668487f-g92v2 | 0.005 | 37 MiB | 38 MiB |
| monitoring/prometheus-alertmanager-0 | 0.005 | 34 MiB | 35 MiB |
| demo/loadgen-56878bf675-m5ttn | 0.048 | 20 MiB | 20 MiB |
| **These pods** | **0.323** | **673 MiB** | |

| Namespace | CPU (cores) | Memory avg |
|---|---|---|
| monitoring | 0.067 | 543 MiB |
| kube-system | 0.266 | 438 MiB |
| demo | 0.256 | 130 MiB |
| local-path-storage | 0.000 | 11 MiB |
| **Whole node** (cgroup /) | **0.797** | **1586 MiB** (max 1598 MiB) |

The node used 619.8MiB when `make up` created it, before anything was installed (`docker stats`, 15 s after the control plane was ready).

`docker stats` on the node at the end: 1.544GiB / 3.778GiB, CPU 86.68%. Prometheus held 1938 series in its head block and appended 128.5 samples a second; the collector accepted 1.6 metric points a second. Pod restarts during the run: none.

## Raw output

```text
$ make baseline MINUTES=10 RATE=20
2026-12-07T13:40:18Z no faults, load 20 req/s
    already set: {"added_latency_ms":"0","error_rate":"0"}
    already set: {"rate":"20"}
2026-12-07T13:40:20Z warm-up 60 s
2026-12-07T13:41:20Z measuring for 10 min; each line is the last minute (the recording rules)
2026-12-07T13:42:21Z minute  1: 20.02 req/s, 5xx 0.000 %, p99 24.1 ms
2026-12-07T13:43:21Z minute  2: 20.04 req/s, 5xx 0.000 %, p99 24.3 ms
2026-12-07T13:44:21Z minute  3: 20.00 req/s, 5xx 0.000 %, p99 24.1 ms
2026-12-07T13:45:21Z minute  4: 20.07 req/s, 5xx 0.000 %, p99 24.2 ms
2026-12-07T13:46:21Z minute  5: 19.98 req/s, 5xx 0.000 %, p99 24.4 ms
2026-12-07T13:47:21Z minute  6: 20.02 req/s, 5xx 0.000 %, p99 24.2 ms
2026-12-07T13:48:21Z minute  7: 20.02 req/s, 5xx 0.000 %, p99 24.2 ms
2026-12-07T13:49:21Z minute  8: 20.04 req/s, 5xx 0.000 %, p99 24.3 ms
2026-12-07T13:50:21Z minute  9: 20.04 req/s, 5xx 0.000 %, p99 24.2 ms
2026-12-07T13:51:21Z minute 10: 20.02 req/s, 5xx 0.000 %, p99 24.3 ms
2026-12-07T13:51:40Z done; querying Prometheus at 2026-12-07T13:51:20Z over [10m]

server side, 10m to 2026-12-07T13:51:20Z:
    requests 12,014 (20.02 req/s); by status class 2xx 12,014
    error ratio 0.000 %; p50 7.1 ms, p95 21.2 ms, p99 24.3 ms, mean 6.9 ms
    by pod: slo-demo-9b6f9b476-h5kkz 10.04 req/s, slo-demo-9b6f9b476-lnbrw 9.98 req/s
client side (59 reports, 590 s): sent 11,800, responses {'200': 11800}, failed 0, skipped 0; per-report median p50 10.0 ms, p95 20.0 ms, p99 22.9 ms; worst p99 27.6 ms; max 39.5 ms
resource use (cAdvisor), CPU averaged over the window, memory average / maximum:
    monitoring/grafana-5b69bf6dbf-xxbmr                  0.040 cores  386 MiB / 392 MiB
    monitoring/prometheus-server-6d7d6989d4-4hdb4        0.017 cores  87 MiB / 91 MiB
    demo/slo-demo-9b6f9b476-lnbrw                        0.101 cores  56 MiB / 58 MiB
    demo/slo-demo-9b6f9b476-h5kkz                        0.108 cores  54 MiB / 55 MiB
    monitoring/otel-collector-df668487f-g92v2            0.005 cores  37 MiB / 38 MiB
    monitoring/prometheus-alertmanager-0                 0.005 cores  34 MiB / 35 MiB
    demo/loadgen-56878bf675-m5ttn                        0.048 cores  20 MiB / 20 MiB
    these pods                                           0.323 cores  673 MiB
    namespace monitoring                                 0.067 cores  543 MiB
    namespace kube-system                                0.266 cores  438 MiB
    namespace demo                                       0.256 cores  130 MiB
    namespace local-path-storage                         0.000 cores  11 MiB
    whole node (cgroup /)                                0.797 cores  1586 MiB / 1598 MiB
    docker stats 1.544GiB / 3.778GiB, CPU 86.68%
prometheus head series 1938, 128.5 samples/s appended; collector 1.6 metric points/s
pod restarts during the run: none
2026-12-07T13:51:48Z finished in 691 s
idle node memory when make up created the cluster (2026-12-07T13:32:50Z): 619.8MiB
```
