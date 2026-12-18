# Case study notes

What this project set out to show, how it was built, what was measured and where it stops. Every number comes from a
command's own output on one laptop (WSL2, 8 CPUs, 3.8 GiB of memory) between 7 and 18 Dec 2026;
[baseline.md](baseline.md) and [scenarios.md](scenarios.md) hold the raw output of the two longest runs.

Two clocks appear below. Timings marked **x60** come from a live copy of the SLOs on a clock 60 times faster: they are
real seconds on that faster clock, not production timings, and multiplying them by 60 does not give production
timings. Production timings come from promtool unit tests over the real windows, with synthetic series.

## The problem

A threshold alert such as "more than 5 % of requests failing for 5 minutes" or "p99 above 500 ms" answers the wrong
question. It pages for a short blip that costs users almost nothing, and stays quiet through a slow leak that spends
a month's error budget in days. Whether to wake someone should depend on how fast the error budget is being spent.

That only works if the SLO means the same thing on the dashboard, in the alerts and in the review. Written once as
code and turned into rules by a tool, it stays in step; rules written by hand in three places drift.

An alert is only trusted once it has been seen to fire for the failure it is meant to catch, and to stay quiet for
the ones it is not. That takes a service whose failures can be induced on demand and repeated, a baseline to compare
them with, and checks that catch broken monitoring configuration (a typo in a rule, a dashboard query that matches
nothing, a scrape port that moved) before review rather than during an incident.

## What was built

### A service that can be broken on demand (step 1)

Everything runs on a one-node kind cluster, its node image pinned by digest, created and deleted by `make up` and
`make down`. The service is a small FastAPI app with one endpoint, `/work`, that does some CPU work. The
OpenTelemetry SDK counts its requests by status class and records their latency in a histogram. Its error rate and
added latency come from a ConfigMap mounted as files that it re-reads every second, so `make faults` changes them
while it runs, with no restart or redeploy. Two replicas, with probes, requests and limits, a non-root user, a
read-only root filesystem and dependencies pinned by hash. A load generator from the same image sends a steady,
open-loop request rate, one connection per request, also set at runtime.

The service pushes its metrics to the OpenTelemetry Collector over OTLP/HTTP, and Prometheus scrapes the collector's
Prometheus exporter. Prometheus (the community chart, server only, with Alertmanager as a subchart), the collector
and Grafana are installed by Helm from pinned chart archives, run by make; Grafana's data source and dashboards are
provisioned from Git. Every tool is downloaded into the repository folder and checked against its sha256, and every
version, checksum and image digest lives in `versions.env`. Nothing needs sudo, and nothing leaves the laptop.

`make baseline` measures steady load with no faults from three sides (Prometheus, the load generator and cAdvisor) and
writes [baseline.md](baseline.md). The SLOs were set against that baseline.

### SLOs written once, as code (step 2)

Two SLOs in `slo/slo-demo.yml`, in Sloth's format, over 30 days: availability 99.5 % (requests to `/work` answered
without a 5xx) and latency 99 % within 100 ms. The spec's header gives the reasons from the baseline: 0 errors in
12,014 healthy requests, and a healthy p99 of 24.3 ms. The 100 ms threshold is the histogram's 0.1 s bucket bound, so
slow requests are counted, not interpolated.

`make slo-generate` runs Sloth v0.16.0, which writes each SLI over eight windows, the burn-rate alerts and the budget
metadata as Prometheus rules. The generated files are committed, so a review shows the PromQL that will run, and they
are loaded by the same Helm install as step 1. The alerts are Sloth's multi-window, multi-burn-rate pairs: a page at
a burn rate of 14.4 over 1 hour and 5 minutes, or 6 over 6 hours and 30 minutes; a ticket at 3 over 1 day and 2
hours, or 1 over 3 days and 6 hours. In budget terms, a page means 2 % of the 30-day budget gone in an hour or 5 % in
six hours, and a ticket 10 % in a day or in three days.

