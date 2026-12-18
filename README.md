# slo-as-code

SLOs as code on a laptop, paging on error-budget burn instead of raw thresholds. A small Python service, instrumented
with OpenTelemetry, runs on a local kind cluster with the OpenTelemetry Collector, Prometheus, Alertmanager and
Grafana, under steady load from a load generator. Its error rate and latency can be changed while it runs, so every
failure can be induced, measured and repeated.

Step 1 built the platform and the measurable service: the stack, the dashboards, the load, a measured baseline and
the checks that guard all of it. Step 2 defines two SLOs as code with Sloth (availability 99.5 % and latency 99 %
within 100 ms, over 30 days), which generates the recording rules and multi-window burn-rate alerts; Alertmanager
routes pages and tickets to a local alert log. promtool unit tests replay days of synthetic traffic to show when
each alert fires, and induced failures on the live stack show which alerts page, which only open a ticket, which
stay quiet, and where a plain threshold alert gets it wrong ([docs/scenarios.md](docs/scenarios.md)).

In the live run, a threshold alert on a 5 % error rate paged on a 10-minute burst that spent 0.47 % of the month's
error budget, never fired on a slow 2 % burn that would spend the whole budget four times over in a month, and its p99
sibling missed a slowdown in which every request missed the latency objective. The burn-rate alerts opened a ticket
for the slow burn and paged on the slowdown; over full windows they stay quiet through the burst unless it lasts 44
minutes. The SLO alerts' live timings come from a copy of the SLOs on a clock 60 times faster, and the production
timings from promtool: [docs/scenarios.md](docs/scenarios.md) says which is which.

| Part | What it does | Version | Installed by |
|---|---|---|---|
| slo-demo | FastAPI service with one endpoint, `/work`: some CPU work, then the injected latency, then the injected error rate. 2 replicas, non-root, read-only root filesystem | Python 3.14.10, FastAPI 0.165.2, OpenTelemetry SDK 1.46.1 | `deploy/app/` (Kustomize) |
| loadgen | The same image: steady requests per second to `/work`, open loop, one connection per request | | `deploy/app/` |
| OpenTelemetry Collector | Receives the service's metrics over OTLP/HTTP and serves them to Prometheus | 0.166.0, chart 0.184.3 | Helm |
| Prometheus | Scrapes the collector, itself, Alertmanager and the kubelet's cAdvisor; keeps 7 days; recording rules from `rules/` | v3.16.0, chart `prometheus` 31.0.2 | Helm |
| Alertmanager | Routes alerts by severity: page and ticket to the alert log | v0.35.1 (a subchart) | Helm |
| alert log | The service's image again: Alertmanager's webhook receiver, one JSON log line per alert (a stand-in for a pager) | | `deploy/alert-log/` |
| Sloth | Generates the SLO recording rules and burn-rate alerts from `slo/` (`make slo-generate`) | v0.16.0 | `make tools` |
| Grafana | Data source and dashboards provisioned from Git; viewers need no login | 13.3.2, chart 14.7.1 | Helm |
| kind | One node | v0.33.0, Kubernetes v1.37.0 | `make up` |

Prometheus comes from the prometheus-community `prometheus` chart, the lightest supported install: the server alone
with its configuration and rules as plain files, Alertmanager as a subchart, and no operator, no CRDs and none of the
chart's exporters. Those plain files are exactly what promtool checks in CI, and what Sloth generates. The
kube-prometheus-stack chart would add the operator and its CRDs, kube-state-metrics, node-exporter and a second
Grafana: more to run on one laptop node, and rules held in custom resources rather than files.

[docs/architecture.md](docs/architecture.md) has the diagrams, [docs/runbook.md](docs/runbook.md) the day-to-day
operations, [docs/baseline.md](docs/baseline.md) the measured baseline, [docs/scenarios.md](docs/scenarios.md) the
induced failures, [docs/error-budget-policy.md](docs/error-budget-policy.md) what the team does as the budget runs
down, [docs/case-study-notes.md](docs/case-study-notes.md) the case study, from the measured numbers, and
[docs/publish-checklist.md](docs/publish-checklist.md) what was checked before the repository was made public.

