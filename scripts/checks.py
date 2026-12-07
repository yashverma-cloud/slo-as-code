#!/usr/bin/env python3
"""The checks in scripts/lint.sh that read YAML or JSON. Run with the virtualenv's Python (.venv/bin/python), which
has PyYAML (a yamllint dependency). A failing check exits non-zero with the reason; a passing one says what it
evaluated, so that a pass cannot mean that nothing was checked.

  checks.py configmap <manifest> <name> <dir>
      writes each key of ConfigMap <name> to <dir>/<key>
  checks.py pins <versions.env> <Dockerfile> <workflow dir> <manifest>...
      every image is pinned by digest (the service's own image is never pulled), every action by commit
  checks.py wiring <relay config> <app manifest> <prometheus manifest>
      the service sends to the collector's OTLP port; the collector's metrics pipeline ends in the Prometheus
      exporter; Prometheus scrapes that exporter's port
  checks.py dashboards <dashboard dir> <grafana values>
      valid JSON, unique ids, panels inside the grid and not overlapping, known panel types and data sources, and
      each query parsed as PromQL by promtool
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

import yaml

DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
COMMIT = re.compile(r"@[0-9a-f]{40}$")


class CheckFailed(Exception):
    pass


def load_docs(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [doc for doc in yaml.safe_load_all(f) if doc]


def find(docs: list[dict], kind: str, name: str) -> dict:
    for doc in docs:
        if doc.get("kind") == kind and doc.get("metadata", {}).get("name") == name:
            return doc
    raise CheckFailed(f"no {kind} named {name}")


def read_env(path: str) -> dict[str, str]:
    values = {}
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


# configmap ----------------------------------------------------------------------------------------------------------

def configmap(manifest: str, name: str, directory: str) -> None:
    data = find(load_docs(manifest), "ConfigMap", name).get("data") or {}
    if not data:
        raise CheckFailed(f"ConfigMap {name} has no data")
    for key, value in data.items():
        (pathlib.Path(directory) / key).write_text(value, encoding="utf-8")


# pins ---------------------------------------------------------------------------------------------------------------

def pod_spec(doc: dict) -> dict | None:
    kind = doc.get("kind")
    spec = doc.get("spec") or {}
    if kind == "Pod":
        return spec
    if kind in ("Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"):
        return spec.get("template", {}).get("spec")
    if kind == "CronJob":
        return spec.get("jobTemplate", {}).get("spec", {}).get("template", {}).get("spec")
    return None


def pins(env_file: str, dockerfile: str, workflow_dir: str, manifests: list[str]) -> None:
    env = read_env(env_file)
    app_image = env["APP_IMAGE"]
    problems = []
    for key in ("KIND_NODE_IMAGE", "PYTHON_IMAGE"):
        if not DIGEST.search(env.get(key, "")):
            problems.append(f"versions.env: {key} is not pinned by digest: {env.get(key)!r}")

    # The service's Dockerfile takes its base image from versions.env (PYTHON_IMAGE) and nothing else.
    stages = set()
    for line in pathlib.Path(dockerfile).read_text(encoding="utf-8").splitlines():
        match = re.match(r"\s*FROM\s+(\S+)(?:\s+AS\s+(\S+))?", line, re.IGNORECASE)
        if match:
            image, stage = match.groups()
            if image not in ("${PYTHON_IMAGE}", "$PYTHON_IMAGE") and image not in stages and not DIGEST.search(image):
                problems.append(f"{dockerfile}: FROM {image} is not PYTHON_IMAGE and not pinned by digest")
            if stage:
                stages.add(stage)

    images = 0
    for manifest in manifests:
        for doc in load_docs(manifest):
            spec = pod_spec(doc)
            if not spec:
                continue
            where = f"{pathlib.Path(manifest).name}: {doc['kind']} {doc['metadata']['name']}"
            for container in (spec.get("initContainers") or []) + (spec.get("containers") or []):
                images += 1
                image = container.get("image", "")
                if image == app_image:
                    # Built by `make up` and loaded into the kind node: pulling it would fail.
                    if container.get("imagePullPolicy") != "Never":
                        problems.append(f"{where}: {image} needs imagePullPolicy: Never")
                elif not DIGEST.search(image):
                    problems.append(f"{where}: image {image} is not pinned by digest (or is not APP_IMAGE {app_image})")
    if not images:
        problems.append("no container images found in the rendered manifests")

    actions = 0
    for workflow in sorted(pathlib.Path(workflow_dir).glob("*.y*ml")):
        for job_name, job in (yaml.safe_load(workflow.read_text(encoding="utf-8")).get("jobs") or {}).items():
            for step in job.get("steps") or []:
                uses = step.get("uses")
                if not uses or uses.startswith("./"):
                    continue
                actions += 1
                if not COMMIT.search(uses):
                    problems.append(f"{workflow.name}: job {job_name}: {uses} is not pinned to a commit")
    if problems:
        raise CheckFailed("\n".join(problems))
    print(f"    ok: {images} container images pinned by digest or the local APP_IMAGE, {actions} actions pinned to "
          "a commit, kind node and Python base images pinned by digest")


# wiring -------------------------------------------------------------------------------------------------------------

def port_of(endpoint: str) -> int:
    """The port of 'host:port' or a URL; the collector writes its endpoints as '${env:MY_POD_IP}:4318'."""
    if "://" in endpoint:
        port = urlsplit(endpoint).port
        if port is None:
            raise CheckFailed(f"no port in {endpoint}")
        return port
    return int(endpoint.rsplit(":", 1)[1])


def wiring(relay_file: str, app_manifest: str, prometheus_manifest: str) -> None:
    relay = yaml.safe_load(pathlib.Path(relay_file).read_text(encoding="utf-8"))
    pipeline = (((relay.get("service") or {}).get("pipelines") or {}).get("metrics")) or {}
    if "otlp" not in (pipeline.get("receivers") or []) or "prometheus" not in (pipeline.get("exporters") or []):
        raise CheckFailed(f"the collector's metrics pipeline must run from the otlp receiver to the prometheus "
                          f"exporter: {pipeline}")
    http = (((relay.get("receivers") or {}).get("otlp") or {}).get("protocols") or {}).get("http")
    if not http:
        raise CheckFailed("the collector's otlp receiver has no http protocol (the service sends OTLP/HTTP)")
    receiver_port = port_of(http["endpoint"])
    exporter_port = port_of(relay["exporters"]["prometheus"]["endpoint"])

    service = find(load_docs(app_manifest), "Deployment", "slo-demo")
    env = {e["name"]: e.get("value", "") for c in service["spec"]["template"]["spec"]["containers"]
           for e in c.get("env") or []}
    sends_to = env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    if not sends_to.startswith("http://otel-collector.") or port_of(sends_to) != receiver_port:
        raise CheckFailed(f"the service sends to {sends_to!r}, which does not match the collector's OTLP/HTTP "
                          f"receiver (otel-collector, port {receiver_port})")

    config = yaml.safe_load(find(load_docs(prometheus_manifest), "ConfigMap", "prometheus-server")["data"]
                            ["prometheus.yml"])
    scraped = [(job["job_name"], target) for job in config.get("scrape_configs") or []
               for static in job.get("static_configs") or [] for target in static.get("targets") or []
               if target.startswith("otel-collector.") and port_of(target) == exporter_port]
    if not scraped:
        raise CheckFailed(f"no Prometheus scrape job targets the collector's Prometheus exporter "
                          f"(otel-collector, port {exporter_port})")
    print(f"    ok: service -> {sends_to} -> collector otlp receiver :{receiver_port} -> metrics pipeline -> "
          f"prometheus exporter :{exporter_port} -> scrape job {scraped[0][0]}")


# dashboards ---------------------------------------------------------------------------------------------------------

# Grafana's core panel types: a typo shows as "panel plugin not found" only once the dashboard is opened.
PANEL_TYPES = {
    "alertlist", "annolist", "barchart", "bargauge", "candlestick", "canvas", "dashlist", "datagrid", "flamegraph",
    "gauge", "geomap", "heatmap", "histogram", "logs", "news", "nodeGraph", "piechart", "row", "stat",
    "state-timeline", "status-history", "table", "text", "timeseries", "traces", "trend", "xychart",
}
# Grafana's built-in variables for Prometheus queries, replaced by sample values so that promtool can parse the query.
GRAFANA_VARIABLES = {
    "__rate_interval": "1m", "__rate_interval_ms": "60000", "__interval": "15s", "__interval_ms": "15000",
    "__range": "5m", "__range_s": "300", "__range_ms": "300000",
}
VARIABLE = re.compile(r"\$\{?(\w+)\}?")
GRID_COLUMNS = 24


def identifier(text: object) -> str:
    return re.sub(r"\W", "_", str(text))


def no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    duplicates = sorted({k for k in keys if keys.count(k) > 1})
    if duplicates:
        raise CheckFailed(f"duplicate keys: {', '.join(duplicates)}")
    return dict(pairs)


def unknown_source(source: object, sources: dict[str, str]) -> bool:
    """True unless the reference is {"type": ..., "uid": ...} naming a provisioned data source of that type."""
    if not isinstance(source, dict):
        return True
    return source.get("uid") not in sources or source.get("type") != sources[source["uid"]]


def all_panels(panels: list[dict]) -> list[dict]:
    """Every panel, those inside collapsed rows included."""
    found = []
    for panel in panels:
        found.append(panel)
        found.extend(all_panels(panel.get("panels") or []))
    return found


def overlaps(a: dict, b: dict) -> bool:
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


def check_layout(where: str, panels: list[dict], problems: list[str]) -> None:
    """Panels at one level (the dashboard, or one collapsed row) lie inside the 24 columns and do not overlap."""
    placed = []
    for panel in panels:
        grid = panel.get("gridPos") or {}
        name = f"{where}: panel {panel.get('id')} ({panel.get('title', '')!r})"
        if not all(isinstance(grid.get(k), int) for k in ("x", "y", "w", "h")):
            problems.append(f"{name}: gridPos needs integer x, y, w and h: {grid}")
            continue
        if grid["x"] < 0 or grid["y"] < 0 or grid["w"] < 1 or grid["h"] < 1 or grid["x"] + grid["w"] > GRID_COLUMNS:
            problems.append(f"{name}: gridPos {grid} is outside the {GRID_COLUMNS}-column grid")
        for other_name, other in placed:
            if overlaps(grid, other):
                problems.append(f"{name} overlaps {other_name}")
        placed.append((name, grid))
        if panel.get("type") == "row" and panel.get("collapsed"):
            check_layout(f"{where} (row {panel.get('id')})", panel.get("panels") or [], problems)


def dashboards(directory: str, grafana_values: str) -> None:
    values = yaml.safe_load(pathlib.Path(grafana_values).read_text(encoding="utf-8"))
    sources = {d["uid"]: d["type"] for d in values["datasources"]["datasources.yaml"]["datasources"]}
    files = sorted(pathlib.Path(directory).glob("*.json"))
    if not files:
        raise CheckFailed(f"no dashboards in {directory}")

    problems: list[str] = []
    queries: list[tuple[str, str, str]] = []  # (record name for promtool, where, PromQL)
    uids: dict[str, str] = {}
    titles: dict[str, str] = {}
    panel_count = 0
    for path in files:
        try:
            dashboard = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=no_duplicate_keys)
        except (json.JSONDecodeError, CheckFailed) as error:
            problems.append(f"{path.name}: not valid JSON: {error}")
            continue
        for key, kind in (("uid", str), ("title", str), ("schemaVersion", int), ("panels", list)):
            if not isinstance(dashboard.get(key), kind) or dashboard.get(key) in ("", []):
                problems.append(f"{path.name}: {key} is missing or not a {kind.__name__}")
        if problems:
            continue
        for key, seen in (("uid", uids), ("title", titles)):
            if dashboard[key] in seen:
                problems.append(f"{path.name}: {key} {dashboard[key]!r} is also used by {seen[dashboard[key]]}")
            seen[dashboard[key]] = path.name
        check_layout(path.name, dashboard["panels"], problems)
        defined = {v.get("name") for v in (dashboard.get("templating") or {}).get("list") or []}

        ids = set()
        for panel in all_panels(dashboard["panels"]):
            panel_count += 1
            where = f"{path.name}: panel {panel.get('id')} ({panel.get('title', '')!r})"
            if not isinstance(panel.get("id"), int) or panel["id"] in ids:
                problems.append(f"{where}: the id is missing or used twice")
            ids.add(panel.get("id"))
            if panel.get("type") not in PANEL_TYPES:
                problems.append(f"{where}: unknown panel type {panel.get('type')!r}")
            if panel.get("datasource") and unknown_source(panel["datasource"], sources):
                problems.append(f"{where}: unknown data source {panel['datasource']!r} (known: {sources})")
                continue
            ref_ids = set()
            for target in panel.get("targets") or []:
                source = target.get("datasource") or panel.get("datasource")
                if not source or unknown_source(source, sources):
                    problems.append(f"{where}: unknown data source {source!r} (known: {sources})")
                    continue
                uid = source["uid"]
                ref = target.get("refId")
                if not ref or ref in ref_ids:
                    problems.append(f"{where}: refId {ref!r} missing or used twice")
                ref_ids.add(ref)
                if sources[uid] != "prometheus":
                    continue
                expr = target.get("expr", "")
                if not expr.strip():
                    problems.append(f"{where}, query {ref}: empty expr")
                    continue
                unknown = sorted({m for m in VARIABLE.findall(expr) if m not in GRAFANA_VARIABLES and m not in defined})
                if unknown:
                    problems.append(f"{where}, query {ref}: unknown variables {unknown}")
                    continue
                expr = VARIABLE.sub(lambda m: GRAFANA_VARIABLES.get(m.group(1), ".+"), expr)
                record = f"dashboard:{identifier(dashboard['uid'])}:panel_{panel.get('id')}_{identifier(ref)}"
                queries.append((record, f"{where}, query {ref}", expr))

        home = ((values.get("grafana.ini") or {}).get("dashboards") or {}).get("default_home_dashboard_path")
        if home and not (pathlib.Path(directory) / pathlib.Path(home).name).is_file():
            problems.append(f"{grafana_values}: the home dashboard {home} is not in {directory}/")

    if not problems and not queries:
        problems.append("no PromQL queries found in the dashboards")
    if not problems:
        problems.extend(check_promql(queries))
    if problems:
        raise CheckFailed("\n".join(problems))
    print(f"    ok: {len(files)} dashboards, {panel_count} panels, {len(queries)} PromQL queries parsed by promtool")


def check_promql(queries: list[tuple[str, str, str]]) -> list[str]:
    """Parses every query with promtool, as the expressions of recording rules in a scratch rule file."""
    where = {record: name for record, name, _ in queries}
    groups = {"groups": [{"name": "dashboard-queries", "rules": [{"record": r, "expr": e} for r, _, e in queries]}]}
    with tempfile.NamedTemporaryFile("w", suffix=".yml", encoding="utf-8") as f:
        yaml.safe_dump(groups, f)
        f.flush()
        result = subprocess.run(["promtool", "check", "rules", "--lint=none", f.name], capture_output=True, text=True)
    if result.returncode == 0:
        return []
    output = result.stdout + result.stderr
    named = [f"{name}: {line.strip()}" for line in output.splitlines() for record, name in where.items()
             if f'"{record}"' in line]
    return named or [f"promtool rejected a dashboard query:\n{output}"]


def main(argv: list[str]) -> int:
    commands = {
        "configmap": (configmap, 3, False),
        "pins": (pins, 4, True),
        "wiring": (wiring, 3, False),
        "dashboards": (dashboards, 2, False),
    }
    if not argv or argv[0] not in commands:
        print(__doc__, file=sys.stderr)
        return 2
    function, count, rest = commands[argv[0]]
    args = argv[1:]
    if len(args) < count or (not rest and len(args) != count):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if rest:
            function(*args[:count - 1], args[count - 1:])
        else:
            function(*args)
    except CheckFailed as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
