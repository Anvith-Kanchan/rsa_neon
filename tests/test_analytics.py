from __future__ import annotations

import unittest

from app.services.analytics_service import build_daily_forecast


class DailyForecastTests(unittest.TestCase):
    def test_insufficient_history_is_explicit(self) -> None:
        result = build_daily_forecast([{"request_count": 2}] * 7)
        self.assertEqual(result["status"], "insufficient_data")
        self.assertIn("Insufficient historical data", result["message"])

    def test_moving_average_and_interval_are_deterministic(self) -> None:
        result = build_daily_forecast([{"request_count": 1}] * 28, horizon_days=7)
        self.assertEqual(result["status"], "forecast")
        self.assertEqual(result["daily_expected"], 1.0)
        self.assertEqual(result["daily_interval_95"], [1.0, 1.0])
        self.assertEqual(result["horizon_expected"], 7.0)
        self.assertEqual(result["horizon_interval_95"], [7.0, 7.0])

    def test_forecast_never_reports_negative_demand(self) -> None:
        result = build_daily_forecast(
            [{"request_count": 0} for _ in range(27)] + [{"request_count": 10}],
            horizon_days=3,
        )
        self.assertEqual(result["status"], "forecast")
        self.assertGreaterEqual(result["daily_interval_95"][0], 0)
        self.assertGreaterEqual(result["horizon_interval_95"][0], 0)


if __name__ == "__main__":
    unittest.main()