## Quick start

Linux on x86_64 (WSL2 works) with Docker, bash, make, curl and Python 3.12 or later. Nothing needs sudo: the tools
go into `bin/`, and every download is checked against its sha256 in `versions.env`.

```bash
make tools                                  # the pinned CLIs, about 1 minute
make up                                     # the cluster and the stack, 6 to 9 minutes the first time
make status                                 # pods, targets, the service's numbers, which panels have data
make grafana                                # http://localhost:3000, the dashboard "SLO demo: the service"
make faults ERROR_RATE=0.2 LATENCY_MS=150   # 20 percent errors and 150 ms more per request, while it runs
make alerts                                 # what fires, and what the alert log received
make faults                                 # clear them
make down                                   # delete the cluster
```

## Make targets

| Target | What it does |
|---|---|
| `make tools` | Download every pinned tool into `./bin` (yamllint into `./.venv`) |
| `make up` | Create the cluster; install Prometheus, Alertmanager, the collector, Grafana, the service and the load generator. Converges: run it again after any change |
| `make down` | Delete the cluster |
| `make status` | Pods, releases, settings, scrape targets, the service's numbers, the dashboard's panels (queried through Grafana), memory by pod |
| `make load RATE=<n>` | Set the load in requests per second (0 pauses; default 20) |
| `make faults ERROR_RATE=<0 to 1> LATENCY_MS=<ms>` | Inject faults; with no values, clear them |
| `make baseline` | Steady load, no faults, for `MINUTES` (10) at `RATE` (20); writes `docs/baseline.md` |
| `make slo-generate` | Generate the SLO rules (`rules/*-slos*.rules.yml`) from the Sloth specs in `slo/`; commit the result |
| `make alerts` | Alerts firing or pending in Prometheus, and the last notifications the alert log received |
| `make scenarios` | The live failure scenarios, about 2 h 20 min on a fresh cluster; writes `docs/scenarios.md`. `DATA=<file>` also saves what the run read, and `scripts/scenarios.py --render <file>` writes the report again from it |
| `make grafana`, `make prometheus`, `make alertmanager` | Port-forward to http://localhost:3000, :9090 and :9093 |
| `make grafana-password` | Print Grafana's admin password (generated by `make up`, never stored in Git) |
| `make lint` | The CI checks (below) |
| `make selftest` | Plant one error per check in a copy of the repo; fails unless every check catches its error |
| `make secret-scan` | Scan every commit on every branch, and the working tree, for keys and tokens (gitleaks) |
| `make smoke` | Build the service image, run it read-only in Docker and change its faults at runtime (no cluster) |
| `make test` | The service's unit tests (Python standard library only) |
| `make clean` | Delete the cluster, the downloaded tools and the caches |

## Layout

```text
app/             the service and the load generator (one image), unit tests, hash-pinned requirements
cluster/         the kind cluster's config
dashboards/      Grafana dashboards as JSON, provisioned from a ConfigMap that make up builds
deploy/alert-log/  Kustomize: the alert log in namespace monitoring
deploy/app/      Kustomize: namespace demo, the service, the load generator and their two settings ConfigMaps
deploy/helm/     values for the prometheus, opentelemetry-collector and grafana charts
docs/            architecture, runbook, baseline, scenarios, error budget policy, case study notes
rules/           Prometheus rules (*.rules.yml): Sloth's output (*-slos*), threshold alerts, dashboard recordings;
                 their promtool unit tests in tests/
slo/             the SLO specs (Sloth); live-x60/ holds the same SLOs on a clock 60 times faster, for live demos
scripts/         everything make runs
versions.env     every version, sha256 and image digest
```

## CI

Every pull request runs four jobs with a read-only token and actions pinned by commit. Each job installs its tools
with `scripts/tools.sh` and runs the same script as the make target, so a green `make lint`, `make selftest`,
`make secret-scan` and `make smoke` means a green CI.

