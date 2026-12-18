#!/usr/bin/env python3
"""The live failure scenarios. Induces each failure with the service's runtime fault settings (as `make faults` does),
then reads from Prometheus which alerts fired and when, and from the alert log (deploy/alert-log/) when each
notification arrived, and writes docs/scenarios.md.

  scripts/scenarios.py [--quiet 55] [--gap 8] [--tail 10] [--minutes c=24,d=12,b=10,a=1] [--output docs/scenarios.md]
                       [--data run.json]
  scripts/scenarios.py --render run.json [--output docs/scenarios.md]

Needs the stack from `make up` at 20 requests/s and no faults. Runs a quiet period, then (c) a slow burn, (d) a
latency-only degradation, (b) a sustained moderate error rate and (a) a 60-second outage, each followed by a gap for
its alerts to resolve: about 2 h 20 min with the defaults. Prints a line a minute. Exits non-zero if an alert that is
judged did not do what it should; the report is written either way. --data also saves what the run read, so that
--render can write the report again from it without a new run.

The alerts it reads, and what their timings mean:
  x60         slo/live-x60/: the production SLOs on a clock 60 times faster (a 12-hour period, every alert window
              divided by 60, none shorter than a minute). A minute here stands for an hour: not production timings.
  threshold   rules/naive.rules.yml: real time, as they would run in production.
  production  slo/slo-demo.yml, loaded as in production. Windows longer than the cluster's history read over the
              history there is, so these read high: their tickets are reported as history-limited and not judged.
              Their timings over full windows come from the promtool tests in rules/tests/.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("KUBECONFIG", str(ROOT / ".kube" / "config"))
os.environ["PATH"] = f"{ROOT / 'bin'}{os.pathsep}{os.environ['PATH']}"

import prom  # noqa: E402  (scripts/prom.py, found through the path set above)

WORK = 'job="slo-demo", http_route="/work"'
STEP = 15  # seconds: the scrape and rule evaluation interval
SUSPENDS: list[tuple[float, float]] = []  # (from, to): times the machine was suspended or stalled during a wait
READ_STEP = 5  # seconds: how finely the alerts' history is read back, so a time is within 5 s of its evaluation
PERIOD_DAYS = {"x60": 0.5, "production": 30.0}
ALLOWED = {"availability": 0.005, "latency": 0.01}  # the share of requests each SLO allows to fail or be slow


@dataclass(frozen=True)
class Alert:
    name: str
    alertname: str
    severity: str
    family: str  # x60, threshold, production
    slo: str  # availability, latency


ALERTS = [
    Alert("x60 availability page", "SloDemoAvailabilityBudgetBurnX60", "page", "x60", "availability"),
    Alert("x60 availability ticket", "SloDemoAvailabilityBudgetBurnX60", "ticket", "x60", "availability"),
    Alert("x60 latency page", "SloDemoLatencyBudgetBurnX60", "page", "x60", "latency"),
    Alert("x60 latency ticket", "SloDemoLatencyBudgetBurnX60", "ticket", "x60", "latency"),
    Alert("threshold: 5xx > 5 % for 5 min", "NaiveErrorRateHigh", "page", "threshold", "availability"),
    Alert("threshold: p99 > 500 ms for 5 min", "NaiveLatencyP99High", "page", "threshold", "latency"),
    Alert("production availability page", "SloDemoAvailabilityBudgetBurn", "page", "production", "availability"),
    Alert("production availability ticket", "SloDemoAvailabilityBudgetBurn", "ticket", "production", "availability"),
    Alert("production latency page", "SloDemoLatencyBudgetBurn", "page", "production", "latency"),
    Alert("production latency ticket", "SloDemoLatencyBudgetBurn", "ticket", "production", "latency"),
]
HISTORY_LIMITED = {"production availability ticket", "production latency ticket"}


@dataclass
class Scenario:
    key: str
    title: str
    error_rate: float
    latency_ms: int
    minutes: float
    fires: set[str]  # alerts that must fire; every other judged alert must stay quiet
    why: str
    edge: set[str] = field(default_factory=set)  # alerts on the edge of firing: reported, not judged
    # Filled in by the run.
    changed: float = 0.0  # when the faults were set
    began: float = 0.0  # when the first pod applied them
    cleared: float = 0.0  # when the faults were cleared
    recovered: float = 0.0  # when the last pod applied the clearing
    window_end: float = 0.0  # when the next phase began (or the run ended)
    applied: list[str] = field(default_factory=list)  # how long each pod took to apply the faults
    cleared_on: list[str] = field(default_factory=list)  # and to apply the clearing


def scenarios(minutes: dict[str, float]) -> list[Scenario]:
    """In run order: the slow burn first, on a clean history; the outage last, since its errors stay in the x60
    72-minute window."""
    return [
        Scenario("c", "slow low-level burn: 2 % of requests fail", 0.02, 0, minutes["c"],
                 {"x60 availability ticket"},
                 "Four times the 0.5 % the availability SLO allows: kept up for 30 days it would spend the budget four "
                 "times over, but it never comes near a 5 % threshold. Expected: a ticket, no page."),
        Scenario("d", "latency-only degradation: every request 150 ms slower", 0, 150, minutes["d"],
                 {"x60 latency page", "x60 latency ticket", "production latency page"},
                 "Every request now misses the SLO's 100 ms, but the p99 (about 250 ms) stays under a 500 ms "
                 "threshold. Expected: the latency SLO pages; the threshold does not."),
        Scenario("b", "sustained moderate error rate: 10 % of requests fail", 0.1, 0, minutes["b"],
                 {"x60 availability page", "x60 availability ticket", "threshold: 5xx > 5 % for 5 min"},
                 "Twenty times the allowed rate. Expected: the x60 page in about a minute (43 minutes in production) "
                 "and the threshold after 7.5 minutes; the production page stays quiet, as 10 minutes of it spend "
                 "0.46 % of the 30-day budget."),
        Scenario("a", "60-second total outage, then recovery", 1.0, 0, minutes["a"],
                 {"x60 availability page", "x60 availability ticket"},
                 "Every request fails for a minute: 0.46 % of the 30-day budget. Expected: the production page stays "
                 "quiet, and the x60 alerts fire, since a minute stands for an hour on their clock. The threshold is "
                 "on its edge: a 60-second outage keeps the 5-minute error ratio above 5 % for about as long as the "
                 "alert's 5-minute `for`, so it either pages about 5 minutes after the outage began, long after it "
                 "ended, or goes pending and never fires, depending on a few seconds of outage and scrape timing "
                 "(`rules/tests/naive.test.yml`, with exactly 60 s, has it firing at 5:15 for 15 to 30 s). It is "
                 "reported, not judged.",
                 edge={"threshold: 5xx > 5 % for 5 min"}),
    ]


def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hms(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M:%S")


def mmss(seconds: float) -> str:
    return since(seconds).lstrip("+")


def since(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    sign = "-" if seconds < 0 else "+"
    seconds = abs(round(seconds))
    return f"{sign}{seconds // 60}:{seconds % 60:02d}"


def run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, cwd=ROOT)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(command)}: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def set_faults(error_rate: float, latency_ms: int, log) -> tuple[float, float, float, list[str]]:
    """Sets the faults and waits until every pod has applied them (scripts/settings.sh); returns when they were set,
    when the first and the last pod applied them (from the pods' own timestamped log lines), and how long each took."""
    changed = time.time()
    for line in run(["scripts/settings.sh", "faults", f"{error_rate:g}", str(latency_ms)]).splitlines():
        log(f"    {line.strip()}")
    expect = f"applied faults: error_rate={error_rate:g} added_latency_ms={latency_ms}"
    lines = run(["kubectl", "--namespace", "demo", "logs", "--selector", "app.kubernetes.io/name=slo-demo", "--prefix",
                 "--timestamps", "--since-time", utc(changed - 2)]).splitlines()
    times = {}
    for line in lines:
        match = re.match(r"\[pod/([^/]+)/[^\]]+\] (\S+) .*" + re.escape(expect) + r"\s*$", line)
        if match:
            times.setdefault(match.group(1), prom.parse_time(match.group(2)))
    if not times:
        raise RuntimeError(f"no pod logged {expect!r}")
    applied = [f"{pod}: {t - changed:.1f} s" for pod, t in sorted(times.items())]
    return changed, min(times.values()), max(times.values()), applied


def check_ready(log) -> float:
    """The stack is up, loads every rule group the scenarios read, runs at about 20 requests/s and has no faults.
    Returns how long Prometheus has been running (its history)."""
    groups = {g["name"] for g in prom.kubectl_raw("get", f"{prom.PROMETHEUS}/api/v1/rules")["data"]["groups"]}
    wanted = {"naive-thresholds", "sloth-slo-alerts-slo-demo-x60-requests-availability",
              "sloth-slo-alerts-slo-demo-x60-requests-latency", "sloth-slo-alerts-slo-demo-requests-availability",
              "sloth-slo-alerts-slo-demo-requests-latency"}
    if not wanted <= groups:
        raise RuntimeError(f"Prometheus has not loaded {sorted(wanted - groups)}: run make up")
    rate = prom.scalar(f"sum(rate(slo_demo_requests_total{{{WORK}}}[1m]))")
    if rate is None or not 15 <= rate <= 25:
        raise RuntimeError(f"the service gets {rate} requests/s; the scenarios assume 20 (make load RATE=20)")
    uptime = prom.scalar('time() - max(process_start_time_seconds{job="prometheus"})') or 0.0
    log(f"    rules loaded ({len(groups)} groups), {rate:.1f} requests/s, Prometheus up {uptime / 60:.0f} min")
    return uptime


def firing_intervals(start: float, end: float) -> dict[tuple[str, str, str], list[tuple[float, float]]]:
    """Every ALERTS series in [start, end], read every READ_STEP seconds, as (first, last) sample times per
    (alertname, severity, alertstate)."""
    params = {"query": "ALERTS", "start": f"{start:.0f}", "end": f"{end:.0f}", "step": str(READ_STEP)}
    data = prom.kubectl_raw("get", f"{prom.PROMETHEUS}/api/v1/query_range?{urllib.parse.urlencode(params)}")
    intervals: dict[tuple[str, str, str], list[tuple[float, float]]] = {}
    for series in data["data"]["result"]:
        labels = series["metric"]
        key = (labels.get("alertname", ""), labels.get("severity", ""), labels.get("alertstate", ""))
        spans = intervals.setdefault(key, [])
        for ts, _ in series["values"]:
            ts = float(ts)
            if spans and ts - spans[-1][1] <= 1.5 * READ_STEP:
                spans[-1] = (spans[-1][0], ts)
            else:
                spans.append((ts, ts))
    for spans in intervals.values():
        spans.sort()
    return intervals


def fault_stats(s: Scenario) -> dict[str, float]:
    """What the service did while the fault was on, from the first pod applying it to the last pod clearing it."""
    total = f'http_server_request_duration_seconds_bucket{{{WORK}, le="+Inf"}}'
    within = f'http_server_request_duration_seconds_bucket{{{WORK}, le="0.1"}}'
    seconds = max(STEP, round(s.recovered - s.began))
    p99 = prom.scalar(f"histogram_quantile(0.99, sum by (le) (increase(http_server_request_duration_seconds_bucket"
                      f"{{{WORK}}}[{seconds}s] @ {s.recovered:.0f})))")
    return {
        "requests": increase(f"slo_demo_requests_total{{{WORK}}}", s.began, s.recovered),
        "errors": increase(f'slo_demo_requests_total{{{WORK}, status_class="5xx"}}', s.began, s.recovered),
        "slow": max(0.0, increase(total, s.began, s.recovered) - increase(within, s.began, s.recovered)),
        "p99": p99 or 0.0,
    }


def increase(expr: str, start: float, end: float) -> float:
    seconds = max(STEP, round(end - start))
    value = prom.scalar(f"sum(increase({expr}[{seconds}s] @ {end:.0f})) or vector(0)")
    return value or 0.0


@dataclass
class Outcome:
    alert: Alert
    result: str  # fired, quiet, still firing
    fired: float | None = None
    pending: float | None = None
    pending_end: float | None = None  # when its first pending interval ended (fired, or went back to quiet)
    ended: float | None = None
    notified: float | None = None
    resolved_notice: float | None = None
    verdict: str = ""  # as expected, NOT as expected, not judged


def judge(s: Scenario, intervals, notices: list[dict]) -> list[Outcome]:
    outcomes = []
    for alert in ALERTS:
        spans = intervals.get((alert.alertname, alert.severity, "firing"), [])
        started = [span for span in spans if s.changed <= span[0] < s.window_end]
        carried = [span for span in spans if span[0] < s.changed <= span[1] + READ_STEP]
        outcome = Outcome(alert, "fired" if started else "still firing" if carried else "quiet")
        pending = [span for span in intervals.get((alert.alertname, alert.severity, "pending"), [])
                   if s.changed <= span[0] < s.window_end]
        if pending:
            outcome.pending, outcome.pending_end = pending[0][0], pending[0][1] + READ_STEP
        if started:
            fired, ended = started[0][0], started[-1][1] + READ_STEP
            outcome.fired = fired
            outcome.ended = ended if ended <= s.window_end else None  # None: still firing when the next phase began
            mine = [n for n in notices if n["alertname"] == alert.alertname and n["severity"] == alert.severity
                    and n["receiver"] == alert.severity]
            firing = [n["t"] for n in mine if n["status"] == "firing" and fired - STEP <= n["t"] < s.window_end]
            outcome.notified = min(firing) if firing else None
            if outcome.ended is not None:
                resolved = [n["t"] for n in mine if n["status"] == "resolved" and n["t"] >= outcome.ended - STEP]
                outcome.resolved_notice = min(resolved) if resolved else None
        if alert.name in HISTORY_LIMITED:
            outcome.verdict = "not judged (history-limited)"
        elif carried and not started:
            outcome.verdict = "not judged (still firing from the scenario before)"
        elif alert.name in s.edge:
            outcome.verdict = "not judged (on the edge, see above)"
        else:
            expected = alert.name in s.fires
            ok = bool(started) == expected
            outcome.verdict = "as expected" if ok else "NOT as expected"
        outcomes.append(outcome)
    return outcomes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quiet", type=float, default=55, help="minutes with no faults before the first scenario")
    parser.add_argument("--gap", type=float, default=8, help="minutes after each scenario, for its alerts to resolve")
    parser.add_argument("--tail", type=float, default=10, help="minutes after the last scenario")
    parser.add_argument("--minutes", default="c=24,d=12,b=10,a=1", help="each scenario's length in minutes")
    parser.add_argument("--output", default="docs/scenarios.md")
    parser.add_argument("--data", help="also save what the run read (JSON), for --render")
    parser.add_argument("--render", metavar="DATA", help="write the report from data saved by --data, with no run")
    args = parser.parse_args()
    if args.render:
        return render(Path(args.render), ROOT / args.output)
    plan = scenarios(parse_minutes(args.minutes))
    lines: list[str] = []

    def log(line: str = "") -> None:
        print(line, flush=True)
        lines.append(line)

    total = args.quiet + sum(s.minutes for s in plan) + args.gap * (len(plan) - 1) + args.tail
    log(f"{utc(time.time())} scenarios: about {total:.0f} min; report in {args.output}")
    uptime = check_ready(log)
    for line in run(["scripts/settings.sh", "faults", "0", "0"]).splitlines():
        log(f"    {line.strip()}")

    began = time.time()
    try:
        wait(began + args.quiet * 60, "quiet period, no faults", log)
        quiet_end = time.time()
        for i, s in enumerate(plan):
            log(f"{utc(time.time())} ({s.key}) {s.title}: error_rate {s.error_rate:g}, added latency {s.latency_ms} ms, "
                f"for {s.minutes:g} min")
            s.changed, s.began, _, s.applied = set_faults(s.error_rate, s.latency_ms, log)
            # Timed from the change itself: the pods follow both changes with the same kind of delay (the kubelet
            # syncs the ConfigMap every 10 s), so each pod runs the faults for about the set time.
            wait(s.changed + s.minutes * 60, f"({s.key}) faults on", log)
            log(f"{utc(time.time())} ({s.key}) clearing the faults")
            s.cleared, _, s.recovered, s.cleared_on = set_faults(0, 0, log)
            rest = args.tail if i == len(plan) - 1 else args.gap
            wait(s.recovered + rest * 60, f"({s.key}) recovery", log)
            s.window_end = time.time()
    finally:
        run(["scripts/settings.sh", "faults", "0", "0"])
    ended = time.time()
    time.sleep(30)  # the last evaluation and notifications

    log(f"{utc(time.time())} reading Prometheus and the alert log")
    intervals = firing_intervals(began - 60, ended)
    notices = [{**r, "t": prom.parse_time(r["received"])} for r in prom.alert_log()
               if prom.parse_time(r["received"]) >= began - 60]
    quiet_alerts = sorted({k[0] + "/" + k[1] for k, spans in intervals.items()
                           if k[2] == "firing" and any(began <= a < quiet_end for a, _ in spans)})
    results = {s.key: judge(s, intervals, notices) for s in plan}
    rate = increase(f"slo_demo_requests_total{{{WORK}}}", began, ended) / (ended - began)
    budget = {}
    for s in plan:
        errors = increase(f'slo_demo_requests_total{{{WORK}, status_class="5xx"}}', s.changed, s.window_end)
        requests = increase(f"slo_demo_requests_total{{{WORK}}}", s.changed, s.window_end)
        slow = increase(f'http_server_request_duration_seconds_bucket{{{WORK}, le="+Inf"}}', s.changed, s.window_end) \
            - increase(f'http_server_request_duration_seconds_bucket{{{WORK}, le="0.1"}}', s.changed, s.window_end)
        budget[s.key] = (requests, errors, max(0.0, slow))
    faults = {s.key: fault_stats(s) for s in plan}
    if args.data:
        Path(args.data).write_text(json.dumps({
            "quiet": args.quiet, "minutes": args.minutes, "rate": rate, "uptime": uptime, "began": began,
            "quiet_end": quiet_end, "ended": ended, "quiet_alerts": quiet_alerts, "lines": lines, "notices": notices,
            "suspends": SUSPENDS, "faults": faults,
            "budget": budget,
            "plan": [{k: getattr(s, k) for k in ("key", "changed", "began", "cleared", "recovered", "window_end",
                                                  "applied", "cleared_on")} for s in plan],
            "intervals": [[*key, spans] for key, spans in intervals.items()],
        }, indent=1), encoding="utf-8")
        log(f"{utc(time.time())} saved the run's data, for --render")
    write_report(ROOT / args.output, args.quiet, plan, results, budget, rate, uptime, began, quiet_end, ended,
                 quiet_alerts, intervals, notices, lines, faults)
    log(f"{utc(time.time())} wrote {args.output}")
    return verdict(plan, results, quiet_alerts)


def parse_minutes(text: str) -> dict[str, float]:
    return {k: float(v) for k, v in (item.split("=") for item in text.split(","))}


def verdict(plan: list[Scenario], results: dict[str, list[Outcome]], quiet_alerts: list[str]) -> int:
    failed = [f"({s.key}) {o.alert.name}: {o.result}" for s in plan for o in results[s.key]
              if o.verdict == "NOT as expected"] + [f"quiet period: {a} fired" for a in quiet_alerts]
    failed += [f"the machine was suspended from {utc(a)} to {utc(b)}" for a, b in SUSPENDS]
    if failed:
        print("NOT as expected:\n    " + "\n    ".join(failed), flush=True)
        return 1
    print("every judged alert did what it should", flush=True)
    return 0


def render(data_path: Path, output: Path) -> int:
    """Writes the report again from the data a run saved (--data), judging it with the current rules."""
    data = json.loads(data_path.read_text(encoding="utf-8"))
    plan = scenarios(parse_minutes(data["minutes"]))
    for s, saved in zip(plan, data["plan"], strict=True):
        if s.key != saved["key"]:
            raise SystemExit(f"{data_path}: scenario {saved['key']} where {s.key} was expected")
        for name, value in saved.items():
            setattr(s, name, value)
    intervals = {(name, severity, state): [(a, b) for a, b in spans]
                 for name, severity, state, spans in data["intervals"]}
    notices = data["notices"]
    results = {s.key: judge(s, intervals, notices) for s in plan}
    budget = {key: tuple(value) for key, value in data["budget"].items()}
    SUSPENDS[:] = [(a, b) for a, b in data.get("suspends", [])]
    write_report(output, data["quiet"], plan, results, budget, data["rate"], data["uptime"], data["began"],
                 data["quiet_end"], data["ended"], data["quiet_alerts"], intervals, notices, data["lines"],
                 data.get("faults", {}))
    print(f"wrote {output.relative_to(ROOT) if output.is_relative_to(ROOT) else output} from {data_path}")
    return verdict(plan, results, data["quiet_alerts"])


def wait(until: float, what: str, log) -> None:
    """Sleeps until the given time, with a line a minute: the phase and the alerts firing."""
    while (left := until - time.time()) > 0:
        before = time.time()
        time.sleep(min(60.0, left))
        if (stalled := time.time() - before - min(60.0, left)) > 30:
            # A laptop that sleeps stops the cluster too: Prometheus has nothing for that time, and every window
            # after it starts again from what came after. The run's timings no longer hold.
            SUSPENDS.append((before, time.time()))
            log(f"{utc(time.time())} the machine was suspended or stalled for {stalled / 60:.0f} min ({what}): this "
                "run's timings do not hold; run it again")
        firing = prom.query('ALERTS{alertstate="firing"}')
        names = sorted(f"{a['metric'].get('alertname')}/{a['metric'].get('severity')}" for a in firing)
        log(f"{utc(time.time())} {what}, {max(0.0, until - time.time()) / 60:.0f} min left; firing: "
            f"{', '.join(names) or 'none'}")


def write_report(path: Path, quiet: float, plan: list[Scenario], results: dict[str, list[Outcome]], budget, rate: float,
                 uptime: float, began: float, quiet_end: float, ended: float, quiet_alerts: list[str], intervals,
                 notices: list[dict], lines: list[str], faults: dict[str, dict[str, float]]) -> None:
    out: list[str] = []
    w = out.append
    w("# Live failure scenarios")
    w("")
    w(f"Measured by `make scenarios` (scripts/scenarios.py) from {utc(began)} to {utc(ended)}, on a new stack whose "
      f"Prometheus had run for {uptime / 60:.0f} minutes, at {rate:.1f} requests/s. Every number on this page comes from "
      "that run; the script writes the page.")
    w("")
    for a, b in SUSPENDS:
        w(f"**This run does not hold: the machine was suspended or stalled from {hms(a)} to {hms(b)} UTC "
          f"({(b - a) / 60:.0f} min).** Prometheus has no samples for that time, and every window after it reads "
          "only what came after.")
        w("")
    w("## What is live, what is scaled, what is simulated")
    w("")
    w("- **Live, real time:** the faults (`make faults`), the service and the whole path of an alert (OpenTelemetry, the "
      "collector, Prometheus scraping and evaluating rules every 15 s, Alertmanager, the alert log), and the threshold "
      "alerts of `rules/naive.rules.yml`, whose 5-minute windows run as they would in production.")
    w("- **Live, time x60:** the SLO alerts of `slo/live-x60/` (names ending in X60): the production SLOs, objectives "
      "and SLIs, on a clock 60 times faster: a 12-hour period, every alert window divided by 60, none shorter than a "
      "minute. A minute here stands for an hour of production. **Their timings are not production timings**, and "
      "the fixed delays (scrape, evaluation, Alertmanager's wait) do not scale.")
    w("- **Simulated:** the production SLO alerts over their real windows (5 minutes to 3 days), in promtool unit tests "
      "with synthetic series (`rules/tests/`). Their timings are in the last table.")
    w(f"- **Loaded, history-limited:** the production alerts also run here, but the cluster held about "
      f"{(uptime + quiet_end - began) / 60:.0f} minutes of history when the first fault began. A window longer than "
      "the history (6 h, 1 d, 3 d) reads over the history there is, so it reads high: it fires early and resolves "
      "late. Production tickets are reported and not judged; production pages are judged on whether they fire, since "
      "short history only makes them more eager.")
    w("- **One cluster, one scenario after another:** each gap lets the short windows clear, not the 24- and 72-minute "
      "windows of the x60 tickets, which still hold the errors of the scenario before. In (b) and (a) the x60 "
      "availability ticket can fire sooner than on a clean history; `rules/tests/slo-demo-slos-x60.test.yml` has "
      "the clean timings. *Still firing* means the alert was firing when the scenario began, from the one before; it "
      "does not count as firing for this scenario.")
    w("")
    w("Times below are from the moment the first pod applied the fault (*fired*, *notified*) or the last pod applied "
      "the recovery (*resolved*), in minutes:seconds. *Fired* and *resolved*: the first rule evaluation with the alert "
      "firing, or no longer firing, in Prometheus (evaluated every 15 s, read back every 5 s). *Notified*: when the "
      "alert log received Alertmanager's notification (it waits 10 s before a page and 1 min before a ticket, to "
      "group alerts).")
    w("")
    w("## Summary")
    w("")
    show = [s for k in "abcd" for s in plan if s.key == k]
    w("| Alert | " + " | ".join(f"({s.key}) {short(s)}" for s in show) + " |")
    w("|---|" + "---|" * len(show))
    for i, alert in enumerate(ALERTS):
        cells = []
        for s in show:
            o = results[s.key][i]
            cell = f"fired {since(o.fired - s.began)}" if o.fired is not None else o.result
            if o.result == "quiet" and o.pending is not None and o.pending_end is not None:
                cell = f"pending {since(o.pending - s.began)} to {since(o.pending_end - s.began)}, never fired"
            if o.alert.name in s.edge:
                cell += " (on the edge)"
            if o.verdict == "NOT as expected":
                cell += " (**not as expected**)"
            elif o.alert.family == "production" and o.result == "fired":
                cell += " (history-limited)"
            cells.append(cell)
        w(f"| {alert.name} | " + " | ".join(cells) + " |")
    w("")
    w(f"Quiet period ({quiet:g} min, no faults, before the first scenario): "
      + (f"**{', '.join(quiet_alerts)} fired**." if quiet_alerts else "no alert fired."))
    w("")
    for s in show:
        w(f"## ({s.key}) {s.title}")
        w("")
        w(f"{s.why}")
        w("")
        w(f"Faults set at {hms(s.changed)} and cleared at {hms(s.cleared)} UTC ({s.cleared - s.changed:.0f} s). The "
          f"pods applied them after {', '.join(s.applied)}, and the clearing after {', '.join(s.cleared_on)}: from "
          f"{hms(s.began)} (first pod) to {hms(s.recovered)} (last pod).")
        if f := faults.get(s.key):
            w("")
            w(f"In that time: {f['requests']:,.0f} requests, {100 * f['errors'] / f['requests']:.2f} % of them failed and "
              f"{100 * f['slow'] / f['requests']:.2f} % took longer than 100 ms; p99 {1000 * f['p99']:.0f} ms (estimated "
              "from the histogram's buckets).")
        w("")
        w("| Alert | Expected | What happened | Fired | Notified | Resolved | Resolved notice | Verdict |")
        w("|---|---|---|---|---|---|---|---|")
        for o in results[s.key]:
            expected = ("-" if o.alert.name in HISTORY_LIMITED else "either" if o.alert.name in s.edge
                        else "fire" if o.alert.name in s.fires else "quiet")
            what = o.result + (pending_text(o, s) if o.pending is not None else "")
            resolved = since(o.ended - s.recovered) if o.ended is not None else ("-" if o.result != "fired"
                                                                                 else "after the next phase began")
            w(f"| {o.alert.name} | {expected} | {what} | {since(o.fired - s.began) if o.fired else '-'} | "
              f"{since(o.notified - s.began) if o.notified else '-'} | {resolved} | "
              f"{since(o.resolved_notice - s.recovered) if o.resolved_notice else '-'} | {o.verdict} |")
        requests, errors, slow = budget[s.key]
        w("")
        outage = f", the same as {errors / rate:.0f} s of total outage at {rate:.1f} requests/s" if s.error_rate == 1 else ""
        w(f"Budget consumed from {hms(s.changed)} to {hms(s.window_end)} ({requests:,.0f} requests): "
          f"{consumed('availability', errors, 'failed', rate)}{outage}; "
          f"{consumed('latency', slow, 'slower than 100 ms', rate)}.")
        w("")
    w("## Thresholds against burn rates")
    w("")
    w("The same four failures, seen by the threshold alerts (live, real time), by the production SLO alerts over full "
      "windows (promtool) and by the x60 SLO alerts (live, a minute standing for an hour). Times from the first pod "
      "applying the fault.")
    w("")
    w("| Failure | Budget spent (30 days) | Threshold alert | Production SLO alerts (promtool) | x60 SLO alerts (live) |")
    w("|---|---|---|---|---|")
    for s in show:
        w(comparison_row(s, {o.alert.name: o for o in results[s.key]}, budget[s.key], rate))
    w("")
    w("## Production timings over full windows (promtool, simulated)")
    w("")
    w("Asserted by `rules/tests/slo-demo-slos-pages.test.yml` (1-minute steps, 6 hours of history) and "
      "`rules/tests/slo-demo-slos-tickets.test.yml` (10-minute evaluation, 3 days of history), with synthetic series "
      "at 20 requests/s; times from the start of the failure.")
    w("")
    w("| Failure | Availability page | Availability ticket | Latency page | Latency ticket |")
    w("|---|---|---|---|---|")
    w("| 60 s outage; 3 min of slow requests | quiet | quiet | quiet | quiet |")
    w("| 10 % errors for 1 h | 44 min (43.2 expected); resolved 2 min after | not asserted (6 h of history) | - | - |")
    w("| every request slow for 15 min | - | - | 9 min (8.6 expected); resolved 4 min after | not asserted |")
    w("| 2 % errors for 24 h | never | 18 h; resolved 4.5 h after | - | - |")
    w("| every request slow for 1 h | - | - | 10 min (10-minute grid) | 50 min (43.2 expected, 10-minute grid) |")
    w("")
    w("## Timeline")
    w("")
    w("Fault changes, and every alert's firing intervals and notifications, in UTC.")
    w("")
    w("```text")
    for line in timeline(plan, intervals, notices, ended):
        w(line)
    w("```")
    w("")
    w("## Runner output")
    w("")
    w("The runner's own lines, without its once-a-minute progress lines (the timeline above has what fired).")
    w("")
    w("```text")
    out.extend(line for line in lines if " min left; firing: " not in line)
    w("```")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def short(s: Scenario) -> str:
    if s.key == "a":
        return f"{s.minutes * 60:g} s outage"
    if s.latency_ms:
        return f"+{s.latency_ms} ms, {s.minutes:g} min"
    return f"{s.error_rate * 100:g} % errors, {s.minutes:g} min"


def spent(count: float, slo: str, rate: float, family: str) -> float:
    """The share of an SLO period's error budget that count failed (or slow) requests spend, at the measured rate."""
    return 100 * count / (ALLOWED[slo] * rate * PERIOD_DAYS[family] * 86400)


def pending_text(o: Outcome, s: Scenario) -> str:
    assert o.pending is not None
    if o.result == "fired":
        return f" (pending from {since(o.pending - s.began)})"
    end = f" to {since(o.pending_end - s.began)}" if o.pending_end is not None else ""
    return f" (pending from {since(o.pending - s.began)}{end}, never fired)"


def consumed(slo: str, count: float, what: str, rate: float) -> str:
    if count < 1:
        return f"{slo}: no requests {what}"
    return (f"{slo}: {count:,.0f} requests {what}, {spent(count, slo, rate, 'production'):.2f} % of the 30-day budget "
            f"({spent(count, slo, rate, 'x60'):.1f} % of the x60 12-hour budget)")


# What the production SLO alerts do over full windows, from the promtool tests (rules/tests/), per scenario.
PROMTOOL = {
    "a": "quiet",
    "b": "quiet for 10 min; a page at 44 min if it goes on",
    "c": "quiet for 24 min; a ticket at 18 h if it goes on, never a page",
    "d": "a page at 9 min",
}


def comparison_row(s: Scenario, by: dict[str, Outcome], budget, rate: float) -> str:
    slo = "latency" if s.latency_ms else "availability"
    _, errors, slow = budget
    cost = spent(slow if s.latency_ms else errors, slo, rate, "production")
    t = by["threshold: p99 > 500 ms for 5 min" if s.latency_ms else "threshold: 5xx > 5 % for 5 min"]
    if t.fired is not None:
        threshold = f"paged at {mmss(t.fired - s.began)}"
        if t.fired > s.recovered:
            threshold += f", {mmss(t.fired - s.recovered)} after the failure ended"
    elif t.result == "quiet" and t.pending is not None and t.pending_end is not None:
        threshold = (f"pending from {mmss(t.pending - s.began)} to {mmss(t.pending_end - s.began)}, "
                     "then quiet: never fired")
    else:
        threshold = "never fired" if t.result == "quiet" else t.result
    x60 = []
    for severity in ("page", "ticket"):
        o = by[f"x60 {slo} {severity}"]
        x60.append(f"{severity} at {mmss(o.fired - s.began)}" if o.fired is not None
                   else f"no {severity}" if o.result == "quiet" else f"{severity} {o.result}")
    return f"| ({s.key}) {s.title} | {cost:.2f} % | {threshold} | {PROMTOOL[s.key]} | {', '.join(x60)} |"


def timeline(plan: list[Scenario], intervals, notices: list[dict], ended: float) -> list[str]:
    events: list[tuple[float, str]] = []
    for s in plan:
        events.append((s.began, f"({s.key}) faults on: error_rate {s.error_rate:g}, added latency {s.latency_ms} ms"))
        events.append((s.recovered, f"({s.key}) faults cleared on every pod"))
    for (name, severity, state), spans in intervals.items():
        for start, end in spans:
            events.append((start, f"    {state} {name} {severity}"))
            if end + READ_STEP < ended:
                events.append((end + READ_STEP, f"    ended {name} {severity} ({state})"))
            else:
                events.append((ended, f"    still {state} at the end: {name} {severity}"))
    for n in notices:
        events.append((n["t"], f"        alert log: {n['receiver']} {n['status']} {n['alertname']} {n['severity']}"))
    return [f"{hms(t)}  {text}" for t, text in sorted(events)]


if __name__ == "__main__":
    sys.exit(main())
