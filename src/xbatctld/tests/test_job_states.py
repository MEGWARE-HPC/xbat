import importlib.util
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path

MODULE_PATH = (Path(__file__).resolve().parents[1] / "job_states.py")

spec = importlib.util.spec_from_file_location("job_states_tested", MODULE_PATH)

job_states = importlib.util.module_from_spec(spec)

spec.loader.exec_module(job_states)


class JobStateTests(unittest.TestCase):

    def setUp(self):
        self.now = datetime.now(timezone.utc)

        self.registered_at = (self.now - timedelta(minutes=5))

        self.benchmark = {
            "runNr": 1,
            "cli": True,
            "issuer": None,
            "name": None,
            "startTime": self.registered_at,
            "jobIds": [12345],
        }

        self.job = {
            "jobId": 12345,
            "runNr": 1,
            "jobInfo": None,
        }

        self.job_info = {
            "jobId": 12345,
            "cluster": "testcluster",
            "userName": "demo",
            "name": "hostname",
            "jobState": ["COMPLETED"],
            "submitTime":
            (self.registered_at - timedelta(seconds=10)).isoformat(),
            "startTime":
            (self.registered_at - timedelta(seconds=5)).isoformat(),
            "endTime": (self.registered_at + timedelta(seconds=1)).isoformat(),
        }

    def test_completed(self):
        self.assertEqual(job_states.get_terminal_state(["COMPLETED"]), "done")

    def test_failed(self):
        self.assertEqual(job_states.get_terminal_state(["FAILED"]), "failed")

    def test_out_of_memory(self):
        self.assertEqual(job_states.get_terminal_state(["OUT_OF_MEMORY"]),
                         "failed")

    def test_node_failure(self):
        self.assertEqual(job_states.get_terminal_state(["NODE_FAIL"]),
                         "failed")

    def test_cancelled_by_user(self):
        self.assertEqual(job_states.normalize_job_states("CANCELLED by 1000"),
                         ["CANCELLED"])

    def test_completing_is_not_terminal(self):
        self.assertIsNone(
            job_states.get_terminal_state(["COMPLETED", "COMPLETING"]))

    def test_running_is_not_terminal(self):
        self.assertIsNone(job_states.get_terminal_state(["RUNNING"]))

    def test_requeued_is_not_terminal(self):
        self.assertIsNone(job_states.get_terminal_state(["REQUEUED"]))

    def test_preempted_requires_confirmation(self):
        self.assertIsNone(job_states.get_terminal_state(["PREEMPTED"]))

        self.assertEqual(
            job_states.get_terminal_state(["PREEMPTED"], allow_preempted=True),
            "failed")

    def test_unknown_state(self):
        self.assertIsNone(job_states.get_terminal_state(["UNKNOWN_STATE"]))

    def test_empty_state(self):
        self.assertIsNone(job_states.get_terminal_state([]))

    def test_empty_benchmark(self):
        self.assertIsNone(job_states.get_benchmark_state([]))

    def test_benchmark_state_priority(self):
        self.assertEqual(
            job_states.get_benchmark_state([
                ["COMPLETED"],
                ["TIMEOUT"],
                ["FAILED"],
            ]), "failed")

    def test_incomplete_benchmark(self):
        self.assertIsNone(
            job_states.get_benchmark_state([
                ["COMPLETED"],
                ["RUNNING"],
            ]))

    def test_missing_timestamp(self):
        self.assertIsNone(job_states.parse_job_time(None))

        self.assertIsNone(job_states.parse_job_time("Unknown"))

    def test_cli_job_identity(self):
        self.assertTrue(
            job_states.matches_registered_job(self.benchmark, self.job,
                                              self.job_info))

    def test_wrong_job_id(self):
        wrong_info = {
            **self.job_info,
            "jobId": 99999,
        }

        self.assertFalse(
            job_states.matches_registered_job(self.benchmark, self.job,
                                              wrong_info))

    def test_reused_job_id(self):
        wrong_info = {
            **self.job_info,
            "submitTime": self.now.isoformat(),
            "startTime": self.now.isoformat(),
        }

        self.assertFalse(
            job_states.matches_registered_job(self.benchmark, self.job,
                                              wrong_info))

    def test_accounting_record_selection(self):
        result = job_states.select_accounting_record(self.benchmark, self.job,
                                                     [self.job_info])

        self.assertEqual(result, self.job_info)

    def test_conflicting_accounting_records(self):
        conflicting_info = {
            **self.job_info,
            "jobState": ["FAILED"],
        }

        result = job_states.select_accounting_record(
            self.benchmark, self.job, [self.job_info, conflicting_info])

        self.assertIsNone(result)

    def test_newer_unrelated_accounting_record(self):
        newer_info = {
            **self.job_info,
            "submitTime": self.now.isoformat(),
            "startTime": self.now.isoformat(),
        }

        result = job_states.select_accounting_record(
            self.benchmark, self.job, [self.job_info, newer_info])

        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
