# Runbook

Operating the stack: bring it up, look at it, change the load and the faults, change what is in Git, and tear it
down. [architecture.md](architecture.md) explains the parts; the [README](../README.md) lists every make target.

## What you need

- Linux on x86_64 (WSL2 works), with Docker running and usable without sudo.
- bash 5, make, curl, tar, sha256sum and Python 3.12 or later (the checks, scripts and unit tests use it).
- About 2 GB of free memory for the node, and network access on the first run: the tools come from GitHub releases,
  dl.k8s.io, get.helm.sh and PyPI, the images from Docker Hub and quay.io.

Nothing is installed outside the clone: the tools go into `bin/` (and yamllint into `.venv/`), the charts and schema
caches into `.cache/`, and the kubeconfig into `.kube/config`. Every download is checked against its sha256 in
`versions.env`, and every image is pinned by digest.

## Bring it up from zero

```bash
make tools     # about 1 minute: kind, kubectl, helm, kubeconform, yamllint, promtool, amtool, otelcol
make up        # about 6.5 minutes the first time, most of it pulling images into the new node
make status    # the pods, the releases, the settings, the targets, the numbers, the dashboard panels
```

`make up` converges: run it again after any change in Git, or to repair the stack. When nothing changed it takes
about 15 seconds. It rebuilds the service image every time; the pods roll only when the build changed (the image ID
is in the pod template).

To run kubectl or helm yourself, point them at this cluster first:

```bash
export KUBECONFIG=$PWD/.kube/config PATH=$PWD/bin:$PATH
```

## Look at it

| Command | Opens | Notes |
|---|---|---|
| `make grafana` | http://localhost:3000 | The dashboard "SLO demo: the service" is the home page; viewers need no login. `make grafana-password` prints the admin password. |
| `make prometheus` | http://localhost:9090 | Targets, rules and ad hoc queries. |
| `make alertmanager` | http://localhost:9093 | Empty until the SLO alerts arrive. |

Each runs a port-forward in the foreground; stop it with Ctrl-C. `make status` reads the same numbers without a
browser, and runs every dashboard panel's queries through Grafana to show which panels have data.

## Change the load

```bash
make load RATE=50   # requests per second, 0 to 1000; RATE=0 pauses the load
make load           # back to the default, 20
```

The rate is in the ConfigMap `loadgen`. The script patches it, waits until the load generator logs the new rate and
prints how long that took: 3 to 14 seconds in the measured runs, the time the kubelet takes to update a mounted
ConfigMap (the kind config makes it sync every 10 seconds instead of every minute). The load is open loop: requests go
out on schedule whether or not earlier ones have answered, each on a new connection, so a slow service cannot slow the
load down and every request can reach either pod.

## Inject faults

```bash
make faults ERROR_RATE=0.2 LATENCY_MS=150   # 20 percent of requests fail with HTTP 500, all take 150 ms longer
make faults                                  # clear both
```

The settings are in the ConfigMap `slo-demo-faults`. The script waits until every service pod logs
`applied faults: ...` and prints how long each took (11 to 14 seconds in the measured runs). The dashboard's "Now"
row and the error ratio panel show the change within about a minute (one-minute rate windows). The "Injected
faults" panel shows what the pods report they apply, so the cause and the effect sit side by side.

Values outside the range (error rate 0 to 1, latency 0 to 10000 ms) are refused by the script; if one reaches a pod
anyway, the pod keeps its previous setting and logs a warning.

## Measure a baseline

```bash
make baseline                 # 10 minutes at 20 requests per second, after a 1-minute warm-up
make baseline MINUTES=5 RATE=40
```

It clears the faults, sets the load, waits, prints a line a minute and then writes `docs/baseline.md`: the request
rate, the status classes, p50, p95 and p99 from the histogram, the load generator's own view, and the CPU and memory
of every pod and of the whole node, with the raw output. Leave the stack alone while it runs.

## Change what is in Git

| To change | Edit | Then |
|---|---|---|
| A dashboard | `dashboards/*.json` (any number of files) | `make lint`, then `make up`: Grafana picks it up within about a minute |
| Recording rules | `rules/*.rules.yml`, with a unit test in `rules/tests/` | `make lint`, then `make up`: Prometheus reloads its config on its own |
| Prometheus, Alertmanager, the collector or Grafana | `deploy/helm/<release>.yaml` | `make lint`, then `make up` |
| The service or the load generator | `app/` and `deploy/app/` | `make test` and `make smoke`, then `make up` |
| A version | `versions.env` (the version and its sha256 or digest, from the upstream release) | `make tools`, `make lint`, `make up` |
| A Python dependency | `app/requirements.in` | the pip-compile command in its header, then `make smoke` |

Rule files must be named `*.rules.yml`: `make up` loads each one into Prometheus, and `make lint` fails if the server
would load a different number of files than `rules/` holds.

## Checks before review

```bash
make lint      # what CI runs: 9 checks, about 10 seconds once the tools and schemas are cached
make selftest  # plants one error per check in a copy of the repo; fails unless every check catches its error
make smoke     # builds the image, runs it read-only in Docker and changes its faults at runtime
```

CI runs the same three scripts on every pull request.

## Tear down

```bash
make down      # deletes the cluster, about 12 seconds
make clean     # also deletes bin/, .cache/, .kube/ and .venv/
```

Nothing outside the clone is left behind except the images in Docker's cache.

## Troubleshooting

| Symptom | Look at | Usual cause |
|---|---|---|
| `make up` stops at a Helm release | `kubectl -n monitoring get pods`, then `kubectl -n monitoring describe pod <pod>` | An image still pulling (Helm waits 5 minutes), or a container out of memory |
| Grafana restarts, `OOMKilled` | `kubectl -n monitoring describe pod -l app.kubernetes.io/name=grafana` | Grafana 13 used 270 to 410 MiB in the measured runs; its limit is 640Mi in `deploy/helm/grafana.yaml` |
| A target is down in `make status` | `kubectl -n monitoring logs deploy/otel-collector` | The collector restarting, or a changed port; `make lint` checks the ports line up |
| Panels show no data | `make status`: targets, then the numbers | No traffic (`make load`), or the service cannot reach the collector: `kubectl -n demo logs deploy/slo-demo` |
| Old pods still listed in "Requests per second by pod" | wait 5 minutes | The collector keeps a series for 5 minutes after its last update |
| `make load` or `make faults` waits a long time | `kubectl -n demo logs deploy/loadgen` or `deploy/slo-demo` | The kubelet updates mounted ConfigMaps every 10 seconds plus its cache time; the script gives up after 120 s |
| `make grafana` says the port is in use | `ss -ltn` (port 3000) | Another port-forward still running |
