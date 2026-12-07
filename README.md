# slo-as-code

Service level objectives defined as code, on a laptop. A small instrumented service runs on a local kind cluster
with OpenTelemetry, Prometheus, Grafana and Alertmanager, and the goal is alerts that page on error-budget burn
instead of raw thresholds, proven with failures induced on purpose.

Work in progress: the platform and the measurable service come first, the SLOs and their alerts next.