Alertmanager routes the alerts by their `severity` label (page or ticket) to two receivers that post to the alert
log: a small web server from the standard library, in the service's image, that writes one JSON line for every alert
it is sent, firing or resolved. It stands in for a pager and a ticket queue, and `make alerts` reads it.

Beside them, two threshold alerts written by hand (`rules/naive.rules.yml`): more than 5 % of requests failing, or a
p99 above 500 ms, over 5 minutes for 5 minutes. They are loaded and routed like any page, only to be compared with
the SLO alerts on the same failures. The dashboard's error budget row shows the budget left for each SLO and the burn
rate by window against the four alert thresholds, and [error-budget-policy.md](error-budget-policy.md) says what the
team does at 50, 25 and 0 % of the budget left.

### Proving the alerts, over real windows and live

The production windows run to three days, longer than any live run can wait, so the proof comes in two halves.

- `promtool test rules` replays synthetic series through the generated rules at their production windows: when each
  alert fires, when it resolves, and the failures it must sit through. Four test files: the production pages, the
  production tickets, the x60 copy and the thresholds.
- A live copy of the SLOs (`slo/live-x60/`) keeps the same SLIs and objectives over a 12-hour period, with every alert
  window divided by 60: 1 hour becomes 1 minute, 3 days 72 minutes. It has its own service name, and a lint check
  keeps it in step with the production spec (same objectives, queries, labels and alert names). `make scenarios`
  induces four failures through the runtime fault setting on one cluster, one after another: (a) a 60-second total
  outage, (b) 10 % of requests failing for 10 minutes, (c) a slow 2 % burn for 24 minutes, and (d) every request
  150 ms slower for 12 minutes. It records what fired, when the alert log was notified, when each alert resolved and
  how much budget each failure spent, and writes [scenarios.md](scenarios.md).

### Checks that guard the configuration

`make lint` runs the same script as CI. It renders the three charts with the values in Git, as `make up` installs
them, and checks: yamllint; image and action pins; kubeconform on the rendered manifests; promtool on the rendered
Prometheus configuration and its rule files; the Sloth drift check (every spec regenerated and compared with the
committed rules); the rule unit tests, with each test's rule groups in dependency order; amtool on every alert's
route and the webhooks' wiring to the alert log; `otelcol validate` and the metrics path from the service to
Prometheus; the dashboards (JSON, layout, data sources, every query parsed by promtool); and the unit tests. Each
check says what it evaluated and fails when that count is zero, so a pass cannot mean that nothing was checked.

`make selftest` plants one error per check in a copy of the repository and fails unless each check catches its own:
15 planted errors in step 1, 23 in step 2, and 25 once the secret scan joined in step 3. `make smoke` runs the
service's image read-only in Docker, changes its faults at runtime and posts to the alert log. CI runs all of it on
every pull request, with a read-only token and actions pinned by commit.

### Ready to publish (step 3)

`make secret-scan` runs a pinned gitleaks over every commit on every branch and over the working tree, and fails on
a finding, on a shallow clone (CI fetches the whole history for it) and on a scan that read nothing. The repository
has an MIT licence, and [publish-checklist.md](publish-checklist.md) records what was checked before it was made
public and what is done right after.

## What was measured

### The platform and the baseline (step 1, 7 Dec 2026)

