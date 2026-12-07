# Case study notes

Facts for a later write-up: no story yet, only what the problem is, what was built, what was measured and where it
stops. Two steps: 1, the platform and a service whose failures can be induced and measured; 2, the SLOs as code and
the burn-rate alerts, proved with induced failures. Each step appends its own sections.

## Problem

- Threshold alerts (error rate above 5 percent for 5 minutes, p99 above 500 ms) page for short blips that cost users
  almost nothing, and stay quiet through a slow leak that spends a month's error budget in days. A page should depend
  on how fast the error budget is being spent.
- An SLO has to mean the same thing on the dashboard, in the alerts and in the review. Written once as code and
  turned into rules by a tool, it stays in step; rules written by hand in three places drift.
- An alert is only trusted once it has been seen to fire for the failure it is meant to catch, and to stay quiet for
  the ones it is not. That needs a service whose failures can be induced on demand and repeated, and a baseline to
  compare them with.
- Monitoring configuration breaks in ways that show only when it is needed: a typo in a rule, a dashboard query that
  matches nothing, a scrape port that moved. Those mistakes should fail before review, not during an incident.

## What was built (step 1: the platform and the measurable service)

- A one-node kind cluster, its node image pinned by digest, with `make up`, `make down` and `make status`. Every tool
  is downloaded into the repository folder and checked against its sha256; every version, checksum and image digest
  lives in `versions.env`. No sudo.
- A FastAPI service with one endpoint that does some CPU work, instrumented with the OpenTelemetry SDK: a request
  counter labelled with the status class, and a latency histogram. Its error rate and added latency come from a
  mounted ConfigMap that it re-reads every second, so they change at runtime with no restart or redeploy. Two
  replicas; probes, requests and limits; a non-root user and a read-only root filesystem; dependencies pinned by hash.
- A load generator from the same image: open loop at a rate set in a ConfigMap, one connection per request, with a
  report every ten seconds.
- The OpenTelemetry Collector (OTLP/HTTP in, Prometheus exporter out); Prometheus from the community chart, server
  only, with recording rules and their unit test; Alertmanager with a receiver that sends nowhere; Grafana with its
  data source and dashboard provisioned from Git. All three charts are installed by Helm, run by make.
- A dashboard with request rate, error ratio, latency percentiles, the injected faults beside their effect, the CPU
  and memory of every pod, and an empty "Error budget" row for step 2.
- `make baseline`: steady load with no faults for a set time, measured from three sides (Prometheus, the load
  generator, cAdvisor), written to `docs/baseline.md` with the raw output.
- Checks: `make lint` (9 checks, the same script CI runs), `make selftest` (one planted error per check, 15 in all,
  each must be caught), `make smoke` (the image, run read-only in Docker, follows a fault change with no restart).
  CI runs all three on every pull request with a read-only token and actions pinned by commit.

## Results (step 1, measured 7 Dec 2026 on a laptop: WSL2, 8 CPUs, 3.8 GiB of memory)

Every number below comes from a command's own output; `docs/baseline.md` has the baseline's raw output.