`make lint` renders the three charts with the values in Git (as `make up` installs them), builds the dashboards
ConfigMap and the Kustomize manifests, and checks:

| Check | What it evaluates | Planted error it catches (`make selftest`) |
|---|---|---|
| yamllint | every YAML file, strict | a key given twice in a manifest |
| pins | every container image pinned by digest (the service's own image is built locally and never pulled), every action pinned by commit, the base and node images pinned by digest | an image by tag; an action by tag |
| kubeconform | the rendered manifests against the Kubernetes 1.37 schemas, strict | a misspelled field in a Deployment |
| prometheus | `promtool check config` on the server's rendered `prometheus.yml`, with the rule files it loads | a scrape timeout longer than the scrape interval |
| slo | Sloth regenerates every rule file into a scratch folder and each must equal the committed one; specs and rule files match one to one; the live spec keeps the production SLOs (names, objectives, queries, alert labels) | a hand edit in a generated rule file; a spec changed without regenerating; the live spec's objective drifting |
| rules | `promtool check rules`, the rule unit tests (every alert firing and staying quiet, over windows up to 3 days), and each test's rule groups evaluated in dependency order | broken PromQL; a wrong expected value; a page expected 10 minutes early; a rule group left out of a test's order |
| alertmanager | `amtool check-config` on the rendered `alertmanager.yml`; every alert rule routed to the receiver its severity names (`amtool config routes test`); every webhook wired to the alert log's Service, port and pods | a route to a receiver that does not exist; page alerts falling through to the null receiver; the page receiver on the wrong port |
| collector | `otelcol validate` on the rendered collector config, and the metrics path: the service's OTLP endpoint matches the collector's receiver, the pipeline ends in the Prometheus exporter, and Prometheus scrapes that port | a pipeline exporter that is not configured; the service sending to the wrong port |
| dashboards | valid JSON without duplicate keys, unique uids and panel ids, panels inside the grid and not overlapping, known panel types and data sources, every query parsed by promtool | a missing comma; broken PromQL in a panel; an unknown data source; two panels on top of each other |
| unit | the service's and the alert log's unit tests | the service accepting an error rate above 1; the alert log giving every alert the notification's status |

Each check says what it evaluated (files, resources, rules, queries, tests) and fails when that count is zero, so a
pass cannot mean that nothing was checked.

`make secret-scan` runs the pinned gitleaks over every commit on every branch (CI fetches the whole history for it)
and over the working tree, including new files Git does not ignore. It fails on any finding, printed redacted, on a
shallow clone and on a scan that read nothing. `make selftest` plants a key in a new file and another in a commit on
a second branch, and the scan must report each one in its place.

## Limits

- One node: nothing here tests node failure or scheduling. The service runs two replicas on it.
- The numbers are a laptop's: the service shares one node with the control plane and the whole monitoring stack.
- Percentiles come from histogram buckets, so they are estimates within a bucket, not exact values.
- The collector keeps a series for five minutes after its last update, so a deleted pod lingers in per-pod panels.
- Nothing persists: Grafana is provisioned on every start, and Prometheus's data goes with the cluster.
- Every new cluster pulls the stack's images again, about 720 MB (Grafana alone is 490 MB); the first `make up`
  spends most of its time there.
- Metrics only: the service does not export traces.
- The pinned checksums are for Linux on x86_64.
- The alert log stands in for a pager and a ticket queue: it logs what Alertmanager sends and nothing more.
- The live scenarios run the SLO alerts on a clock 60 times faster (`slo/live-x60/`); their timings are not
  production timings. The production alerts over their real windows (up to 3 days) are checked by promtool with
  synthetic series, not live.
- Prometheus keeps the history of one cluster's life: windows longer than that read over the history there is, so
  on a new cluster the 6-hour, 1-day and 3-day windows read high and tickets fire early.

## License

[MIT](LICENSE).
