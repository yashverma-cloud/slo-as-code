# Architecture

Four diagrams: the components and how data moves between them, the path one request's metrics take to a dashboard
panel, how an SLO written in Git becomes rules in Prometheus, and the path of an alert from a rule to the alert log.
The [README](../README.md) has the commands, and the [runbook](runbook.md) the day-to-day operations.

## Components

```mermaid
flowchart LR
  person["Engineer: make up, make load, make faults"]
  repo[("Git repo: SLO specs, Helm values, rules, dashboards, manifests")]
  ci["GitHub Actions: make lint, make selftest, make secret-scan, make smoke"]

  subgraph cluster["kind cluster slo, one node"]
    kubelet["kubelet with cAdvisor: CPU and memory of every pod"]
    subgraph demo["namespace demo"]
      settings[("ConfigMaps: loadgen rate, slo-demo faults")]
      loadgen["loadgen: steady requests per second, open loop"]
      service["slo-demo: 2 pods, FastAPI with the OpenTelemetry SDK"]
    end
    subgraph monitoring["namespace monitoring"]
      collector["OpenTelemetry Collector: OTLP in, Prometheus exporter out"]
      prometheus["Prometheus: scrapes, stores, evaluates the SLO and threshold rules"]
      alertmanager["Alertmanager: routes by severity, page or ticket"]
      alertlog["alert log: logs every alert it receives, one JSON line each"]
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
  prometheus -->|firing and resolved alerts| alertmanager
  alertmanager -->|webhook POST /page or /ticket| alertlog
  person -->|make alerts| alertlog
  grafana -->|PromQL| prometheus
```

Everything runs on one kind node. `make up` installs the monitoring stack from three upstream Helm charts (Prometheus
with Alertmanager, the OpenTelemetry Collector and Grafana) with the values in `deploy/helm/`, then applies the
service and the load generator from `deploy/app/` and the alert log from `deploy/alert-log/`.

The service never talks to Prometheus. It pushes its metrics to the collector over OTLP; the collector's Prometheus
exporter turns them into a page that Prometheus scrapes. Prometheus also scrapes itself, the collector's own
telemetry, Alertmanager, and the kubelet's cAdvisor for the CPU and memory of every pod.

Two ConfigMaps hold the only settings that change while it runs: the load generator's rate, and the service's error
rate and added latency. Both are mounted as files that the programs re-read every second, so `make load` and
`make faults` take effect without a restart or a redeploy.

Alertmanager routes every alert by its `severity` label: `page` and `ticket` go to the alert log, each on its own
path, and anything else to a receiver with no integrations (`make lint` fails if any alert rule would land there).
The alert log stands in for a pager and a ticket queue. It runs from the service's image and keeps nothing outside
the cluster.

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

## From an SLO in Git to rules in Prometheus

```mermaid
flowchart LR
  spec[("slo/slo-demo.yml: two SLOs, 30 days")]
  live[("slo/live-x60/: the same SLOs, windows divided by 60")]
  sloth["make slo-generate: sloth generate"]
  rules[("rules/*-slos*.rules.yml, committed")]
  naive[("rules/naive.rules.yml, written by hand")]
  tests[("rules/tests/: promtool unit tests")]
  lint["make lint, in CI: regenerate and diff, promtool check rules, promtool test rules"]
  helm["make up: helm upgrade, one --set-file per rule file"]
  prometheus["Prometheus: /etc/config/*.rules.yml, reloaded on change"]

  spec --> sloth
  live --> sloth
  sloth --> rules
  rules --> lint
  naive --> lint
  tests --> lint
  rules --> helm
  naive --> helm
  helm --> prometheus
```

An SLO is a few lines of YAML in `slo/`: the objective, the queries that count bad and total requests, and the alert
names. Sloth turns each spec into a rule file: recording rules for the error ratio over every window, the
objective and the budget left, and two alerts per SLO, a page and a ticket, each over two pairs of windows.

The generated files are committed, so a review shows the PromQL that will run. `make lint` regenerates them into a
scratch folder and fails if they differ from Git, so a spec cannot change without its rules, and a generated file
cannot be edited by hand. It also fails if the live spec in `slo/live-x60/` stops matching the production SLOs.

`make up` hands every `rules/*.rules.yml` to the same Helm release as before; the chart writes them into the
server's ConfigMap and its config reloader reloads Prometheus. The promtool unit tests replay synthetic series
through the same files, days of them, to check when each alert fires and when it stays quiet.

## An alert, from a rule to the alert log

```mermaid
sequenceDiagram
  participant P as Prometheus
  participant A as Alertmanager
  participant L as alert log
  Note over P: every 15 s, recording rules store the error ratio over each window (5 min to 3 days)
  Note over P: the page alert: both windows of a pair above their burn-rate threshold
  P->>A: the alert, firing, with its labels (severity page or ticket)
  Note over A: route on severity. A page waits 10 s to group, a ticket 1 min
  A->>L: webhook POST /page or /ticket, a JSON notification
  Note over L: one log line per alert: time received, receiver, status, name, labels
  P->>A: resolved, once a window of each pair falls below its threshold
  A->>L: POST again, status resolved
```

Each alert compares two windows at once. The long one shows that enough budget has gone; the short one shows it
is still going, so the alert stops soon after the failure does. A page needs 2 % of the 30-day budget spent in an
hour, or 5 % in six hours; a ticket 10 % in a day or in three days.

Alertmanager groups alerts by name and severity, waits before the first notification (10 s for a page, a minute for
a ticket) and sends resolved notifications too. The alert log prints one JSON line per alert, so `make alerts` and
`kubectl logs` show what was sent, to which receiver and when it arrived: that is what `make scenarios` times.