| Step | Measured |
|---|---|
| `make tools`, nothing downloaded | 64 s for the eight tools |
| `make up`, no cluster (final pass) | 384 s: cluster 83 s, service image 21 s, Prometheus and Alertmanager 78 s, collector 19 s, Grafana 148 s, the service and the load generator 16 s, first metrics in Prometheus 17 s. An earlier pass took 385 s. Most of it is pulling images into the new node. |
| `make up` again, nothing changed | 14 s, nothing restarted; 86 s before the two fixes below (Grafana restarted, the image loaded again) |
| Idle node, 15 s after the control plane was ready | 620 to 750 MiB over three cluster creations (`docker stats`) |
| The node 2 minutes after `make up` | 1.59 GiB of 3.78 GiB (`docker stats`); the stack's pods 693 MiB, 411 MiB of it Grafana while it settles |
| `make status` | all 5 scrape targets up; all 10 dashboard panels return data through Grafana |
| `make faults ERROR_RATE=0.2 LATENCY_MS=150` | applied by the two pods after 13 and 14 s; the next minute: 19.1 % of requests 5xx, p50 175 ms and p99 248 ms (estimates from the 100 to 250 ms bucket) |
| `make faults` to clear them | applied after 11 s |
| `make load RATE=40`, then back to 20 | applied after 7 s and 3 s; at 40 req/s: p50 7.8 ms, p99 23.6 ms, no errors |
| Baseline: 20 req/s for 10 minutes, no faults, on the fresh stack | 12,014 requests (20.02 per second), 0 errors; p50 7.1 ms, p95 21.2 ms, p99 24.3 ms (histogram); the load generator's own view: 11,800 sent, all 200, median p99 22.9 ms, slowest request 39.5 ms. The stack's pods 0.32 cores and 673 MiB; the whole node 0.80 cores and 1,586 MiB; no restarts. Details in `docs/baseline.md` |
| Baseline, an earlier run on an older stack (Grafana restarted 3 minutes before) | 12,011 requests, 0 errors; p50 7.7 ms, p95 20.5 ms, p99 24.2 ms; the stack's pods 546 MiB, the difference almost all Grafana (274 MiB against 386 MiB) |
| `make smoke` | the image (56 MB) runs read-only as uid 10001; a fault change applied 0.5 to 0.6 s after the file changed, with no restart |
| `make lint` | 9 checks in 8.7 s locally |
| `make selftest` | 15 of 15 planted errors caught, 28 s locally |
| CI, first run on the pull request | green: lint 20 s, selftest 26 s, smoke 25 s |
| `make down` | 12 to 14 s |

`make selftest` in CI, on the second push (temporary paths shortened, long lines cut):

```text
==> one planted error per copy; each must make its check fail
    caught  yamllint     a key given twice in a manifest
            ./deploy/app/namespace.yaml:3:1: [error] duplication of key "kind" in mapping (key-duplicates)
    caught  pins         an image by tag, not by digest
            error: app.yaml: Deployment loadgen: image slo-demo:latest is not pinned by digest (or is not APP_IMAGE slo-demo:0.1.0)
    caught  pins         an action by tag, not by commit
            error: ci.yaml: job lint: actions/checkout@v7 is not pinned to a commit
    caught  kubeconform  a misspelled field in a Deployment
            .../rendered/app.yaml - Deployment slo-demo is invalid: problem validating schema. Check JSON formatting: jsonschema validation 
    caught  prometheus   a scrape timeout longer than the scrape interval
            FAILED: parsing YAML file .../prometheus/config/prometheus.yml: global scrape timeout greater than scrape interval
    caught  rules        broken PromQL in a recording rule
            rules/slo-demo.rules.yml: 7:15: group "slo-demo-dashboard", rule 1, "status_class:slo_demo_requests:rate1m": could not parse exp
    caught  rules        a wrong expected value in a rule unit test
            FAILED:
    caught  alertmanager a route to a receiver that does not exist
            Checking '.../alertmanager/alertmanager.yml'  FAILED: undefined receiver "nobody" used in route
    caught  collector    a pipeline exporter that is not configured
            Error: service::pipelines::metrics: references exporter "debug" which is not configured
    caught  collector    the service sending its metrics to the wrong port
            error: the service sends to 'http://otel-collector.monitoring.svc:4317', which does not match the collector's OTLP/HTTP receiver
    caught  dashboards   a missing comma in a dashboard
            error: slo-demo.json: not valid JSON: Expecting ',' delimiter: line 7 column 3 (char 400)
    caught  dashboards   broken PromQL in a panel
            error: slo-demo.json: panel 4 ('Latency p99'), query A: .../queries.yml: 9:11: group "dashboard-queries", rule 3, "dashboard:slo
    caught  dashboards   a panel reading a data source that does not exist
            error: slo-demo.json: panel 2 ('Requests per second'): unknown data source {'type': 'prometheus', 'uid': 'prom'} (known: {'prome
    caught  dashboards   two panels on top of each other
            error: slo-demo.json: panel 3 ('Errors (5xx share)') overlaps slo-demo.json: panel 2 ('Requests per second')
    caught  unit         the service accepting an error rate above 1
            FAILED (failures=1)

==> all 15 planted errors caught
```

