import importlib
import json
import sys
import types
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

PACKAGE_PATH = Path(__file__).resolve().parents[1]

# Avoid executing the xbatctld service initialization.
package = types.ModuleType("xbatctld")
package.__path__ = [str(PACKAGE_PATH)]

mock_mongodb = types.ModuleType("shared.mongodb")
mock_mongodb.MongoDB = MagicMock()

mock_pipe = types.ModuleType("xbatctld.pipe")
mock_pipe.execute_on_host = MagicMock()

with patch.dict(
        sys.modules, {
            "xbatctld": package,
            "shared.mongodb": mock_mongodb,
            "xbatctld.pipe": mock_pipe,
        }):
    registration = importlib.import_module("xbatctld.registration")

    processing = importlib.import_module("xbatctld.processing")

    slurm_module = importlib.import_module("xbatctld.slurm")


class ProcessingTests(unittest.TestCase):

    def setUp(self):
        registered_at = (datetime.now(timezone.utc) - timedelta(minutes=5))

        self.benchmark = {
            "runNr": 1,
            "cli": True,
            "state": "running",
            "issuer": None,
            "name": None,
            "startTime": registered_at,
            "jobIds": [12345],
        }

        self.job = {
            "_id": "test-job-id",
            "jobId": 12345,
            "runNr": 1,
            "jobInfo": None,
            "userJobscriptFile": None,
        }

        self.job_info = {
            "jobId": 12345,
            "cluster": "testcluster",
            "userName": "demo",
            "name": "hostname",
            "jobState": ["COMPLETED"],
            "submitTime": (registered_at - timedelta(seconds=10)).isoformat(),
            "startTime": (registered_at - timedelta(seconds=5)).isoformat(),
            "endTime": (registered_at + timedelta(seconds=1)).isoformat(),
        }

        self.candidates = [(self.benchmark, {12345: self.job})]

        self.connector = MagicMock()

        self.connector.get_queue_jobs.return_value = {}

        self.connector.get_job_scontrol.return_value = None

        self.connector.get_jobs_sacct.return_value = {}

    def test_short_job_never_seen_in_squeue(self):
        self.connector.get_job_scontrol.return_value = (self.job_info)

        with (patch.object(registration,
                           "_load_candidates",
                           return_value=self.candidates),
              patch.object(registration, "process") as process_mock):
            registration._process_cycle(self.connector, {}, {})

        process_mock.assert_called_once_with(self.benchmark, {12345: self.job},
                                             {12345: (self.job_info, True)})

        self.connector.get_jobs_sacct.assert_not_called()

    def test_accounting_fallback(self):
        self.connector.get_jobs_sacct.return_value = {12345: [self.job_info]}

        retries = {}
        accounting_seen = {}

        with (patch.object(registration,
                           "_load_candidates",
                           return_value=self.candidates),
              patch.object(registration, "process") as process_mock):
            with patch.object(registration.time, "monotonic",
                              return_value=100):
                registration._process_cycle(self.connector, retries,
                                            accounting_seen)

            process_mock.assert_not_called()

            with patch.object(registration.time, "monotonic",
                              return_value=131):
                registration._process_cycle(self.connector, retries,
                                            accounting_seen)

            process_mock.assert_called_once()

    def test_failed_squeue_does_not_finalize_job(self):
        self.connector.get_queue_jobs.return_value = None

        with (patch.object(registration,
                           "_load_candidates",
                           return_value=self.candidates),
              patch.object(registration, "process") as process_mock):
            registration._process_cycle(self.connector, {}, {})

        process_mock.assert_not_called()

        self.connector.get_job_scontrol.assert_not_called()

        self.connector.get_jobs_sacct.assert_not_called()

    def test_missing_job_is_retried(self):
        retries = {}

        with (patch.object(registration,
                           "_load_candidates",
                           return_value=self.candidates),
              patch.object(registration, "process") as process_mock):
            registration._process_cycle(self.connector, retries, {})

        process_mock.assert_not_called()

        self.assertIn((1, 12345), retries)

    def test_running_job_does_not_use_accounting(self):
        running_info = {
            **self.job_info,
            "jobState": ["RUNNING"],
        }

        self.connector.get_queue_jobs.return_value = {12345: running_info}

        with (patch.object(registration,
                           "_load_candidates",
                           return_value=self.candidates),
              patch.object(registration, "process") as process_mock):
            registration._process_cycle(self.connector, {}, {})

        process_mock.assert_called_once_with(self.benchmark, {12345: self.job},
                                             {12345: (running_info, False)})

        self.connector.get_job_scontrol.assert_not_called()

        self.connector.get_jobs_sacct.assert_not_called()

    def test_incomplete_registration_is_skipped(self):
        mock_db = MagicMock()

        mock_db.getMany.side_effect = [
            [self.benchmark],
            [],
        ]

        with patch.object(registration, "db", mock_db):
            result = registration._load_candidates()

        self.assertEqual(result, [])

    def test_processing_preserves_node_information(self):
        mock_db = MagicMock()

        mock_db.updateOne.return_value = {"jobId": 12345}

        with patch.object(processing, "db", mock_db):
            result = processing._process_job(self.job, None, self.job_info,
                                             True, True)

        self.assertTrue(result)

        args = mock_db.updateOne.call_args.args

        self.assertEqual(args[0], "jobs")

        updates = args[2]["$set"]

        self.assertNotIn("nodes", updates)

        self.assertTrue(updates["processingFinalized"])

        mock_db.replaceOne.assert_not_called()

    def test_completed_benchmark_is_finalized(self):
        mock_db = MagicMock()

        mock_db.updateOne.return_value = {"runNr": 1}

        with patch.object(processing, "db", mock_db):
            processing.process(self.benchmark, {12345: self.job},
                               {12345: (self.job_info, True)})

        args = mock_db.updateOne.call_args.args

        self.assertEqual(args[0], "benchmarks")

        self.assertEqual(args[2]["$set"]["state"], "done")

    def test_incomplete_benchmark_is_not_finalized(self):
        benchmark = {
            **self.benchmark,
            "jobIds": [12345, 12346],
        }

        second_job = {
            **self.job,
            "_id": "second-job-id",
            "jobId": 12346,
        }

        with (patch.object(processing, "_process_job", return_value=True),
              patch.object(processing, "_update_cli_metadata"),
              patch.object(processing, "db") as mock_db):
            processing.process(benchmark, {
                12345: self.job,
                12346: second_job,
            }, {12345: (self.job_info, True)})

        mock_db.updateOne.assert_not_called()