| Step | Measured |
|---|---|
| `make tools`, nothing downloaded | 64 s for the eight tools of step 1 |
| `make up`, no cluster (final pass) | 384 s: cluster 83 s, service image 21 s, Prometheus and Alertmanager 78 s, collector 19 s, Grafana 148 s, the service and the load generator 16 s, first metrics in Prometheus 17 s. An earlier pass took 385 s. Most of it is pulling images into the new node. |
| `make up` again, nothing changed | 14 s, nothing restarted; 86 s before two fixes (Grafana restarted, the image loaded again; see below) |
| Idle node, 15 s after the control plane was ready | 620 to 750 MiB over three cluster creations (`docker stats`) |
| The node 2 minutes after `make up` | 1.59 GiB of 3.78 GiB (`docker stats`); the stack's pods 693 MiB, 411 MiB of it Grafana while it settles |
| `make status` | all 5 scrape targets up; all 10 dashboard panels return data through Grafana |
| `make faults ERROR_RATE=0.2 LATENCY_MS=150` | applied by the two pods after 13 and 14 s; the next minute: 19.1 % of requests 5xx, p50 175 ms and p99 248 ms (estimates from the 100 to 250 ms bucket) |
| `make faults` to clear them | applied after 11 s |
| `make load RATE=40`, then back to 20 | applied after 7 s and 3 s; at 40 req/s: p50 7.8 ms, p99 23.6 ms, no errors |
| Baseline: 20 req/s for 10 minutes, no faults, on the fresh stack | 12,014 requests (20.02 per second), 0 errors; p50 7.1 ms, p95 21.2 ms, p99 24.3 ms (histogram); the load generator's own view: 11,800 sent, all 200, median p99 22.9 ms, slowest request 39.5 ms. The stack's pods 0.32 cores and 673 MiB; the whole node 0.80 cores and 1,586 MiB; no restarts |
| Baseline, an earlier run on an older stack (Grafana restarted 3 minutes before) | 12,011 requests, 0 errors; p50 7.7 ms, p95 20.5 ms, p99 24.2 ms; the stack's pods 546 MiB, the difference almost all Grafana (274 MiB against 386 MiB) |
| `make smoke` | the image (56 MB) runs read-only as uid 10001; a fault change applied 0.5 to 0.6 s after the file changed, with no restart |
| `make lint` | 9 checks in 8.7 s locally |
| `make selftest` | 15 of 15 planted errors caught, 28 s locally |
| CI, first run on the pull request | green: lint 20 s, selftest 26 s, smoke 25 s |
| `make down` | 12 to 14 s |

### The SLOs, the alerts and their checks (step 2, 14 to 17 Dec 2026)

| Step | Measured |
|---|---|
| `make up`, no cluster | 342 s on 16 Dec: cluster 97 s, service image 19 s, Prometheus and Alertmanager 72 s, collector 15 s, Grafana 117 s, the service, the load generator and the alert log 14 s, first metrics in Prometheus 6 s. 428 s on 17 Dec for the final run (Grafana 185 s of it), 399 s on 14 Dec. |
| `make slo-generate` on each new cluster | both rule files regenerated byte for byte, twice (`git diff --exit-code rules/` clean) |
| `make lint` | 10 checks in 36 to 42 s locally (9 checks in 8.7 s in step 1); the rule unit tests take about 28 s of it: pages 8.7 s, tickets 8.9 s, x60 9.6 s, naive 0.5 s |
| `make selftest` | 23 of 23 planted errors caught, in 95 s locally (28 s in step 1, 15 errors) |
| `make smoke` | passed in 20 s: the alert log, run read-only like the service, logged a notification of 2 alerts and refused a body that is not one (400) |
| `make status` | on the new stack: all 17 dashboard panels with data once an alert had fired, the stack's pods 683 MiB (the alert log 17 MiB). After the live run: 17 of 17, 694 MiB, no restarts; the budget-left panels read -712 % (latency) and -214 % (availability), since their 30-day window, like the others, reads the 2.5 hours Prometheus held |
| `make down` | 11 to 24 s |

### The alerts over their real windows (promtool, simulated)

Synthetic series at 20 requests/s; times from the start of the failure.

| Alerts | Measured |
|---|---|
| Production SLO alerts | availability page 44 min into 10 % errors (43.2 expected), resolved 2 min after they stop; latency page 9 min into every request being slow (8.6 expected), resolved 4 min after; latency ticket 50 min (43.2 expected, on a 10-minute grid); 2 % errors: a ticket at 18 h, resolved 4.5 h after, never a page; a 60 s outage and 3 minutes of slow requests: nothing |
| x60 SLO alerts (scaled clock) | 60 s outage: page 15 s, ticket 30 s; every request slow: page 15 s, ticket 45 s; 10 % errors: page 45 s, ticket 3 min 45 s; 2 % errors: ticket 18 min, no page |
| Threshold alerts | 60 s outage: fires 5 min 15 s after it began, for 15 to 30 s; 10 % errors: 7 min 30 s; 2 % errors and +150 ms: never; +600 ms: 5 min 15 s |

