import contextlib
import io
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from slo_demo.alertlog import BadNotification, Handler, alert_lines

# A notification as Alertmanager's webhook sends it (payload version 4), trimmed to the fields alertlog reads.
NOTIFICATION = {
    "version": "4",
    "status": "firing",
    "receiver": "page",
    "alerts": [
        {
            "status": "firing",
            "labels": {"alertname": "SloDemoAvailabilityBudgetBurn", "severity": "page", "sloth_slo": "requests-availability"},
            "annotations": {"summary": "too many errors"},
            "startsAt": "2026-12-14T08:00:00Z",
            "endsAt": "0001-01-01T00:00:00Z",
        },
        {
            "status": "resolved",
            "labels": {"alertname": "NaiveErrorRateHigh", "severity": "page"},
            "startsAt": "2026-12-14T07:50:00Z",
            "endsAt": "2026-12-14T07:58:00Z",
        },
    ],
}


class AlertLinesTest(unittest.TestCase):
    def test_one_line_per_alert_with_its_own_status(self):
        lines = [json.loads(line) for line in alert_lines("page", json.dumps(NOTIFICATION).encode(), "T")]
        self.assertEqual([(a["alertname"], a["status"]) for a in lines],
                         [("SloDemoAvailabilityBudgetBurn", "firing"), ("NaiveErrorRateHigh", "resolved")])
        first = lines[0]
        self.assertEqual(first["receiver"], "page")
        self.assertEqual(first["received"], "T")
        self.assertEqual(first["severity"], "page")
        self.assertEqual(first["labels"]["sloth_slo"], "requests-availability")
        self.assertEqual(lines[1]["endsAt"], "2026-12-14T07:58:00Z")

    def test_refuses_what_is_not_a_notification(self):
        for body in (b"not json", b"[]", b"{}", b'{"alerts": []}', b'{"alerts": [{"status": "firing"}]}', b"\xff"):
            with self.subTest(body=body), self.assertRaises(BadNotification):
                alert_lines("page", body, "T")


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def post(self, path, body):
        request = urllib.request.Request(self.url + path, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    def test_logs_a_notification_and_answers_200(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = self.post("/ticket", json.dumps(NOTIFICATION).encode())
        self.assertEqual(status, 200)
        logged = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(logged), 2)
        self.assertTrue(all(a["receiver"] == "ticket" for a in logged))

    def test_refuses_bad_paths_and_bodies(self):
        with self.assertLogs("slo_demo.alertlog", level="WARNING"):
            self.assertEqual(self.post("/page", b"{}"), 400)
        self.assertEqual(self.post("/", b"{}"), 404)
        self.assertEqual(self.post("/page/extra", b"{}"), 404)

    def test_health(self):
        with urllib.request.urlopen(self.url + "/healthz", timeout=5) as response:
            self.assertEqual(response.read(), b"ok\n")


if __name__ == "__main__":
    unittest.main()