## Found along the way

- Grafana 13 ran out of memory at a 256Mi limit and was killed (OOMKilled) while starting: it embeds an API server
  and a search index. It used 270 to 410 MiB in the measured runs, and its limit is now 640Mi.
- The Grafana chart's generated admin password restarted Grafana on the first `make up` after an install. The chart
  renders the password twice, once for the Secret and once for the checksum annotation on the pod; on install both
  calls make a new random value, and on upgrade both read the stored one, so the checksum changes once and the pod
  rolls. `make up` now creates the admin Secret itself, and a repeated `make up` takes 14 s instead of 86 s.
- The service's pods rolled twice on a first install: the manifests were applied, then patched with the new image ID.
  The image ID now goes into the manifests before they are applied.
- `kind load docker-image` loaded the service image again on every run, about 10 s each time, although the node had
  it: with Docker's containerd image store, the ID Docker reports is not the one the node sees. The node now records
  the build it was given, and `make up` skips the load when it matches.
- Grafana's query API refuses a request without a JSON Content-Type ("bad request data"), and `kubectl create --raw`
  sends none, so the panel check in `make status` cannot go through the API server's service proxy as the Prometheus
  queries do. It opens a short port-forward instead.
- The selftest found a gap in the dashboard check: a panel pointing at a data source that does not exist passed,
  because the check read only each query's own data source, and the queries still named the right one. Grafana would
  show the panel as broken. The check now reads both.
- Planting `scrape_interval: 15` (no unit) to prove the promtool check never reached promtool: the Prometheus chart's
  values schema refused the number first. The planted error is now one only promtool catches, a scrape timeout longer
  than the scrape interval.
- `promtool test rules` compares values exactly, and `rate()` extrapolates in floating point: an expected 19 came
  back as 18.999999999999996. The test sets `fuzzy_compare`.
- The Grafana chart moved from grafana/helm-charts to grafana-community/helm-charts, and Pyrra moved to
  prometheus-community. The collector's Kubernetes distribution (otelcol-k8s) has no Prometheus exporter, so the core
  image is used.
- A ConfigMap mounted with subPath never updates in a running pod. Both settings ConfigMaps are mounted as folders,
  and the kind node's kubelet syncs them every 10 seconds instead of every minute.
- The first baseline report overstated the stack's memory by 412 MiB: a Grafana pod deleted three minutes before the
  window still counted. cAdvisor's samples carry their own timestamps, so Prometheus writes no staleness marker when
  a container goes away, and an instant selector (here inside a subquery) keeps seeing its last value for five
  minutes. The averages now use range selectors, which see only the samples inside the window.
- The collector's Prometheus exporter keeps a series five minutes after its last update, so a pod that was replaced
  stays in the per-pod panels for five minutes. The setting (`metric_expiration`) is explicit, and the status queries
  aggregate across pods.

## Limits

- One node: nothing here tests node failure or scheduling; both service replicas share it with the control plane
  and the whole monitoring stack, so the latencies include that contention.
- Percentiles are estimated from the histogram's buckets (5, 10, 25, 50 ms and up): the p50 and p99 above are
  interpolated within their bucket, not exact. The load generator's own percentiles are exact per ten-second report,
  but cannot be added up across reports.
- The baseline measures this laptop, not a production service, and one run of ten minutes.
- Nothing persists: Grafana is provisioned on every start, and Prometheus's data goes with the cluster.
- Every new cluster pulls about 720 MB of images, two thirds of it Grafana.
- Metrics only; the service exports no traces.
- Alertmanager routes to a receiver with no integrations: nothing pages yet.
