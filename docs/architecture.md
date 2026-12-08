# Architecture

Two diagrams: the components and how data moves between them, and the path one request's metrics take to a
dashboard panel. The [README](../README.md) has the commands, and the [runbook](runbook.md) the day-to-day
operations.

## Components

```mermaid
flowchart LR
  person["Engineer: make up, make load, make faults"]
  repo[("Git repo: Helm values, rules, dashboards, manifests")]
  ci["GitHub Actions: make lint, make selftest, make smoke"]

  subgraph cluster["kind cluster slo, one node"]
    kubelet["kubelet with cAdvisor: CPU and memory of every pod"]
    subgraph demo["namespace demo"]
      settings[("ConfigMaps: loadgen rate, slo-demo faults")]
      loadgen["loadgen: steady requests per second, open loop"]
      service["slo-demo: 2 pods, FastAPI with the OpenTelemetry SDK"]
    end
    subgraph monitoring["namespace monitoring"]
      collector["OpenTelemetry Collector: OTLP in, Prometheus exporter out"]
      prometheus["Prometheus: scrapes, stores, evaluates rules"]
      alertmanager["Alertmanager: null receiver"]
      grafana["Grafana: data source and dashboards provisioned from Git"]
    end
  end

  repo -->|make up: helm upgrade and kubectl apply| cluster
  repo -->|pull request| ci
  person -->|make grafana: port-forward| grafana
  settings -.->|mounted files, re-read every second| loadgen
  settings -.->|mounted files, re-read every second| service
  loadgen -->|GET /work| service
  service -->|OTLP/HTTP every 5 s| collector
  prometheus -->|scrape :8889 every 15 s| collector
  prometheus -->|scrape every 15 s| kubelet
  prometheus -->|alerts, none yet| alertmanager
  grafana -->|PromQL| prometheus
```

Everything runs on one kind node. `make up` installs the monitoring stack from three upstream Helm charts (Prometheus
with Alertmanager, the OpenTelemetry Collector and Grafana) with the values in `deploy/helm/`, then applies the
service and the load generator from `deploy/app/`.

The service never talks to Prometheus. It pushes its metrics to the collector over OTLP; the collector's Prometheus
exporter turns them into a page that Prometheus scrapes. Prometheus also scrapes itself, the collector's own
telemetry, Alertmanager, and the kubelet's cAdvisor for the CPU and memory of every pod.

Two ConfigMaps hold the only settings that change while it runs: the load generator's rate, and the service's error
rate and added latency. Both are mounted as files that the programs re-read every second, so `make load` and
`make faults` take effect without a restart or a redeploy.

Alertmanager receives no alerts yet and routes everything to a receiver with no integrations. The next step adds the
SLO rules and the burn-rate alerts it will route.

## One request's metrics, from the service to a dashboard panel

```mermaid
sequenceDiagram
  participant L as loadgen
  participant S as slo-demo pod
  participant C as OTel Collector
  participant P as Prometheus
  participant G as Grafana
  L->>S: GET /work on a new connection
  S-->>L: 200, or 500 at the injected error rate
  Note over S: the middleware adds 1 to the request counter and the duration to the histogram, in memory
  S->>C: every 5 s, OTLP/HTTP POST /v1/metrics with the cumulative totals
  Note over C: memory_limiter, batch, then the Prometheus exporter keeps the latest value of each series
  P->>C: every 15 s, GET /metrics on port 8889
  Note over P: stores slo_demo_requests_total and http_server_request_duration_seconds_bucket
  Note over P: every 15 s, the recording rules store the per-minute rates for the dashboard's top row
  G->>P: every 10 s, one range query per panel
  P-->>G: the series, drawn as rate, error ratio and percentiles
```

The service counts each request (`slo_demo_requests_total`, labelled with the route, method, status code and status
class) and records its duration in a histogram (`http_server_request_duration_seconds`, buckets from 5 ms to 10 s).
The OpenTelemetry SDK keeps cumulative totals in memory and exports them every five seconds.

The collector keeps no history: its Prometheus exporter serves the latest value of each series and drops a series five
minutes after its last update, so the series of a deleted pod disappear on their own. Prometheus adds the history,
and Grafana computes rates and percentiles from it with PromQL.

Each stage adds delay: up to 5 s to export, 15 s to scrape, 15 s to evaluate a rule and 10 s to refresh the
dashboard, so a change in the service shows on a panel within about 45 seconds; the one-minute rate windows then
take another minute to reflect it fully.