### The live run (17 Dec 2026)

From 08:25 to 10:42 UTC at 20.0 requests/s, on a new cluster, after 55 quiet minutes in which no alert fired. Times
are from the first pod applying the fault; *after* means after the last pod applied the recovery. The x60 column is
the scaled clock: real seconds, not production timings. The threshold alerts run on their real 5-minute windows.

| Failure (measured while it was on) | Budget spent: 30 days, x60 12 hours | x60 SLO alerts (live, scaled clock) | Threshold alert (live) | Production SLO alerts |
|---|---|---|---|---|
| (c) 2 % errors for 24 min (2.26 % measured) | 0.25 %, 15.2 % | ticket at 16:25, notified 17:22, resolved 5:03 after; no page | never fired | promtool: a ticket at 18 h if it goes on, never a page. Live: ticket at 18:50 (history-limited) |
| (d) every request 150 ms slower for 12 min (99.99 % over 100 ms, p99 248 ms) | 2.82 %, 169 % | page at 0:46, notified 0:54, resolved 1:10 after; ticket at 1:16 | the p99 threshold never fired | promtool: page at 9 min. Live: page at 6:21 (history-limited) |
| (b) 10 % errors for 10 min (9.94 %) | 0.47 %, 28.1 % | page at 1:08, notified 1:14, resolved 1:00 after; ticket at 0:53 | paged at 7:53, notified 8:00, resolved 2:45 after | promtool: quiet unless it lasts 44 min. Live: page quiet |
| (a) 60 s total outage (52 s of failed requests) | 0.40 %, 24.2 % | page at 0:33, notified 0:39, resolved 1:12 after; ticket at 0:33 | pending from 0:33 to 5:33, never fired | promtool: quiet. Live: page quiet |

### What the comparison showed

The 5 % threshold paged on the 10-minute burst, which spent 0.47 % of the month's budget, and stayed quiet through
the slow burn, which kept up would spend the month's budget four times over. Its p99 twin missed a slowdown in which
every request missed the latency objective. The burn-rate alerts did the opposite: over their production windows
(promtool) they sit through the burst unless it lasts 44 minutes, open a ticket for the slow burn at 18 hours and
page on the slowdown at 9 minutes; live, the x60 copy (scaled clock) ticketed the slow burn and paged on the slowdown.

The 60-second outage sat on the threshold's edge, as expected: live, it went pending for five minutes and resolved
on its own; in promtool, an outage of exactly 60 s fires it four minutes after the outage ended. A few seconds decide
whether a one-minute blip pages.

On the x60 alerts, the live pipeline added 18 to 31 s to promtool's ideal timings (5 s export, 15 s scrape, 15 s
evaluation), and Alertmanager 6 to 8 s more before a page (10 s grouping) and about a minute before a ticket. The x60
pages resolved 1:00 to 1:12 after recovery and were notified resolved 7 to 38 s later. Beyond that delay, one x60
timing differed from promtool's: the ticket on the slow burn came at 16:25, not 18:00, since the measured error rate
was 2.26 %, which brings the 24-minute window to 1.5 % in 16 minutes. Run alone (not after (c)), the x60 ticket on
the 10 % burst would come at 3:45, not 0:53: its 72-minute window still held the slow burn's errors.

### From a fresh clone (step 3, 18 Dec 2026)

The README's quick start and every check, in a new clone with no tools, caches or cluster. Docker's own image cache
was not emptied, so the kind node image and the service's base image were local; the new node pulled the stack's
images.

