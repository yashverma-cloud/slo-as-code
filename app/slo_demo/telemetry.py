"""OpenTelemetry metrics for the service, exported over OTLP/HTTP to the collector.

The exporter reads its settings from the standard environment variables (deploy/app/slo-demo.yaml sets them):
OTEL_EXPORTER_OTLP_ENDPOINT, OTEL_METRIC_EXPORT_INTERVAL, OTEL_SERVICE_NAME and OTEL_RESOURCE_ATTRIBUTES.
Through the collector's Prometheus exporter the instruments become:
  slo_demo_requests_total                       counter: requests by route, method, status code and status class
  http_server_request_duration_seconds_bucket   histogram: request duration, same labels
  slo_demo_fault_error_ratio                    gauge: the error rate the service is set to inject
  slo_demo_fault_added_latency_seconds          gauge: the latency the service is set to add
"""

from __future__ import annotations

from collections.abc import Callable

from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource

from .faults import Faults, status_class

# Bucket bounds, in seconds: the ones the OpenTelemetry HTTP conventions recommend. An SLO's latency threshold must be
# one of them for the SLO to count requests exactly.
DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0)


class Telemetry:
    def __init__(self, current_faults: Callable[[], Faults]) -> None:
        self._current_faults = current_faults
        reader = PeriodicExportingMetricReader(OTLPMetricExporter())
        self.provider = MeterProvider(
            resource=Resource.create(),
            metric_readers=[reader],
            views=[
                View(
                    instrument_name="http.server.request.duration",
                    aggregation=ExplicitBucketHistogramAggregation(DURATION_BUCKETS),
                )
            ],
        )
        meter = self.provider.get_meter("slo_demo")
        self._requests = meter.create_counter(
            "slo_demo.requests", unit="{request}", description="Requests handled, by route, method and status."
        )
        # The /work counters for success and failure start at zero, so the error series exists before the first
        # error: an SLO's error ratio is then 0 rather than missing, and rate() counts the first failures (a series
        # that first appears with failures already counted loses them).
        for status_code in (200, 500):
            self._requests.add(0, self._attributes("/work", "GET", status_code))
        self._duration = meter.create_histogram(
            "http.server.request.duration", unit="s", description="Duration of HTTP server requests."
        )
        meter.create_observable_gauge(
            "slo_demo.fault.error",
            callbacks=[self._observe_error_rate],
            unit="1",
            description="Share of /work requests the service is set to fail.",
        )
        meter.create_observable_gauge(
            "slo_demo.fault.added_latency",
            callbacks=[self._observe_added_latency],
            unit="s",
            description="Latency the service is set to add to /work requests.",
        )

    def _observe_error_rate(self, _options: CallbackOptions):
        return [Observation(self._current_faults().error_rate)]

    def _observe_added_latency(self, _options: CallbackOptions):
        return [Observation(self._current_faults().added_latency_ms / 1000)]

    @staticmethod
    def _attributes(route: str, method: str, status_code: int) -> dict[str, str | int]:
        return {
            "http.route": route,
            "http.request.method": method,
            "http.response.status_code": status_code,
            "status_class": status_class(status_code),
        }

    def record(self, route: str, method: str, status_code: int, seconds: float) -> None:
        attributes = self._attributes(route, method, status_code)
        self._requests.add(1, attributes)
        self._duration.record(seconds, attributes)

    def shutdown(self) -> None:
        """Exports what is left and stops the exporter (called when the pod stops)."""
        self.provider.shutdown()