class SlurmParserTests(unittest.TestCase):

    def test_squeue_versions(self):
        connector = object.__new__(slurm_module.SlurmConnector)

        for version in (22, 23, 24):
            with self.subTest(version=version):
                path = (PACKAGE_PATH / "testdata" /
                        f"squeue --json v{version}")

                data = json.loads(path.read_text())

                parsed = connector._parse_job(data["jobs"][0])

                self.assertIsInstance(parsed["jobId"], int)

                self.assertIsInstance(parsed["jobState"], list)

    def test_sacct_cancelled_job(self):
        output = ("12345|CANCELLED by 1000|hostname|demo|"
                  "2026-01-01T10:00:00|"
                  "2026-01-01T10:00:01|"
                  "2026-01-01T10:00:02|"
                  "test|node01|testcluster|xbat")

        result = (slurm_module.SlurmConnector._parse_sacct_jobs(
            output, [12345]))

        self.assertEqual(result[12345][0]["jobState"], ["CANCELLED"])

    def test_sacct_ignores_job_steps(self):
        output = ("12345.batch|COMPLETED|batch|demo|"
                  "2026-01-01T10:00:00|"
                  "2026-01-01T10:00:01|"
                  "2026-01-01T10:00:02|"
                  "test|node01|testcluster|xbat")

        result = (slurm_module.SlurmConnector._parse_sacct_jobs(
            output, [12345]))

        self.assertEqual(result, {})


if __name__ == "__main__":
    unittest.main()