| Step | Measured |
|---|---|
| `make tools` | 55 s for the ten tools (eight in step 1, nine in step 2) |
| `make up`, no cluster | 522 s: cluster 129 s, service image 26 s, Prometheus and Alertmanager 89 s, collector 28 s, Grafana 211 s, the service, the load generator and the alert log 19 s, first metrics in Prometheus 18 s. The idle node 865 MiB |
| `make status`, 14 s after | all 5 scrape targets up; 4 of 17 panels with data (all 17 once an alert had fired, in step 2) |
| `make faults ERROR_RATE=0.2 LATENCY_MS=150` | applied by the two pods after 17 and 18 s; `make alerts` 2 min 48 s later: all eight SLO alerts firing (the production ones early: the new cluster's long windows held only minutes) and the 5 % threshold pending; the alert log had the four pages 46 to 55 s after the faults were set, and the four tickets 96 to 105 s after |
| `make faults` to clear them | applied after 3 and 10 s |
| `make down` | 12 s |
| `make test`, `make lint`, `make selftest`, `make smoke` | 3 s; 10 checks in 55 s; 25 of 25 planted errors caught in 131 s (111 s in the working copy); 14 s |
| `make secret-scan` | 2 s: 33 commits (merges aside, about 874 KB) and the working tree (about 433 KB), no findings |

## What went wrong along the way

### Grafana and the cluster (step 1)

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
- A ConfigMap mounted with subPath never updates in a running pod. Both settings ConfigMaps are mounted as folders,
  and the kind node's kubelet syncs them every 10 seconds instead of every minute.
- Grafana's query API refuses a request without a JSON Content-Type ("bad request data"), and `kubectl create --raw`
  sends none, so the panel check in `make status` cannot go through the API server's service proxy as the Prometheus
  queries do. It opens a short port-forward instead.
- The Grafana chart moved from grafana/helm-charts to grafana-community/helm-charts, and Pyrra moved to
  prometheus-community. The collector's Kubernetes distribution (otelcol-k8s) has no Prometheus exporter, so the core
  image is used.

### Metrics that are missing, stale or late

- A counter series appears at its first increment. The service had never failed, so its 5xx series did not exist:
  the error ratio had no data instead of 0, the budget panels were empty, and `rate()` would have missed the first
  failures, since the first sample of a new series only sets its starting point. The service now creates both status
  series at 0 when it starts.
- The first baseline report overstated the stack's memory by 412 MiB: a Grafana pod deleted three minutes before the
  window still counted. cAdvisor's samples carry their own timestamps, so Prometheus writes no staleness marker when
  a container goes away, and an instant selector (here inside a subquery) keeps seeing its last value for five
  minutes. The averages now use range selectors, which see only the samples inside the window.
- The collector's Prometheus exporter keeps a series five minutes after its last update, so a pod that was replaced
  stays in the per-pod panels for five minutes. The setting (`metric_expiration`) is explicit, and the status queries
  aggregate across pods.

### Tests that passed for the wrong reason

- `promtool test rules` evaluates rule groups in a random order unless the test lists them. Sloth writes each SLO's
  recordings and its alerts in separate groups, so an alert could run before the recordings of the same moment: at a
  1-minute evaluation interval it read the previous minute's values, and at 10 minutes it read nothing (the last
  recording was older than the 5-minute lookback) and stayed quiet. The same test passed and failed from one run to
  the next. Every test now sets `group_eval_order`, and the lint check fails a test that leaves a group out.
- The selftest found a gap in the dashboard check: a panel pointing at a data source that does not exist passed,
  because the check read only each query's own data source, and the queries still named the right one. Grafana would
  show the panel as broken. The check now reads both.
- Planting `scrape_interval: 15` (no unit) to prove the promtool check never reached promtool: the Prometheus chart's
  values schema refused the number first. The planted error is now one only promtool catches, a scrape timeout longer
  than the scrape interval.
- `promtool test rules` compares values exactly, and `rate()` extrapolates in floating point: an expected 19 came
  back as 18.999999999999996. The test sets `fuzzy_compare`.
