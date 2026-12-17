"""A stand-in for a pager and a ticket queue: receives Alertmanager's webhook notifications and logs every alert in
them as one JSON line, so that what was sent, to which receiver and when it arrived can be read back with
`kubectl logs`. Nothing leaves the cluster.

  POST /<receiver>  an Alertmanager webhook notification (payload version 4); <receiver> is the path Alertmanager's
                    receiver posts to (page or ticket), and is logged with each alert
  GET  /healthz     liveness and readiness

Run with `python -m slo_demo.alertlog` (port 8080, or $PORT). Standard library only.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("slo_demo.alertlog")

MAX_BODY = 1 << 20  # bytes; Alertmanager's notifications are a few kilobytes
RECEIVER = re.compile(r"^/([a-z][a-z0-9-]{0,62})$")


class BadNotification(ValueError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def alert_lines(receiver: str, body: bytes, received: str) -> list[str]:
    """One JSON line per alert in a notification: when it arrived, the receiver, the alert's own status (firing or
    resolved), its name and severity, all its labels, and when Alertmanager says it started and ended."""
    try:
        notification = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BadNotification(f"not JSON: {error}") from None
    alerts = notification.get("alerts") if isinstance(notification, dict) else None
    if not isinstance(alerts, list) or not alerts:
        raise BadNotification("no alerts in the notification")
    lines = []
    for alert in alerts:
        labels = alert.get("labels") if isinstance(alert, dict) else None
        if not isinstance(labels, dict):
            raise BadNotification("an alert without labels")
        record = {
            "event": "alert",
            "received": received,
            "receiver": receiver,
            "status": alert.get("status", notification.get("status", "")),
            "alertname": labels.get("alertname", ""),
            "severity": labels.get("severity", ""),
            "labels": dict(sorted(labels.items())),
            "startsAt": alert.get("startsAt", ""),
            "endsAt": alert.get("endsAt", ""),
        }
        lines.append(json.dumps(record, separators=(",", ":")))
    return lines


class Handler(BaseHTTPRequestHandler):
    server_version = "alertlog"

    def _reply(self, status: int, text: str) -> None:
        body = (text + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 (the name http.server calls)
        if self.path == "/healthz":
            self._reply(200, "ok")
        else:
            self._reply(404, "not found")

    def do_POST(self) -> None:  # noqa: N802
        received = utc_now()
        match = RECEIVER.match(self.path)
        if not match:
            self._reply(404, "post to /<receiver>")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._reply(411, "Content-Length required")
            return
        if not 0 < length <= MAX_BODY:
            self._reply(413, f"a notification must be 1 to {MAX_BODY} bytes")
            return
        try:
            lines = alert_lines(match.group(1), self.rfile.read(length), received)
        except BadNotification as error:
            log.warning("refused a notification on %s: %s", self.path, error)
            self._reply(400, str(error))
            return
        for line in lines:
            print(line, flush=True)
        self._reply(200, f"logged {len(lines)} alerts")

    def log_message(self, format: str, *args) -> None:  # noqa: A002 (the signature http.server defines)
        pass  # one line per alert is the log; no access log


def serve(port: int) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    log.info("listening on port %d", port)
    server.serve_forever()


if __name__ == "__main__":
    serve(int(os.environ.get("PORT", "8080")))
