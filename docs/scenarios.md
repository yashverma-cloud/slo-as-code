# Live failure scenarios

Measured by `make scenarios` (scripts/scenarios.py) from 2026-12-17T08:24:59Z to 2026-12-17T10:41:33Z, on a new stack whose Prometheus had run for 14 minutes, at 20.0 requests/s. Every number on this page comes from that run; the script writes the page.

## What is live, what is scaled, what is simulated

- **Live, real time:** the faults (`make faults`), the service and the whole path of an alert (OpenTelemetry, the collector, Prometheus scraping and evaluating rules every 15 s, Alertmanager, the alert log), and the threshold alerts of `rules/naive.rules.yml`, whose 5-minute windows run as they would in production.
- **Live, time x60:** the SLO alerts of `slo/live-x60/` (names ending in X60): the production SLOs, objectives and SLIs, on a clock 60 times faster: a 12-hour period, every alert window divided by 60, none shorter than a minute. A minute here stands for an hour of production. **Their timings are not production timings**, and the fixed delays (scrape, evaluation, Alertmanager's wait) do not scale.
- **Simulated:** the production SLO alerts over their real windows (5 minutes to 3 days), in promtool unit tests with synthetic series (`rules/tests/`). Their timings are in the last table.
- **Loaded, history-limited:** the production alerts also run here, but the cluster held about 69 minutes of history when the first fault began. A window longer than the history (6 h, 1 d, 3 d) reads over the history there is, so it reads high: it fires early and resolves late. Production tickets are reported and not judged; production pages are judged on whether they fire, since short history only makes them more eager.
- **One cluster, one scenario after another:** each gap lets the short windows clear, not the 24- and 72-minute windows of the x60 tickets, which still hold the errors of the scenario before. In (b) and (a) the x60 availability ticket can fire sooner than on a clean history; `rules/tests/slo-demo-slos-x60.test.yml` has the clean timings. *Still firing* means the alert was firing when the scenario began, from the one before; it does not count as firing for this scenario.

Times below are from the moment the first pod applied the fault (*fired*, *notified*) or the last pod applied the recovery (*resolved*), in minutes:seconds. *Fired* and *resolved*: the first rule evaluation with the alert firing, or no longer firing, in Prometheus (evaluated every 15 s, read back every 5 s). *Notified*: when the alert log received Alertmanager's notification (it waits 10 s before a page and 1 min before a ticket, to group alerts).

## Summary

| Alert | (a) 60 s outage | (b) 10 % errors, 10 min | (c) 2 % errors, 24 min | (d) +150 ms, 12 min |
|---|---|---|---|---|
| x60 availability page | fired +0:33 | fired +1:08 | quiet | quiet |
| x60 availability ticket | fired +0:33 | fired +0:53 | fired +16:25 | quiet |
| x60 latency page | quiet | quiet | quiet | fired +0:46 |
| x60 latency ticket | quiet | quiet | quiet | fired +1:16 |
| threshold: 5xx > 5 % for 5 min | pending +0:33 to +5:33, never fired (on the edge) | fired +7:53 | quiet | quiet |
| threshold: p99 > 500 ms for 5 min | quiet | quiet | quiet | quiet |
| production availability page | quiet | quiet | quiet | quiet |
| production availability ticket | still firing | fired +0:48 (history-limited) | fired +18:50 (history-limited) | still firing |
| production latency page | still firing | still firing | quiet | fired +6:21 (history-limited) |
| production latency ticket | still firing | still firing | quiet | fired +1:21 (history-limited) |

Quiet period (55 min, no faults, before the first scenario): no alert fired.

## (a) 60-second total outage, then recovery

Every request fails for a minute: 0.46 % of the 30-day budget. Expected: the production page stays quiet, and the x60 alerts fire, since a minute stands for an hour on their clock. The threshold is on its edge: a 60-second outage keeps the 5-minute error ratio above 5 % for about as long as the alert's 5-minute `for`, so it either pages about 5 minutes after the outage began, long after it ended, or goes pending and never fires, depending on a few seconds of outage and scrape timing (`rules/tests/naive.test.yml`, with exactly 60 s, has it firing at 5:15 for 15 to 30 s). It is reported, not judged.

Faults set at 10:30:28 and cleared at 10:31:29 UTC (60 s). The pods applied them after slo-demo-55b57cbcf-7xdwz: 12.1 s, slo-demo-55b57cbcf-zwt9n: 13.4 s, and the clearing after slo-demo-55b57cbcf-7xdwz: 3.0 s, slo-demo-55b57cbcf-zwt9n: 3.3 s: from 10:30:41 (first pod) to 10:31:32 (last pod).

In that time: 1,020 requests, 100.00 % of them failed and 0.00 % took longer than 100 ms; p99 19 ms (estimated from the histogram's buckets).

| Alert | Expected | What happened | Fired | Notified | Resolved | Resolved notice | Verdict |
|---|---|---|---|---|---|---|---|
| x60 availability page | fire | fired | +0:33 | +0:39 | +1:12 | +1:48 | as expected |
| x60 availability ticket | fire | fired | +0:33 | +1:29 | +6:12 | - | as expected |
| x60 latency page | quiet | quiet | - | - | - | - | as expected |
| x60 latency ticket | quiet | quiet | - | - | - | - | as expected |
| threshold: 5xx > 5 % for 5 min | either | quiet (pending from +0:33 to +5:33, never fired) | - | - | - | - | not judged (on the edge, see above) |
| threshold: p99 > 500 ms for 5 min | quiet | quiet | - | - | - | - | as expected |
| production availability page | quiet | quiet | - | - | - | - | as expected |
| production availability ticket | - | still firing | - | - | - | - | not judged (history-limited) |
| production latency page | quiet | still firing | - | - | - | - | not judged (still firing from the scenario before) |
| production latency ticket | - | still firing | - | - | - | - | not judged (history-limited) |

Budget consumed from 10:30:28 to 10:41:32 (13,290 requests): availability: 1,044 requests failed, 0.40 % of the 30-day budget (24.2 % of the x60 12-hour budget), the same as 52 s of total outage at 20.0 requests/s; latency: no requests slower than 100 ms.

## (b) sustained moderate error rate: 10 % of requests fail

Twenty times the allowed rate. Expected: the x60 page in about a minute (43 minutes in production) and the threshold after 7.5 minutes; the production page stays quiet, as 10 minutes of it spend 0.46 % of the 30-day budget.

Faults set at 10:12:19 and cleared at 10:22:19 UTC (600 s). The pods applied them after slo-demo-55b57cbcf-7xdwz: 6.2 s, slo-demo-55b57cbcf-zwt9n: 1.5 s, and the clearing after slo-demo-55b57cbcf-7xdwz: 4.8 s, slo-demo-55b57cbcf-zwt9n: 9.1 s: from 10:12:20 (first pod) to 10:22:28 (last pod).

In that time: 12,168 requests, 9.94 % of them failed and 0.00 % took longer than 100 ms; p99 10 ms (estimated from the histogram's buckets).

| Alert | Expected | What happened | Fired | Notified | Resolved | Resolved notice | Verdict |
|---|---|---|---|---|---|---|---|
| x60 availability page | fire | fired | +1:08 | +1:14 | +1:00 | +1:07 | as expected |
| x60 availability ticket | fire | fired | +0:53 | +1:49 | +6:00 | +6:42 | as expected |
| x60 latency page | quiet | quiet | - | - | - | - | as expected |
| x60 latency ticket | quiet | quiet | - | - | - | - | as expected |
| threshold: 5xx > 5 % for 5 min | fire | fired (pending from +2:53) | +7:53 | +8:00 | +2:45 | +2:52 | as expected |
| threshold: p99 > 500 ms for 5 min | quiet | quiet | - | - | - | - | as expected |
| production availability page | quiet | quiet | - | - | - | - | as expected |
| production availability ticket | - | fired | +0:48 | +1:46 | after the next phase began | - | not judged (history-limited) |
| production latency page | quiet | still firing | - | - | - | - | not judged (still firing from the scenario before) |
| production latency ticket | - | still firing | - | - | - | - | not judged (history-limited) |

Budget consumed from 10:12:19 to 10:30:28 (21,796 requests): availability: 1,214 requests failed, 0.47 % of the 30-day budget (28.1 % of the x60 12-hour budget); latency: no requests slower than 100 ms.

## (c) slow low-level burn: 2 % of requests fail

Four times the 0.5 % the availability SLO allows: kept up for 30 days it would spend the budget four times over, but it never comes near a 5 % threshold. Expected: a ticket, no page.

Faults set at 09:19:59 and cleared at 09:43:59 UTC (1440 s). The pods applied them after slo-demo-55b57cbcf-7xdwz: 13.0 s, slo-demo-55b57cbcf-zwt9n: 4.5 s, and the clearing after slo-demo-55b57cbcf-7xdwz: 11.3 s, slo-demo-55b57cbcf-zwt9n: 7.9 s: from 09:20:03 (first pod) to 09:44:10 (last pod).

In that time: 28,875 requests, 2.26 % of them failed and 0.00 % took longer than 100 ms; p99 24 ms (estimated from the histogram's buckets).

| Alert | Expected | What happened | Fired | Notified | Resolved | Resolved notice | Verdict |
|---|---|---|---|---|---|---|---|
| x60 availability page | quiet | quiet | - | - | - | - | as expected |
| x60 availability ticket | fire | fired | +16:25 | +17:22 | +5:03 | +8:15 | as expected |
| x60 latency page | quiet | quiet | - | - | - | - | as expected |
| x60 latency ticket | quiet | quiet | - | - | - | - | as expected |
| threshold: 5xx > 5 % for 5 min | quiet | quiet | - | - | - | - | as expected |
| threshold: p99 > 500 ms for 5 min | quiet | quiet | - | - | - | - | as expected |
| production availability page | quiet | quiet | - | - | - | - | as expected |
| production availability ticket | - | fired | +18:50 | +19:48 | after the next phase began | - | not judged (history-limited) |
| production latency page | quiet | quiet | - | - | - | - | as expected |
| production latency ticket | - | quiet | - | - | - | - | not judged (history-limited) |

Budget consumed from 09:19:59 to 09:52:11 (38,583 requests): availability: 657 requests failed, 0.25 % of the 30-day budget (15.2 % of the x60 12-hour budget); latency: 41 requests slower than 100 ms, 0.01 % of the 30-day budget (0.5 % of the x60 12-hour budget).

## (d) latency-only degradation: every request 150 ms slower

Every request now misses the SLO's 100 ms, but the p99 (about 250 ms) stays under a 500 ms threshold. Expected: the latency SLO pages; the threshold does not.

Faults set at 09:52:11 and cleared at 10:04:11 UTC (720 s). The pods applied them after slo-demo-55b57cbcf-7xdwz: 10.0 s, slo-demo-55b57cbcf-zwt9n: 2.3 s, and the clearing after slo-demo-55b57cbcf-7xdwz: 5.8 s, slo-demo-55b57cbcf-zwt9n: 8.1 s: from 09:52:13 (first pod) to 10:04:19 (last pod).

In that time: 14,528 requests, 0.00 % of them failed and 99.99 % took longer than 100 ms; p99 248 ms (estimated from the histogram's buckets).

| Alert | Expected | What happened | Fired | Notified | Resolved | Resolved notice | Verdict |
|---|---|---|---|---|---|---|---|
| x60 availability page | quiet | quiet | - | - | - | - | as expected |
| x60 availability ticket | quiet | quiet | - | - | - | - | as expected |
| x60 latency page | fire | fired | +0:46 | +0:54 | +1:10 | +1:48 | as expected |
| x60 latency ticket | fire | fired | +1:16 | +2:14 | +6:10 | +10:08 | as expected |
| threshold: 5xx > 5 % for 5 min | quiet | quiet | - | - | - | - | as expected |
| threshold: p99 > 500 ms for 5 min | quiet | quiet | - | - | - | - | as expected |
| production availability page | quiet | quiet | - | - | - | - | as expected |
| production availability ticket | - | still firing | - | - | - | - | not judged (history-limited) |
| production latency page | fire | fired | +6:21 | +6:30 | after the next phase began | - | as expected |
| production latency ticket | - | fired | +1:21 | +2:20 | after the next phase began | - | not judged (history-limited) |

Budget consumed from 09:52:11 to 10:12:19 (24,177 requests): availability: no requests failed; latency: 14,629 requests slower than 100 ms, 2.82 % of the 30-day budget (169.3 % of the x60 12-hour budget).

## Thresholds against burn rates

The same four failures, seen by the threshold alerts (live, real time), by the production SLO alerts over full windows (promtool) and by the x60 SLO alerts (live, a minute standing for an hour). Times from the first pod applying the fault.

| Failure | Budget spent (30 days) | Threshold alert | Production SLO alerts (promtool) | x60 SLO alerts (live) |
|---|---|---|---|---|
| (a) 60-second total outage, then recovery | 0.40 % | pending from 0:33 to 5:33, then quiet: never fired | quiet | page at 0:33, ticket at 0:33 |
| (b) sustained moderate error rate: 10 % of requests fail | 0.47 % | paged at 7:53 | quiet for 10 min; a page at 44 min if it goes on | page at 1:08, ticket at 0:53 |
| (c) slow low-level burn: 2 % of requests fail | 0.25 % | never fired | quiet for 24 min; a ticket at 18 h if it goes on, never a page | no page, ticket at 16:25 |
| (d) latency-only degradation: every request 150 ms slower | 2.82 % | never fired | a page at 9 min | page at 0:46, ticket at 1:16 |

## Production timings over full windows (promtool, simulated)

Asserted by `rules/tests/slo-demo-slos-pages.test.yml` (1-minute steps, 6 hours of history) and `rules/tests/slo-demo-slos-tickets.test.yml` (10-minute evaluation, 3 days of history), with synthetic series at 20 requests/s; times from the start of the failure.

| Failure | Availability page | Availability ticket | Latency page | Latency ticket |
|---|---|---|---|---|
| 60 s outage; 3 min of slow requests | quiet | quiet | quiet | quiet |
| 10 % errors for 1 h | 44 min (43.2 expected); resolved 2 min after | not asserted (6 h of history) | - | - |
| every request slow for 15 min | - | - | 9 min (8.6 expected); resolved 4 min after | not asserted |
| 2 % errors for 24 h | never | 18 h; resolved 4.5 h after | - | - |
| every request slow for 1 h | - | - | 10 min (10-minute grid) | 50 min (43.2 expected, 10-minute grid) |

## Timeline

Fault changes, and every alert's firing intervals and notifications, in UTC.

```text
08:23:59      firing SloDemoLatencyBudgetBurn ticket
08:24:34      ended SloDemoLatencyBudgetBurn ticket (firing)
08:27:03          alert log: ticket resolved SloDemoLatencyBudgetBurn ticket
09:20:03  (c) faults on: error_rate 0.02, added latency 0 ms
09:36:29      firing SloDemoAvailabilityBudgetBurnX60 ticket
09:37:25          alert log: ticket firing SloDemoAvailabilityBudgetBurnX60 ticket
09:38:54      firing SloDemoAvailabilityBudgetBurn ticket
09:39:52          alert log: ticket firing SloDemoAvailabilityBudgetBurn ticket
09:44:10  (c) faults cleared on every pod
09:49:14      ended SloDemoAvailabilityBudgetBurnX60 ticket (firing)
09:52:13  (d) faults on: error_rate 0, added latency 150 ms
09:52:25          alert log: ticket resolved SloDemoAvailabilityBudgetBurnX60 ticket
09:52:59      firing SloDemoLatencyBudgetBurnX60 page
09:53:07          alert log: page firing SloDemoLatencyBudgetBurnX60 page
09:53:29      firing SloDemoLatencyBudgetBurnX60 ticket
09:53:34      firing SloDemoLatencyBudgetBurn ticket
09:54:27          alert log: ticket firing SloDemoLatencyBudgetBurnX60 ticket
09:54:33          alert log: ticket firing SloDemoLatencyBudgetBurn ticket
09:58:34      firing SloDemoLatencyBudgetBurn page
09:58:43          alert log: page firing SloDemoLatencyBudgetBurn page
10:04:19  (d) faults cleared on every pod
10:05:24      ended SloDemoAvailabilityBudgetBurn ticket (firing)
10:05:29      ended SloDemoLatencyBudgetBurnX60 page (firing)
10:06:07          alert log: page resolved SloDemoLatencyBudgetBurnX60 page
10:09:52          alert log: ticket resolved SloDemoAvailabilityBudgetBurn ticket
10:10:29      ended SloDemoLatencyBudgetBurnX60 ticket (firing)
10:12:20  (b) faults on: error_rate 0.1, added latency 0 ms
10:13:09      firing SloDemoAvailabilityBudgetBurn ticket
10:13:14      firing SloDemoAvailabilityBudgetBurnX60 ticket
10:13:29      firing SloDemoAvailabilityBudgetBurnX60 page
10:13:35          alert log: page firing SloDemoAvailabilityBudgetBurnX60 page
10:14:07          alert log: ticket firing SloDemoAvailabilityBudgetBurn ticket
10:14:10          alert log: ticket firing SloDemoAvailabilityBudgetBurnX60 ticket
10:14:27          alert log: ticket resolved SloDemoLatencyBudgetBurnX60 ticket
10:15:14      pending NaiveErrorRateHigh page
10:20:14      ended NaiveErrorRateHigh page (pending)
10:20:14      firing NaiveErrorRateHigh page
10:20:21          alert log: page firing NaiveErrorRateHigh page
10:22:28  (b) faults cleared on every pod
10:23:29      ended SloDemoAvailabilityBudgetBurnX60 page (firing)
10:23:35          alert log: page resolved SloDemoAvailabilityBudgetBurnX60 page
10:25:14      ended NaiveErrorRateHigh page (firing)
10:25:21          alert log: page resolved NaiveErrorRateHigh page
10:28:29      ended SloDemoAvailabilityBudgetBurnX60 ticket (firing)
10:29:10          alert log: ticket resolved SloDemoAvailabilityBudgetBurnX60 ticket
10:30:41  (a) faults on: error_rate 1, added latency 0 ms
10:31:14      firing SloDemoAvailabilityBudgetBurnX60 page
10:31:14      firing SloDemoAvailabilityBudgetBurnX60 ticket
10:31:14      pending NaiveErrorRateHigh page
10:31:20          alert log: page firing SloDemoAvailabilityBudgetBurnX60 page
10:31:32  (a) faults cleared on every pod
10:32:10          alert log: ticket firing SloDemoAvailabilityBudgetBurnX60 ticket
10:32:34      ended SloDemoLatencyBudgetBurn page (firing)
10:32:43          alert log: page resolved SloDemoLatencyBudgetBurn page
10:32:44      ended SloDemoAvailabilityBudgetBurnX60 page (firing)
10:33:20          alert log: page resolved SloDemoAvailabilityBudgetBurnX60 page
10:36:14      ended NaiveErrorRateHigh page (pending)
10:37:44      ended SloDemoAvailabilityBudgetBurnX60 ticket (firing)
10:41:33      still firing at the end: SloDemoAvailabilityBudgetBurn ticket
10:41:33      still firing at the end: SloDemoLatencyBudgetBurn ticket
```

## Runner output

The runner's own lines, without its once-a-minute progress lines (the timeline above has what fired).

```text
2026-12-17T08:24:56Z scenarios: about 136 min; report in docs/scenarios.md
    rules loaded (14 groups), 20.0 requests/s, Prometheus up 14 min
    already set: {"added_latency_ms":"0","error_rate":"0"}
2026-12-17T09:19:59Z (c) slow low-level burn: 2 % of requests fail: error_rate 0.02, added latency 0 ms, for 24 min
    set slo-demo-faults: {"error_rate":"0.02","added_latency_ms":"0"} at 2026-12-17T09:19:59Z; waiting for every pod to apply it
    slo-demo-55b57cbcf-7xdwz                 applied after 13s
    slo-demo-55b57cbcf-zwt9n                 applied after 14s
2026-12-17T09:43:59Z (c) clearing the faults
    set slo-demo-faults: {"error_rate":"0","added_latency_ms":"0"} at 2026-12-17T09:43:59Z; waiting for every pod to apply it
    slo-demo-55b57cbcf-7xdwz                 applied after 12s
    slo-demo-55b57cbcf-zwt9n                 applied after 12s
2026-12-17T09:52:11Z (d) latency-only degradation: every request 150 ms slower: error_rate 0, added latency 150 ms, for 12 min
    set slo-demo-faults: {"error_rate":"0","added_latency_ms":"150"} at 2026-12-17T09:52:11Z; waiting for every pod to apply it
    slo-demo-55b57cbcf-7xdwz                 applied after 10s
    slo-demo-55b57cbcf-zwt9n                 applied after 11s
2026-12-17T10:04:11Z (d) clearing the faults
    set slo-demo-faults: {"error_rate":"0","added_latency_ms":"0"} at 2026-12-17T10:04:11Z; waiting for every pod to apply it
    slo-demo-55b57cbcf-7xdwz                 applied after 7s
    slo-demo-55b57cbcf-zwt9n                 applied after 8s
2026-12-17T10:12:19Z (b) sustained moderate error rate: 10 % of requests fail: error_rate 0.1, added latency 0 ms, for 10 min
    set slo-demo-faults: {"error_rate":"0.1","added_latency_ms":"0"} at 2026-12-17T10:12:19Z; waiting for every pod to apply it
    slo-demo-55b57cbcf-7xdwz                 applied after 7s
    slo-demo-55b57cbcf-zwt9n                 applied after 8s
2026-12-17T10:22:19Z (b) clearing the faults
    set slo-demo-faults: {"error_rate":"0","added_latency_ms":"0"} at 2026-12-17T10:22:19Z; waiting for every pod to apply it
    slo-demo-55b57cbcf-7xdwz                 applied after 6s
    slo-demo-55b57cbcf-zwt9n                 applied after 10s
2026-12-17T10:30:28Z (a) 60-second total outage, then recovery: error_rate 1, added latency 0 ms, for 1 min
    set slo-demo-faults: {"error_rate":"1","added_latency_ms":"0"} at 2026-12-17T10:30:29Z; waiting for every pod to apply it
    slo-demo-55b57cbcf-7xdwz                 applied after 12s
    slo-demo-55b57cbcf-zwt9n                 applied after 14s
2026-12-17T10:31:29Z (a) clearing the faults
    set slo-demo-faults: {"error_rate":"0","added_latency_ms":"0"} at 2026-12-17T10:31:29Z; waiting for every pod to apply it
    slo-demo-55b57cbcf-7xdwz                 applied after 3s
    slo-demo-55b57cbcf-zwt9n                 applied after 3s
2026-12-17T10:42:03Z reading Prometheus and the alert log
```
