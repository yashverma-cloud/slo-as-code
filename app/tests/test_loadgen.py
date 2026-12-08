import asyncio
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from slo_demo.loadgen import LoadGenerator, Window, parse_rate, percentile


class HelpersTest(unittest.TestCase):
    def test_parse_rate(self):
        self.assertEqual(parse_rate("20\n"), 20.0)
        self.assertEqual(parse_rate("0"), 0.0)
        for text in ("-1", "1001", "nan", "fast", ""):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_rate(text)

    def test_percentile_is_nearest_rank(self):
        values = [float(v) for v in range(1, 101)]  # 1..100
        self.assertEqual(percentile(values, 0.50), 50.0)
        self.assertEqual(percentile(values, 0.95), 95.0)
        self.assertEqual(percentile(values, 0.99), 99.0)
        self.assertEqual(percentile([7.0], 0.99), 7.0)
        self.assertIsNone(percentile([], 0.5))

    def test_window_report(self):
        window = Window()
        window.sent = 3
        window.add_response(200, 0.010)
        window.add_response(500, 0.002)
        window.failed = 1
        report = window.report(rate=20.0, in_flight=0)
        self.assertEqual(report["responses"], {"200": 1, "500": 1})
        self.assertEqual(report["p50_ms"], 2.0)
        self.assertEqual(report["max_ms"], 10.0)
        json.dumps(report)  # one JSON line per window


class LoadGeneratorTest(unittest.TestCase):
    """Runs the generator against a local server for about a second and counts what arrived."""

    def test_sends_at_the_set_rate_with_one_connection_per_request(self):
        async def scenario():
            connections = 0

            async def handle(reader, writer):
                nonlocal connections
                connections += 1
                await reader.readuntil(b"\r\n\r\n")
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                await writer.drain()
                writer.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            with tempfile.TemporaryDirectory() as tmp:
                rate_file = Path(tmp, "rate")
                rate_file.write_text("50")
                generator = LoadGenerator(f"http://127.0.0.1:{port}/work", rate_file, report_seconds=0.5,
                                          timeout_seconds=2, max_in_flight=100)
                out = StringIO()
                with redirect_stdout(out):
                    task = asyncio.create_task(generator.run())
                    await asyncio.sleep(1.2)
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            server.close()
            await server.wait_closed()
            return connections, [json.loads(line) for line in out.getvalue().splitlines()]

        connections, lines = asyncio.run(scenario())
        reports = [line for line in lines if "sent" in line]
        self.assertEqual(lines[0], {"event": "rate", "rate": 50.0, "previous": 0.0})
        self.assertEqual(len(reports), 2)
        sent = sum(r["sent"] for r in reports)
        self.assertGreaterEqual(sent, 45)  # 50 requests/s for the two reported half-second windows
        self.assertLessEqual(sent, 55)
        self.assertGreaterEqual(connections, sent - 2)  # each request its own connection
        self.assertEqual(sum(r["failed"] for r in reports), 0)


if __name__ == "__main__":
    unittest.main()