- A 3-day promtool test at a 1-minute interval took 54 seconds. The ticket test now writes a sample every 2 minutes
  and evaluates every 10, and takes 9 seconds; the four new test files add about 30 seconds to `make lint`.

### Live runs on a young cluster

- A window longer than the cluster's history reads over the history there is: on a cluster up for two hours, a rate
  over 3 days is a rate over those two hours. The production tickets, and the 6-hour window of the slower page,
  therefore fire within minutes of a failure on a new cluster instead of hours or days, and resolve late: in the live
  run the production latency page fired 6:21 into the slowdown (9 minutes in promtool) and stayed on 28 minutes after
  it ended (4 minutes in promtool). The scenario report marks the production tickets as history-limited and does not
  judge them; their real timings come from promtool.
- The same effect paged on both new clusters, minutes after `make up`, with no fault injected: 50 and 105 of the
  service's first requests took longer than 100 ms while it warmed up and the rest of the stack started (the first
  time, `make lint` also ran beside it), and every latency window, short of history, read those same minutes. The x60
  and production latency pages fired and resolved a minute or two later, the tickets after 3 to 8 minutes; the p99
  threshold went pending once and never fired. With a month of history, the same requests are noise. `make scenarios`
  starts once nothing fires, with 55 quiet minutes, and nothing heavy runs on the laptop meanwhile.
- The laptop went to sleep for 14 hours in the middle of the first full run, after scenario (c). The cluster stops
  with the machine, so Prometheus has a gap, and every window after it starts again from nothing: the rest of that run
  said nothing about the alerts. The runner now notices a wait that overran by more than 30 seconds, says at the top
  of the report that the run does not hold, and exits non-zero. The run was repeated on a new cluster.
- The threshold alert on the 60-second outage was expected to sit on its edge, and did: in promtool, an outage of
  exactly 60 s fires it at 5:15 for 15 to 30 s; live, the pods applied the fault 12 to 14 s after it was set and
  dropped it 3 s after it was cleared, the outage came to 52 s, and the alert stayed pending for exactly five minutes
  and resolved without firing. The report shows that alert in (a) as on the edge, with its pending time, instead of
  judging it.

### What does not scale by 60

- Scaling the windows by 60 does not scale the pipeline: the service's 5-second metric export, the 15-second scrape
  and evaluation interval, the 3 to 17 seconds the pods take to apply a fault, and Alertmanager's wait before it
  notifies (10 seconds for a page, a minute for a ticket) stay as they are. A window cannot shrink below about a
  minute either (5 minutes divided by 60 is 5 seconds, less than two scrapes), so the fastest x60 page uses 1-minute
  windows. The x60 timings are real seconds on a faster clock; multiplying them by 60 does not give production
  timings.
- Sloth computes the burn-rate factor of a custom window in floating point: the x60 rules compare against
  5.999999999999999 and 2.9999999999999996, not 6 and 3. Harmless, but visible in the generated rules.
- Sloth's output does not follow the repository's yamllint rules (long lines, its own indentation). The generated
  files are excluded from those three rules rather than edited, since any edit fails the drift check.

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
- Alerts go to the alert log, a stand-in for a pager: it shows that a notification was sent and when, not that
  anyone answered it. There is no deduplication across clusters, no on-call schedule and no escalation.
- The live SLO alerts run on the x60 clock: their timings show which alerts fire, in what order and for how long, in
  real seconds; they are not production timings. The production timings come from promtool, whose synthetic series
  have no scrape or notification delay, so a real page arrives up to about a minute later.
- On a new cluster, the production alerts' longer windows read over the hours the cluster has run (above), so their
  live results say little until the cluster has run for three days.
- Each scenario ran once, on one cluster, one after another; the windows of the longer x60 alerts reach back into the
  scenario before ([scenarios.md](scenarios.md) says where).
- The threshold alerts use two common thresholds; others would move the cases where they page on a blip or miss a
  slow burn, not remove them.
