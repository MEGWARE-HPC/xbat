"""CLI regression coverage without a live XBAT or Slurm instance."""

import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, PropertyMock, patch

import matplotlib

matplotlib.use("Agg")

import requests
from matplotlib import pyplot as plt
from typer.testing import CliRunner

from xbat import __main__ as cli
from xbat import plot
from xbat.api import (
    Api,
    BenchmarkRun,
    Job,
    MeasurementGroup,
    MeasurementLevel,
)
from xbat.api.downloads import write_download


def response(data=None, *, status=200):
    result = Mock(spec=requests.Response)
    result.status_code = status
    result.json.return_value = data
    result.headers = {}
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(
            f"HTTP {status}", response=result
        )
    return result


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.session = MagicMock(spec=requests.Session)
        self.api = Api(
            "test", "https://localhost:7000/", "v1", "explicit", session=self.session
        )
        self.request = self.session.request

    @patch("xbat.api.requests.get")
    def test_explicit_token_and_tls(self, get):
        get.return_value = response({})
        with patch.dict(os.environ, {"XBAT_ACCESS_TOKEN": "env"}):
            self.api.validate_access_token()
        self.assertEqual(
            get.call_args.kwargs["headers"]["Authorization"], "Bearer explicit"
        )
        self.assertTrue(get.call_args.kwargs["verify"])
        self.assertEqual(get.call_args.kwargs["timeout"], (5, 30))
        self.assertEqual(
            get.call_args.args[0], "https://localhost:7000/api/v1/current_user"
        )

    @patch("xbat.api.requests.get")
    def test_jobs_array_and_empty(self, get):
        self.assertEqual(self.api.get_jobs(run_ids=[]), [])
        get.assert_not_called()
        get.return_value = response({"data": []})
        self.assertEqual(self.api.get_jobs(run_ids=[10, 11]), [])
        self.assertEqual(
            get.call_args.kwargs["params"], {"short": "true", "runNrs": [10, 11]}
        )
        prepared = requests.Request(
            "GET", "https://localhost/jobs", params=get.call_args.kwargs["params"]
        ).prepare()
        self.assertIn("runNrs=10&runNrs=11", prepared.url)
        with self.assertRaises(ValueError):
            self.api.get_jobs(run_ids=[10], job_ids=[20])

    @patch("xbat.api.requests.get")
    def test_jobs_batching(self, get):
        get.return_value = response({"data": []})
        self.assertEqual(self.api.get_jobs(job_ids=list(range(1, 202))), [])
        self.assertEqual(get.call_count, 3)
        self.assertEqual(
            [len(c.kwargs["params"]["jobIds"]) for c in get.call_args_list],
            [100, 100, 1],
        )

    @patch("xbat.api.requests.get")
    def test_jobs_optional_fields_and_no_payload_logging(self, get):
        get.return_value = response(
            {
                "data": [
                    {
                        "jobId": 10,
                        "runNr": 2,
                        "configuration": None,
                        "jobInfo": None,
                        "nodes": {"n1": {"hash": "a"}, "n2": {}},
                    },
                    {
                        "jobId": 11,
                        "runNr": 2,
                        "configuration": {"jobscript": {"variantName": "v1"}},
                        "jobInfo": {"jobState": ["COMPLETED", None]},
                        "nodes": {"n1": {"hash": "a"}, "n2": {"hash": "a"}},
                    },
                ]
            }
        )
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            jobs = self.api.get_jobs(job_ids=[10, 11])
        self.assertEqual(stderr.getvalue(), "")
        self.assertIsNone(jobs[0].variant)
        self.assertEqual(jobs[0].state, "unknown")
        self.assertFalse(jobs[0].node_hashes_complete)
        self.assertEqual(jobs[1].variant, "v1")
        self.assertEqual(jobs[1].state, "completed")
        self.assertEqual(jobs[1].node_hashes, {"a"})
        self.assertTrue(jobs[1].node_hashes_complete)

    @patch("xbat.api.requests.get")
    def test_configuration_error_not_keyerror(self, get):
        get.return_value = response({"error": "forbidden"}, status=403)
        with self.assertRaises(requests.HTTPError):
            _ = self.api.configurations

    @patch("xbat.api.requests.get")
    def test_no_node_required_only_at_job_or_node_level(self, get):
        with self.assertRaisesRegex(ValueError, "node"):
            self.api.download_job_measurements(
                1,
                Path("x.json"),
                MeasurementGroup.cpu,
                "FLOPS",
                MeasurementLevel.core,
                None,
            )
        get.assert_not_called()

    @patch("xbat.api.requests.get")
    def test_download_mime_type_and_close(self, get):
        result = Mock()
        result.status_code = 200
        result.headers = {}
        result.iter_content.return_value = [b'{"traces":[]}']
        cm = get.return_value
        cm.__enter__.return_value = result
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "test.json"
            self.api.download_job_measurements(
                1, output, MeasurementGroup.cpu, "FLOPS", MeasurementLevel.node, None
            )
            self.assertEqual(json.loads(output.read_text()), {"traces": []})
        self.assertEqual(get.call_args.kwargs["headers"]["accept"], "application/json")
        cm.__exit__.assert_called_once()

    def test_atomic_download_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            path.write_text("original")
            fake = response()
            fake.iter_content.return_value = iter([b'{"bad":'])
            with self.assertRaises(ValueError):
                write_download(fake, path, validate_json=True)
            self.assertEqual(path.read_text(), "original")
            self.assertEqual(list(Path(tmp).iterdir()), [path])

    @patch("xbat.api.requests.get")
    def test_public_download_preserves_existing_file_on_invalid_json(self, get):
        result = Mock()
        result.status_code = 200
        result.headers = {}
        result.iter_content.return_value = [b'{"incomplete":']
        get.return_value.__enter__.return_value = result
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            path.write_text("original")
            with self.assertRaises(ValueError):
                self.api.download_job_measurements(
                    1, path, MeasurementGroup.cpu, "FLOPS", MeasurementLevel.job, None
                )
            self.assertEqual(path.read_text(), "original")
            self.assertEqual(list(Path(tmp).iterdir()), [path])
        get.return_value.__exit__.assert_called_once()

    @patch("xbat.api.requests.post")
    def test_export_interrupted_preserves_existing_archive(self, post):

        def broken_chunks():
            yield b"partial archive"
            raise requests.exceptions.ChunkedEncodingError("aborted")

        result = Mock()
        result.status_code = 200
        result.headers = {}
        result.iter_content.return_value = broken_chunks()
        post.return_value.__enter__.return_value = result
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.tgz"
            path.write_bytes(b"old archive")
            with self.assertRaises(requests.exceptions.ChunkedEncodingError):
                self.api.export_runs([1], path)
            self.assertEqual(path.read_bytes(), b"old archive")
            self.assertEqual(list(Path(tmp).iterdir()), [path])
        post.return_value.__exit__.assert_called_once()

    def test_short_content_length_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.csv"
            path.write_text("original")
            fake = response()
            fake.headers = {"content-length": "100"}
            fake.iter_content.return_value = [b"too short"]
            with self.assertRaises(requests.exceptions.ChunkedEncodingError):
                write_download(fake, path)
            self.assertEqual(path.read_text(), "original")

    def test_encoded_content_length_is_not_decoded_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.csv"
            fake = response()
            fake.headers = {"content-length": "10", "content-encoding": "gzip"}
            fake.iter_content.return_value = [
                b"decoded payload larger than compressed bytes"
            ]
            write_download(fake, path)
            self.assertIn("decoded payload", path.read_text())


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.api = Mock()
        self.api.get_job_metrics.return_value = {
            "cpu": ["FLOPS"],
            "future": ["Something"],
        }

    def invoke(self, args):
        with patch.object(cli, "Api", return_value=self.api):
            return self.runner.invoke(cli.app, args)

    def test_pull_explicit_job_infers_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.invoke(
                ["pull", "-j", "42", "--json", "-m", "FLOPS", "-o", tmp]
            )
            self.assertEqual(result.exit_code, 0, result.output)
            args = self.api.download_job_measurements.call_args.args
            self.assertEqual(args[0], 42)
            self.assertEqual(args[2], MeasurementGroup.cpu)
            self.assertIn("group-cpu", args[1].name)
            self.api.get_jobs.assert_not_called()

    def test_pull_explicit_job_missing_metric(self):
        result = self.invoke(["pull", "-j", "42", "--json"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("JSON requires", result.output)

    def test_pull_empty_runs(self):
        self.api.benchmark_runs = {}
        result = self.invoke(["pull"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("No finished benchmark", result.output)
        self.api.get_jobs.assert_not_called()

    def test_ls_snapshot_and_missing_job(self):
        self.api.benchmark_runs = {
            1: BenchmarkRun(1, "run", "alice", "id", "config", "done", [8])
        }
        self.api.get_jobs.return_value = []
        with patch.object(
            type(self.api), "configurations", new_callable=PropertyMock, create=True
        ) as configs:
            configs.side_effect = AssertionError("Configuration API must not be used")
            result = self.invoke(["ls", "-c", "CONFIG", "-j"])
            configs.assert_not_called()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("unknown", result.output)

    def test_log_plain_text(self):
        self.api.get_job_output.return_value = ("[red]raw[/red]\n", "stderr")
        result = self.invoke(["log", "1"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout, "[red]raw[/red]\n")
        self.assertEqual(result.stderr, "stderr")

    def test_slurm_submission_once_and_targeted_lookup(self):
        self.api.get_jobs.return_value = [Job(42, "running", 7, None, set())]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job script.sh"
            path.touch()
            with (
                patch.object(cli.app, "check_command_exits", return_value=True),
                patch.object(
                    cli.app, "exec_cmd", return_value=(0, "42;cluster", "")
                ) as execute,
            ):
                result = self.invoke(["start", "job", str(path), "--ci"])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(result.stdout, "7\n")
            self.assertIn("42", result.stderr)
            execute.assert_called_once()
            self.assertEqual(self.api.get_jobs.call_args.kwargs["job_ids"], [42])

    def test_registration_retries_404_then_succeeds(self):
        missing = response(status=404)
        self.api.get_jobs.side_effect = [
            requests.HTTPError("not found", response=missing),
            [Job(42, "running", 7, None, set())],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.sh"
            path.touch()
            with (
                patch.object(cli.app, "check_command_exits", return_value=True),
                patch.object(
                    cli.app, "exec_cmd", return_value=(0, "42", "")
                ) as execute,
                patch.object(cli.time, "sleep"),
            ):
                result = self.invoke(["start", "job", str(path), "--ci"])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(result.stdout, "7\n")
            execute.assert_called_once()
            self.assertEqual(self.api.get_jobs.call_count, 2)

    def test_registration_timeout_keeps_slurm_id(self):
        self.api.get_jobs.side_effect = requests.Timeout("unreachable")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.sh"
            path.touch()
            with (
                patch.object(cli.app, "check_command_exits", return_value=True),
                patch.object(
                    cli.app, "exec_cmd", return_value=(0, "42", "")
                ) as execute,
            ):
                result = self.invoke(
                    [
                        "start",
                        "job",
                        str(path),
                        "--ci",
                        "--registration-timeout",
                        "0.01",
                    ]
                )
            self.assertEqual(result.exit_code, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("42", result.stderr)
            execute.assert_called_once()

    def test_config_ci_requires_id(self):
        result = self.invoke(["start", "config", "--ci"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("configuration ID", result.output)
        self.api.start_run.assert_not_called()

    def test_roofline_single_csv(self):
        self.api.get_jobs.return_value = [Job(1, "done", 2, None, {"a", "b"})]
        self.api.get_nodes.return_value = {
            "a": {"benchmarks": {"peakflops": 1e9}},
            "b": {"benchmarks": {"peakflops": 2e9, "bandwidth_mem": 3e8}},
        }
        self.api.get_job_roofline.return_value = {
            "1": {
                "nodes": 2,
                "dp": {
                    "total": {
                        "performance": 2,
                        "performance_per_node": 1,
                        "operational_intensity": 2,
                    }
                },
            }
        }
        result = self.invoke(["roofline", "1"])
        self.assertEqual(result.exit_code, 0, result.output)
        rows = list(csv.DictReader(io.StringIO(result.stdout)))
        self.assertEqual([row["record_type"] for row in rows], ["node", "node", "job"])
        self.assertEqual(rows[-1]["job_id"], "1")
        self.assertIsNone(rows[-1].get(None))

    def test_ssh_uses_configured_remote_and_local_endpoint(self):
        conn = MagicMock()
        conn.forward_local.return_value = contextlib.nullcontext()
        try:
            with (
                patch.object(cli, "Connection", return_value=conn),
                patch.object(cli, "Api", return_value=self.api) as api_type,
            ):
                cli.main(
                    Mock(invoked_subcommand="ls"),
                    ssh_forwarding_target="login-host",
                    ssh_forwarding_port=7702,
                    base_url="http://xbat-dev:7000",
                )
            conn.forward_local.assert_called_once_with(
                7702, remote_port=7000, remote_host="xbat-dev", local_host="127.0.0.1"
            )
            self.assertEqual(api_type.call_args.args[1], "http://127.0.0.1:7702")
            self.assertTrue(api_type.call_args.kwargs["verify_ssl"])
        finally:
            if cli.app.forward_ctx:
                cli.app.forward_ctx.close()
            cli.app.forward_ctx = None
            cli.app.connection = None

    def test_plot_does_not_open_ssh(self):
        with tempfile.TemporaryDirectory() as tmp:
            inp = Path(tmp) / "trace.json"
            inp.write_text(
                json.dumps(
                    {
                        "traces": [
                            {
                                "jobId": 1,
                                "metric": "FLOPS",
                                "interval": 1,
                                "values": [1, 2],
                                "unit": "FLOPS",
                            }
                        ]
                    }
                )
            )
            out = Path(tmp) / "plot.png"
            with patch.object(cli, "Connection") as conn:
                result = self.invoke(
                    [
                        "--ssh-forwarding-target",
                        "unused",
                        "plot",
                        "metric",
                        str(inp),
                        "-o",
                        str(out),
                    ]
                )
                conn.assert_not_called()
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertTrue(out.is_file())


class PlotTests(unittest.TestCase):
    def tearDown(self):
        plt.close("all")

    def test_metric_raw_values_and_external_axes(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"{i}.json" for i in range(2)]
            for index, (path, scale) in enumerate(zip(paths, [1e6, 1e9])):
                trace = {
                    "jobId": index,
                    "metric": "Bandwidth",
                    "group": "memory",
                    "table": "mem_bw",
                    "level": "job",
                    "interval": 1,
                    "rawUnit": "B/s",
                    "unitScale": scale,
                    "values": [1],
                    "unit": "MB/s" if index == 0 else "GB/s",
                }
                if index == 0:
                    trace["rawValues"] = [scale]
                path.write_text(json.dumps({"traces": [trace]}))
            _fig, ax = plt.subplots()
            output = Path(tmp) / "plot.png"
            self.assertIs(plot.metric(paths, ax=ax, output_path=output), ax)
            self.assertEqual([line.get_ydata()[0] for line in ax.lines], [1e6, 1e9])
            self.assertEqual(ax.get_ylabel(), "Bandwidth [B/s]")
            self.assertTrue(output.is_file())

    def test_metric_rejects_mixed_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"{i}.json" for i in range(2)]
            for index, path in enumerate(paths):
                path.write_text(
                    json.dumps(
                        {
                            "traces": [
                                {
                                    "jobId": index,
                                    "metric": "FLOPS",
                                    "table": str(index),
                                    "interval": 1,
                                    "values": [1],
                                    "unit": "FLOP/s",
                                }
                            ]
                        }
                    )
                )
            with self.assertRaisesRegex(ValueError, "different metrics"):
                plot.metric(paths)

    def test_roofline_per_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roofline.json"
            path.write_text(
                json.dumps(
                    {
                        "node_benchmarks": {
                            "a": {"peakflops": 1e12, "bandwidth_mem": 1e11}
                        },
                        "jobs": {
                            "42": {
                                "node_hashes": ["a"],
                                "results": {
                                    "nodes": 4,
                                    "dp": {
                                        "total": {
                                            "operational_intensity": 2,
                                            "performance": 400,
                                            "performance_per_node": 100,
                                        }
                                    },
                                },
                            }
                        },
                    }
                )
            )
            ax = plot.roofline_model(path)
            point = ax.collections[0].get_offsets()[0]
            self.assertEqual(point[1], 100e9)
            self.assertIn("per node", ax.get_ylabel())

    def test_roofline_distinct_jobs_use_distinct_per_node_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roofline.json"
            path.write_text(
                json.dumps(
                    {
                        "node_benchmarks": {
                            "a": {"peakflops": 4e12, "bandwidth_mem": 1e11}
                        },
                        "jobs": {
                            "1": {
                                "node_hashes": ["a"],
                                "results": {
                                    "nodes": 4,
                                    "dp": {
                                        "total": {
                                            "operational_intensity": 2,
                                            "performance": 400,
                                            "performance_per_node": 100,
                                        }
                                    },
                                },
                            },
                            "2": {
                                "node_hashes": ["a"],
                                "results": {
                                    "nodes": 2,
                                    "dp": {
                                        "total": {
                                            "operational_intensity": 3,
                                            "performance": 600,
                                            "performance_per_node": 300,
                                        }
                                    },
                                },
                            },
                        },
                    }
                )
            )
            ax = plot.roofline_model(path)
            self.assertEqual(
                [float(c.get_offsets()[0, 1]) for c in ax.collections[:2]],
                [100e9, 300e9],
            )
            self.assertIn("per node", ax.get_ylabel())

    def test_roofline_rejects_incomplete_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roofline.json"
            path.write_text(
                json.dumps(
                    {
                        "node_benchmarks": {
                            "a": {"peakflops": 1e12, "bandwidth_mem": 1e11}
                        },
                        "jobs": {
                            "42": {
                                "node_hashes": ["a"],
                                "node_hashes_complete": False,
                                "results": {
                                    "dp": {
                                        "total": {
                                            "operational_intensity": 2,
                                            "performance": 400,
                                            "performance_per_node": 100,
                                        }
                                    }
                                },
                            }
                        },
                    }
                )
            )
            with self.assertRaisesRegex(ValueError, "node hashes"):
                plot.roofline_model(path)


if __name__ == "__main__":
    unittest.main()
