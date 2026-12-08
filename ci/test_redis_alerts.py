import unittest
from redis_alerts import Alerts, Sample


class AlertTests(unittest.TestCase):
    def test_age_needs_two_samples_and_clears(self):
        alerts = Alerts()
        self.assertIsNone(alerts.evaluate(0, Sample(1, 1, 30_000)))
        self.assertEqual(alerts.evaluate(10, Sample(1, 1, 40_000))["severity"], "warning")
        self.assertIsNone(alerts.evaluate(20, Sample(1, 1, 50_000)))
        self.assertEqual(alerts.evaluate(30, Sample(0, 0, 0))["severity"], "ok")

    def test_critical_age_is_immediate(self):
        self.assertEqual(Alerts().evaluate(0, Sample(0, 1, 120_000))["severity"], "critical")

    def test_sustained_counts_warn_and_escalate(self):
        for sample in (Sample(100, 0, 0), Sample(0, 100, 0)):
            alerts = Alerts()
            transitions = [(t, state["severity"]) for t in range(0, 121, 10)
                           if (state := alerts.evaluate(t, sample))]
            self.assertEqual(transitions, [(60, "warning"), (120, "critical")])

    def test_sample_gaps_do_not_credit_elapsed_time(self):
        alerts = Alerts()
        for t in (0, 10, 20, 90, 100):
            self.assertIsNone(alerts.evaluate(t, Sample(25, 0, 0)))

    def test_unknown_lag_is_not_zero(self):
        state = Alerts().evaluate(0, Sample(None, 0, 0))
        self.assertEqual(state["severity"], "telemetry_degraded")
        self.assertIsNone(state["lag"])

    def test_one_metric_cannot_inherit_another_metrics_hold_time(self):
        alerts = Alerts()
        for t in range(0, 60, 10):
            self.assertIsNone(alerts.evaluate(t, Sample(25, 0, 0)))
        self.assertIsNone(alerts.evaluate(60, Sample(0, 25, 0)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
