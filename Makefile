# SLOs as code on a local kind cluster. `make help` lists the targets.
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

CLUSTER    ?= slo
RATE       ?= 20
ERROR_RATE ?= 0
LATENCY_MS ?= 0
MINUTES    ?= 10
export CLUSTER
export PATH := $(CURDIR)/bin:$(PATH)
export KUBECONFIG := $(CURDIR)/.kube/config

CHECK_TOOLS := helm kubectl kubeconform yamllint promtool amtool otelcol sloth

.PHONY: help tools up down status load faults baseline slo-generate alerts scenarios grafana prometheus alertmanager grafana-password lint selftest secret-scan smoke test clean

help: ## List the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-17s %s\n", $$1, $$2}'

tools: ## Download every pinned tool into ./bin (yamllint into ./.venv)
	@scripts/tools.sh

up: ## Create the cluster; install Prometheus, Alertmanager, the collector, Grafana, the service and the load generator
	@scripts/up.sh

down: ## Delete the cluster
	@scripts/down.sh

status: ## Pods, releases, settings, scrape targets, the service's numbers, dashboard panels, memory by pod
	@scripts/status.sh

load: ## Set the load: make load RATE=<requests per second> (0 pauses; default 20)
	@scripts/settings.sh load "$(RATE)"

faults: ## Inject faults: make faults ERROR_RATE=<0 to 1> LATENCY_MS=<ms>; with no values, clears them
	@scripts/settings.sh faults "$(ERROR_RATE)" "$(LATENCY_MS)"

baseline: ## Steady load, no faults, for MINUTES (10) at RATE (20); writes docs/baseline.md
	@scripts/baseline.py --minutes "$(MINUTES)" --rate "$(RATE)"

slo-generate: ## Generate the SLO rules (rules/*-slos*.rules.yml) from the Sloth specs in slo/; commit the result
	@scripts/tools.sh sloth
	@scripts/slo.sh generate

alerts: ## Alerts firing or pending in Prometheus, and the last notifications the alert log received
	@scripts/prom.py alerts

scenarios: ## Run the live failure scenarios against the x60 SLOs (about 2 h 20 min); writes docs/scenarios.md (DATA=<file> also saves the raw data)
	@scripts/scenarios.py $(if $(DATA),--data $(DATA))

grafana: ## Serve Grafana on http://localhost:3000 (dashboards open without a login)
	@kubectl --namespace monitoring port-forward svc/grafana 3000:80

prometheus: ## Serve Prometheus on http://localhost:9090
	@kubectl --namespace monitoring port-forward svc/prometheus-server 9090:80

alertmanager: ## Serve Alertmanager on http://localhost:9093
	@kubectl --namespace monitoring port-forward svc/prometheus-alertmanager 9093:9093

grafana-password: ## Print Grafana's generated admin password (it is never stored in Git)
	@kubectl --namespace monitoring get secret grafana-admin --output jsonpath='{.data.admin-password}' | base64 -d; echo

lint: ## Run the CI checks: yamllint, pins, kubeconform, promtool, Sloth drift, rule tests, amtool, otelcol, dashboards, unit tests
	@scripts/tools.sh $(CHECK_TOOLS)
	@scripts/lint.sh

selftest: ## Plant one error per check in a copy of the repo; fails unless every check catches its error
	@scripts/tools.sh $(CHECK_TOOLS) gitleaks
	@scripts/selftest.sh

secret-scan: ## Scan every commit on every branch, and the working tree, for keys and tokens (gitleaks)
	@scripts/tools.sh gitleaks
	@scripts/secret-scan.sh

smoke: ## Build the service image, run it read-only in Docker and change its faults at runtime (no cluster)
	@scripts/smoke.sh

test: ## The service's unit tests (Python standard library only)
	@scripts/lint.sh unit

clean: down ## Delete the cluster, the downloaded tools and the caches
	@rm -rf bin .cache .kube .venv
