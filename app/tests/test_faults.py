import tempfile
import unittest
from pathlib import Path

from slo_demo.faults import FaultReader, Faults, parse_added_latency_ms, parse_error_rate, status_class


class ParseTest(unittest.TestCase):
    def test_error_rate_accepts_0_to_1(self):
        self.assertEqual(parse_error_rate("0"), 0.0)
        self.assertEqual(parse_error_rate(" 0.05\n"), 0.05)
        self.assertEqual(parse_error_rate("1"), 1.0)

    def test_error_rate_refuses_out_of_range_and_garbage(self):
        for text in ("-0.1", "1.01", "nan", "inf", "5%", ""):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_error_rate(text)

    def test_added_latency_accepts_whole_milliseconds_up_to_10_s(self):
        self.assertEqual(parse_added_latency_ms("0"), 0)
        self.assertEqual(parse_added_latency_ms("250\n"), 250)
        self.assertEqual(parse_added_latency_ms("10000"), 10000)

    def test_added_latency_refuses_out_of_range_and_fractions(self):
        for text in ("-1", "10001", "2.5", "fast"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_added_latency_ms(text)

    def test_status_class(self):
        self.assertEqual(status_class(200), "2xx")
        self.assertEqual(status_class(404), "4xx")
        self.assertEqual(status_class(500), "5xx")
        self.assertEqual(status_class(599), "5xx")
        self.assertEqual(status_class(600), "other")


class FaultReaderTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)
        self.reader = FaultReader(self.path)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, **files):
        for name, text in files.items():
            (self.path / name).write_text(text)

    def test_missing_files_mean_no_faults(self):
        self.assertEqual(self.reader.read(), Faults(0.0, 0))

    def test_reads_both_settings(self):
        self.write(error_rate="0.2", added_latency_ms="300")
        self.assertEqual(self.reader.read(), Faults(0.2, 300))

    def test_an_invalid_value_keeps_the_last_valid_one(self):
        self.write(error_rate="0.2", added_latency_ms="300")
        self.reader.read()
        self.write(error_rate="lots", added_latency_ms="50")
        with self.assertLogs("slo_demo.faults", level="WARNING"):
            self.assertEqual(self.reader.read(), Faults(0.2, 50))

    def test_undecodable_bytes_are_an_invalid_value_not_a_crash(self):
        self.write(error_rate="0.1")
        self.reader.read()
        (self.path / "error_rate").write_bytes(b"\xff\xfe")
        with self.assertLogs("slo_demo.faults", level="WARNING"):
            self.assertEqual(self.reader.read().error_rate, 0.1)

    def test_a_removed_file_goes_back_to_zero(self):
        self.write(error_rate="0.2")
        self.reader.read()
        (self.path / "error_rate").unlink()
        self.assertEqual(self.reader.read().error_rate, 0.0)


if __name__ == "__main__":
    unittest.main()
