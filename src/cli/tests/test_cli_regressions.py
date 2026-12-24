"""CLI and API regression coverage without a live XBAT or Slurm instance."""

import contextlib
import csv
import importlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import matplotlib

matplotlib.use("Agg")

import requests
from keyring.errors import KeyringError
from matplotlib import pyplot as plt
from typer.testing import CliRunner

from xbat import plot
from xbat.api import (
    MAX_IDS_PER_REQUEST,
    AccessTokenError,
    Api,
    ApiClient,
    BenchmarkRun,
    InsufficientPermissionsError,
    Job,
    MeasurementGroup,
    MeasurementLevel,
)
from xbat.api.downloads import write_download
import xbat.api as api_module

# The CLI entry point only exports ``app``. Runtime objects such as Api,
# Connection and the callback ``main`` live in xbat.app.
app_module = importlib.import_module("xbat.app")
jobs_module = importlib.import_module("xbat.commands.jobs")
cli_module = importlib.import_module("xbat.cli")
cli_app = cli_module.app


def make_response(data=None, *, status=200, headers=None, chunks=()):
    """Build a requests.Response-compatible mock, including context manager support."""
    result = MagicMock(spec=requests.Response)
    result.status_code = status
    result.headers = dict(headers or {})
    result.json.return_value = data
    result.iter_content.return_value = iter(chunks)
    result.__enter__.return_value = result
    result.__exit__.return_value = False

    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(
            f"HTTP {status}",
            response=result,
        )

    return result


class ApiPublicApiTests(unittest.TestCase):

    def test_max_ids_per_request_is_publicly_exported(self):
        self.assertEqual(MAX_IDS_PER_REQUEST, 100)
        self.assertIn("MAX_IDS_PER_REQUEST", api_module.__all__)


class ApiClientTests(unittest.TestCase):

    def test_request_uses_shared_session_headers_timeout_and_api_url(self):
        session = MagicMock(spec=requests.Session)
        session.request.return_value = make_response({})

        client = ApiClient(
            "https://xbat.example/",
            "v1",
            "explicit-token",
            session=session,
        )

        client.request(
            "GET",
            "/current_user",
            headers={"X-Trace-ID": "trace-1"},
        )

        args, kwargs = session.request.call_args
        self.assertEqual(args,
                         ("GET", "https://xbat.example/api/v1/current_user"))
        self.assertEqual(kwargs["headers"]["Authorization"],
                         "Bearer explicit-token")
        self.assertEqual(kwargs["headers"]["Accept"], "application/json")
        self.assertEqual(kwargs["headers"]["X-Trace-ID"], "trace-1")
        self.assertTrue(kwargs["verify"])
        self.assertEqual(kwargs["timeout"], (5, 30))

        # A caller-supplied Session remains caller-owned.
        client.close()
        session.close.assert_not_called()

    def test_request_can_target_base_url_without_authentication(self):
        session = MagicMock(spec=requests.Session)
        session.request.return_value = make_response({"access_token": "token"})

        client = ApiClient(
            "https://xbat.example",
            "v1",
            session=session,
        )

        client.request(
            "POST",
            "oauth/token",
            api=False,
            authenticated=False,
            data={"grant_type": "password"},
        )

        args, kwargs = session.request.call_args
        self.assertEqual(args, ("POST", "https://xbat.example/oauth/token"))
        self.assertNotIn("Authorization", kwargs["headers"])
        self.assertEqual(kwargs["headers"]["Accept"], "application/json")

    def test_owned_session_is_closed(self):
        with patch("xbat.api.client.requests.Session") as session_factory:
            session = session_factory.return_value
            client = ApiClient(
                "https://xbat.example",
                "v1",
                "token",
            )

            client.close()

            session.close.assert_called_once()

    def test_rejects_invalid_base_urls(self):
        invalid_urls = [
            "ftp://xbat.example",
            "https:///missing-host",
            "https://user:password@xbat.example",
            "https://xbat.example:99999",
            "https://xbat.example/api?version=v1",
            "https://xbat.example/api#fragment",
        ]

        for url in invalid_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                ApiClient(url, "v1", "token")

    def test_rejects_empty_api_version(self):
        with self.assertRaises(ValueError):
            ApiClient("https://xbat.example", "", "token")


class ApiTests(unittest.TestCase):

    def setUp(self):
        self.session = MagicMock(spec=requests.Session)
        self.api = Api(
            "test",
            "https://localhost:7000/",
            "v1",
            "explicit",
            session=self.session,
        )
        self.request = self.session.request

    def tearDown(self):
        self.api.close()

    def test_explicit_token_takes_precedence_over_environment(self):
        self.request.return_value = make_response({})

        with patch.dict(os.environ,
                        {"XBAT_ACCESS_TOKEN": "environment-token"}):
            self.api.validate_access_token()

        args, kwargs = self.request.call_args
        self.assertEqual(args,
                         ("GET", "https://localhost:7000/api/v1/current_user"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer explicit")
        self.assertTrue(kwargs["verify"])
        self.assertEqual(kwargs["timeout"], (5, 30))

    def test_environment_token_is_used_when_no_explicit_token_exists(self):
        api = Api(
            "test",
            "https://localhost:7000",
            "v1",
            session=self.session,
        )
        self.request.return_value = make_response({})

        with patch.dict(os.environ,
                        {"XBAT_ACCESS_TOKEN": "environment-token"}):
            api.validate_access_token()

        self.assertEqual(
            self.request.call_args.kwargs["headers"]["Authorization"],
            "Bearer environment-token",
        )

    def test_authorize_posts_credentials_and_stores_token(self):
        self.request.return_value = make_response(
            {"access_token": "new-token"})

        with patch("xbat.api.auth.keyring.set_password") as set_password:
            token = self.api.authorize("alice", "secret", True)

        self.assertEqual(token, "new-token")
        args, kwargs = self.request.call_args
        self.assertEqual(args, ("POST", "https://localhost:7000/oauth/token"))
        self.assertEqual(
            kwargs["headers"]["Content-Type"],
            "application/x-www-form-urlencoded",
        )
        self.assertEqual(kwargs["headers"]["Accept"], "application/json")
        self.assertEqual(
            kwargs["data"],
            {
                "grant_type": "password",
                "username": "alice",
                "password": "secret",
                "client_id": "alice",
            },
        )
        self.assertEqual(kwargs["timeout"], (5, 30))
        set_password.assert_called_once_with("xbat_cli", "test", "new-token")
        self.assertEqual(self.api.access_token, "new-token")

    def test_authorize_unauthorized_credentials_raise_access_token_error(self):
        self.request.return_value = make_response(status=401)

        with self.assertRaises(AccessTokenError) as raised:
            self.api.authorize("alice", "wrong-password", False)

        self.assertFalse(raised.exception.no_credentials)

    def test_authorize_rejects_malformed_token_response(self):
        self.request.return_value = make_response({"access_token": ""})

        with self.assertRaisesRegex(AccessTokenError, "valid access token"):
            self.api.authorize("alice", "secret", False)

    def test_authorize_keyring_failure_has_actionable_error(self):
        self.request.return_value = make_response(
            {"access_token": "new-token"})

        with (
                patch(
                    "xbat.api.auth.keyring.set_password",
                    side_effect=KeyringError("unavailable"),
                ),
                self.assertRaisesRegex(AccessTokenError, "keyring"),
        ):
            self.api.authorize("alice", "secret", True)

    def test_validate_access_token_maps_401(self):
        self.request.return_value = make_response(status=401)

        with self.assertRaisesRegex(AccessTokenError, "Access token invalid"):
            self.api.validate_access_token()

    def test_benchmark_runs_are_mapped_to_models(self):
        self.request.return_value = make_response({
            "data": [
                {
                    "runNr": 12,
                    "name": "nightly",
                    "issuer": "alice",
                    "configuration": {
                        "_id": "cfg-1",
                        "configuration": {
                            "configurationName": "CPU benchmark",
                        },
                    },
                    "state": "done",
                    "jobIds": [101, 102],
                },
                {
                    "runNr": 13,
                    "name": "without-config",
                    "issuer": "bob",
                    "configuration": None,
                    "state": "running",
                    "jobIds": None,
                },
            ]
        })

        runs = self.api.benchmark_runs

        self.assertIsInstance(runs[12], BenchmarkRun)
        self.assertEqual(runs[12].config_id, "cfg-1")
        self.assertEqual(runs[12].config_name, "CPU benchmark")
        self.assertEqual(runs[12].job_ids, [101, 102])
        self.assertIsNone(runs[13].config_id)
        self.assertEqual(runs[13].job_ids, [])

    def test_jobs_array_parameters_and_empty_input(self):
        self.assertEqual(self.api.get_jobs(run_ids=[]), [])
        self.request.assert_not_called()

        self.request.return_value = make_response({"data": []})
        self.assertEqual(self.api.get_jobs(run_ids=[10, 11]), [])

        args, kwargs = self.request.call_args
        self.assertEqual(args, ("GET", "https://localhost:7000/api/v1/jobs"))
        self.assertEqual(
            kwargs["params"],
            {
                "short": "true",
                "runNrs": [10, 11]
            },
        )

        prepared = requests.Request(
            "GET",
            "https://localhost/jobs",
            params=kwargs["params"],
        ).prepare()
        self.assertIn("runNrs=10&runNrs=11", prepared.url)

        with self.assertRaises(ValueError):
            self.api.get_jobs(run_ids=[10], job_ids=[20])

    def test_jobs_are_batched_at_maximum_ids_per_request(self):
        self.request.return_value = make_response({"data": []})

        self.assertEqual(self.api.get_jobs(job_ids=list(range(1, 202))), [])

        calls = self.request.call_args_list

        self.assertEqual(len(calls), 3)

        batches = [call.kwargs["params"]["jobIds"] for call in calls]

        self.assertEqual(
            batches,
            [
                list(range(1, 101)),
                list(range(101, 201)),
                [201],
            ],
        )

    def test_jobs_optional_fields_and_node_hash_completeness(self):
        self.request.return_value = make_response({
            "data": [
                {
                    "jobId": 10,
                    "runNr": 2,
                    "configuration": None,
                    "jobInfo": None,
                    "nodes": {
                        "n1": {
                            "hash": "a"
                        },
                        "n2": {}
                    },
                },
                {
                    "jobId": 11,
                    "runNr": 2,
                    "configuration": {
                        "jobscript": {
                            "variantName": "v1"
                        },
                    },
                    "jobInfo": {
                        "jobState": ["COMPLETED", None]
                    },
                    "nodes": {
                        "n1": {
                            "hash": "a"
                        },
                        "n2": {
                            "hash": "a"
                        },
                    },
                },
            ]
        })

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

    def test_roofline_batches_and_excludes_missing_placeholders(self):
        self.request.side_effect = [
            make_response({
                "data": {
                    "1": {
                        "valid": True
                    },
                    "2": {
                        "placeholder": True
                    },
                },
                "missing": [2],
            }),
            make_response({
                "data": {
                    "101": {
                        "valid": True
                    }
                },
                "missing": [],
            }),
        ]

        result = self.api.get_job_roofline(list(range(1, 102)))

        self.assertEqual(result, {
            "1": {
                "valid": True
            },
            "101": {
                "valid": True
            }
        })
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(
            self.request.call_args_list[0].kwargs["params"]["jobIds"],
            ",".join(map(str, range(1, 101))),
        )
        self.assertEqual(
            self.request.call_args_list[1].kwargs["params"]["jobIds"],
            "101",
        )

    def test_configuration_error_is_http_error_not_keyerror(self):
        self.request.return_value = make_response(
            {"error": "forbidden"},
            status=403,
        )

        with self.assertRaises(requests.HTTPError):
            _ = self.api.configurations

    def test_configurations_resolve_shared_projects(self):
        self.request.side_effect = [
            make_response({
                "data": [{
                    "_id": "cfg-1",
                    "configuration": {
                        "configurationName": "shared-config",
                        "sharedProjects": ["p1", "not-visible"],
                    },
                }]
            }),
            make_response({"data": [
                {
                    "_id": "p1",
                    "name": "Project One"
                },
            ]}),
        ]

        configurations = self.api.configurations
        config = configurations["cfg-1"]

        self.assertEqual(config.name, "shared-config")
        self.assertEqual(config.shared_project_ids, ["p1", "not-visible"])
        self.assertEqual(
            [(project.project_id, project.name)
             for project in config.shared_projects],
            [("p1", "Project One")],
        )
        self.assertEqual(self.request.call_count, 2)

    def test_export_forbidden_maps_to_permission_error(self):
        self.request.return_value = make_response(status=403)

        with (
                tempfile.TemporaryDirectory() as tmp,
                self.assertRaises(InsufficientPermissionsError),
        ):
            self.api.export_runs([1], Path(tmp) / "export.tgz")

    def test_export_no_content_maps_to_file_not_found(self):
        self.request.return_value = make_response(status=204)

        with (
                tempfile.TemporaryDirectory() as tmp,
                self.assertRaises(FileNotFoundError),
        ):
            self.api.export_runs([1], Path(tmp) / "export.tgz")

    def test_start_run_timeout_does_not_retry_submission(self):
        self.request.side_effect = requests.Timeout("request timed out")

        with self.assertRaisesRegex(RuntimeError, "do not|Check the web UI"):
            self.api.start_run("cfg-1", "benchmark")

        self.assertEqual(self.request.call_count, 1)

    def test_no_node_required_only_at_job_or_node_level(self):
        with self.assertRaisesRegex(ValueError, "node"):
            self.api.download_job_measurements(
                1,
                Path("x.json"),
                MeasurementGroup.cpu,
                "FLOPS",
                MeasurementLevel.core,
                None,
            )

        self.request.assert_not_called()

    def test_download_mime_type_and_response_context_manager(self):
        download_response = make_response(chunks=[b'{"traces":[]}'], )
        self.request.return_value = download_response

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "test.json"
            self.api.download_job_measurements(
                1,
                output,
                MeasurementGroup.cpu,
                "FLOPS",
                MeasurementLevel.node,
                None,
            )

            self.assertEqual(
                json.loads(output.read_text(encoding="utf-8")),
                {"traces": []},
            )

        self.assertEqual(
            self.request.call_args.kwargs["headers"]["Accept"],
            "application/json",
        )
        download_response.__enter__.assert_called_once()
        download_response.__exit__.assert_called_once()

    def test_public_download_preserves_existing_file_on_invalid_json(self):
        download_response = make_response(chunks=[b'{"incomplete":'])
        self.request.return_value = download_response

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            path.write_text("original", encoding="utf-8")

            with self.assertRaises(ValueError):
                self.api.download_job_measurements(
                    1,
                    path,
                    MeasurementGroup.cpu,
                    "FLOPS",
                    MeasurementLevel.job,
                    None,
                )

            self.assertEqual(path.read_text(encoding="utf-8"), "original")
            self.assertEqual(list(Path(tmp).iterdir()), [path])

        download_response.__exit__.assert_called_once()

    def test_export_interrupted_preserves_existing_archive(self):

        def broken_chunks():
            yield b"partial archive"
            raise requests.exceptions.ChunkedEncodingError("aborted")

        export_response = make_response(chunks=broken_chunks())
        self.request.return_value = export_response

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.tgz"
            path.write_bytes(b"old archive")

            with self.assertRaises(requests.exceptions.ChunkedEncodingError):
                self.api.export_runs([1], path)

            self.assertEqual(path.read_bytes(), b"old archive")
            self.assertEqual(list(Path(tmp).iterdir()), [path])

        export_response.__exit__.assert_called_once()

    def test_atomic_download_preserves_existing_file_on_invalid_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            path.write_text("original", encoding="utf-8")
            fake = make_response(chunks=[b'{"bad":'])

            with self.assertRaises(ValueError):
                write_download(fake, path, validate_json=True)

            self.assertEqual(path.read_text(encoding="utf-8"), "original")
            self.assertEqual(list(Path(tmp).iterdir()), [path])

    def test_short_content_length_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.csv"
            path.write_text("original", encoding="utf-8")
            fake = make_response(
                headers={"content-length": "100"},
                chunks=[b"too short"],
            )

            with self.assertRaises(requests.exceptions.ChunkedEncodingError):
                write_download(fake, path)

            self.assertEqual(path.read_text(encoding="utf-8"), "original")

    def test_encoded_content_length_is_not_decoded_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.csv"
            fake = make_response(
                headers={
                    "content-length": "10",
                    "content-encoding": "gzip",
                },
                chunks=[b"decoded payload larger than compressed bytes"],
            )

            write_download(fake, path)

            self.assertIn("decoded payload", path.read_text(encoding="utf-8"))

    def test_run_ids_are_batched_at_maximum_ids_per_request(self):
        self.request.return_value = make_response({"data": []})
        self.assertEqual(
            self.api.get_jobs(run_ids=list(range(1, 202))),
            [],
        )
        calls = self.request.call_args_list
        self.assertEqual(len(calls), 3)
        batches = [call.kwargs["params"]["runNrs"] for call in calls]
        self.assertEqual(
            batches,
            [
                list(range(1, 101)),
                list(range(101, 201)),
                [201],
            ],
        )

    def test_jobs_are_deduplicated_before_batching(self):
        job_ids = list(range(1, 101)) + [1]
        self.request.return_value = make_response({"data": []})
        self.assertEqual(self.api.get_jobs(job_ids=job_ids), [])
        calls = self.request.call_args_list
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0].kwargs["params"]["jobIds"],
            list(range(1, 101)),
        )


class CommandTests(unittest.TestCase):

    def setUp(self):
        self.runner = CliRunner()
        self.api = Mock()
        self.api.get_job_metrics.return_value = {
            "cpu": ["FLOPS"],
            "future": ["Something"],
        }
        self._reset_app_state()

    def tearDown(self):
        self._reset_app_state()

    @staticmethod
    def _reset_app_state():
        current_api = app_module.app._api
        app_module.app._api = None

        try:
            if current_api is not None:
                current_api.close()
        finally:
            if app_module.app.forward_ctx is not None:
                app_module.app.forward_ctx.close()
            app_module.app.forward_ctx = None

            if app_module.app.connection is not None:
                app_module.app.connection.close()
            app_module.app.connection = None

    def invoke(self, args):
        try:
            with patch.object(app_module, "Api", return_value=self.api):
                return self.runner.invoke(cli_app, args)
        finally:
            # CliRunner invokes the Click command directly and does not go
            # through App.__call__, so the test must perform CLI cleanup.
            self._reset_app_state()

    def test_pull_explicit_job_infers_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.invoke(
                ["pull", "-j", "42", "--json", "-m", "FLOPS", "-o", tmp])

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

    def test_ls_uses_benchmark_snapshot_and_handles_missing_job(self):
        self.api.benchmark_runs = {
            1: BenchmarkRun(1, "run", "alice", "id", "config", "done", [8])
        }
        self.api.get_jobs.return_value = []

        result = self.invoke(["ls", "-c", "CONFIG", "-j"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("unknown", result.output)
        self.api.get_jobs.assert_called_once()

    def test_log_writes_plain_text_without_rich_markup_interpretation(self):
        self.api.get_job_output.return_value = ("[red]raw[/red]\n", "stderr")

        result = self.invoke(["log", "1"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout, "[red]raw[/red]\n")
        self.assertEqual(result.stderr, "stderr")

    def test_slurm_submission_occurs_once_and_uses_targeted_lookup(self):
        self.api.get_jobs.return_value = [
            Job(42, "running", 7, None, set()),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job script.sh"
            path.touch()

            with (
                    patch.object(app_module.app,
                                 "check_command_exits",
                                 return_value=True),
                    patch.object(
                        app_module.app,
                        "exec_cmd",
                        return_value=(0, "42;cluster", ""),
                    ) as execute,
            ):
                result = self.invoke(["start", "job", str(path), "--ci"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout, "7\n")
        self.assertIn("42", result.stderr)
        execute.assert_called_once()
        self.assertEqual(self.api.get_jobs.call_args.kwargs["job_ids"], [42])

    def test_registration_retries_404_then_succeeds(self):
        missing = make_response(status=404)
        self.api.get_jobs.side_effect = [
            requests.HTTPError("not found", response=missing),
            [Job(42, "running", 7, None, set())],
        ]

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.sh"
            path.touch()

            with (
                    patch.object(app_module.app,
                                 "check_command_exits",
                                 return_value=True),
                    patch.object(
                        app_module.app,
                        "exec_cmd",
                        return_value=(0, "42", ""),
                    ) as execute,
                    patch.object(jobs_module.time, "sleep"),
            ):
                result = self.invoke(["start", "job", str(path), "--ci"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout, "7\n")
        execute.assert_called_once()
        self.assertEqual(self.api.get_jobs.call_count, 2)

    def test_registration_timeout_keeps_slurm_id_and_does_not_resubmit(self):
        self.api.get_jobs.side_effect = requests.Timeout("unreachable")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.sh"
            path.touch()

            with (
                    patch.object(app_module.app,
                                 "check_command_exits",
                                 return_value=True),
                    patch.object(
                        app_module.app,
                        "exec_cmd",
                        return_value=(0, "42", ""),
                    ) as execute,
                    patch.object(
                        jobs_module.time,
                        "monotonic",
                        side_effect=[0.0, 0.001, 0.02, 0.02],
                    ),
            ):
                result = self.invoke([
                    "start",
                    "job",
                    str(path),
                    "--ci",
                    "--registration-timeout",
                    "0.01",
                ])

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("42", result.stderr)
        execute.assert_called_once()
        self.assertEqual(self.api.get_jobs.call_count, 1)

    def test_config_ci_requires_id(self):
        result = self.invoke(["start", "config", "--ci"])

        self.assertEqual(result.exit_code, 1)
        self.assertIn("configuration ID", result.output)
        self.api.start_run.assert_not_called()

    def test_roofline_single_csv(self):
        self.api.get_jobs.return_value = [
            Job(1, "done", 2, None, {"a", "b"}),
        ]
        self.api.get_nodes.return_value = {
            "a": {
                "benchmarks": {
                    "peakflops": 1e9
                }
            },
            "b": {
                "benchmarks": {
                    "peakflops": 2e9,
                    "bandwidth_mem": 3e8
                }
            },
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
        self.assertEqual(
            [row["record_type"] for row in rows],
            ["node", "node", "job"],
        )
        self.assertEqual(rows[-1]["job_id"], "1")
        self.assertIsNone(rows[-1].get(None))

    def test_ssh_uses_configured_remote_and_local_endpoint(self):
        connection = MagicMock()
        connection.forward_local.return_value = contextlib.nullcontext()

        try:
            with (
                    patch.object(app_module,
                                 "Connection",
                                 return_value=connection),
                    patch.object(app_module, "Api", return_value=self.api) as
                    api_factory,
                    patch.object(app_module.sys, "argv", ["xbat"]),
            ):
                app_module.main(
                    Mock(invoked_subcommand="ls"),
                    ssh_forwarding_target="login-host",
                    ssh_forwarding_port=7702,
                    base_url="http://xbat-dev:7000",
                )

            connection.forward_local.assert_called_once_with(
                7702,
                remote_port=7000,
                remote_host="xbat-dev",
                local_host="127.0.0.1",
            )
            self.assertEqual(
                api_factory.call_args.args[1],
                "http://127.0.0.1:7702",
            )
            self.assertTrue(api_factory.call_args.kwargs["verify_ssl"])
        finally:
            self._reset_app_state()

    def test_plot_does_not_open_ssh_or_initialize_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / "trace.json"
            input_path.write_text(
                json.dumps({
                    "traces": [{
                        "jobId": 1,
                        "metric": "FLOPS",
                        "interval": 1,
                        "values": [1, 2],
                        "unit": "FLOPS",
                    }]
                }),
                encoding="utf-8",
            )
            output_path = Path(tmp) / "plot.png"

            try:
                with (
                        patch.object(app_module, "Connection") as connection,
                        patch.object(app_module, "Api") as api_factory,
                ):
                    result = self.runner.invoke(
                        cli_app,
                        [
                            "--ssh-forwarding-target",
                            "unused",
                            "plot",
                            "metric",
                            str(input_path),
                            "--output-path",
                            str(output_path),
                        ],
                    )

                    connection.assert_not_called()
                    api_factory.assert_not_called()
            finally:
                # CliRunner bypasses App.__call__, so clean up explicitly.
                self._reset_app_state()

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertTrue(output_path.is_file(), result.output)
            self.assertGreater(output_path.stat().st_size, 0)
            self.assertEqual(
                output_path.read_bytes()[:8],
                b"\x89PNG\r\n\x1a\n",
            )


class PlotTests(unittest.TestCase):

    def tearDown(self):
        plt.close("all")

    def test_metric_raw_values_and_external_axes(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"{index}.json" for index in range(2)]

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
                path.write_text(
                    json.dumps({"traces": [trace]}),
                    encoding="utf-8",
                )

            _fig, ax = plt.subplots()
            output = Path(tmp) / "plot.png"

            self.assertIs(plot.metric(paths, ax=ax, output_path=output), ax)
            self.assertEqual(
                [line.get_ydata()[0] for line in ax.lines],
                [1e6, 1e9],
            )
            self.assertEqual(ax.get_ylabel(), "Bandwidth [B/s]")
            self.assertTrue(output.is_file())

    def test_metric_rejects_mixed_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"{index}.json" for index in range(2)]

            for index, path in enumerate(paths):
                path.write_text(
                    json.dumps({
                        "traces": [{
                            "jobId": index,
                            "metric": "FLOPS",
                            "table": str(index),
                            "interval": 1,
                            "values": [1],
                            "unit": "FLOP/s",
                        }]
                    }),
                    encoding="utf-8",
                )

            with self.assertRaisesRegex(ValueError, "different metrics"):
                plot.metric(paths)

    def test_roofline_per_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roofline.json"
            path.write_text(
                json.dumps({
                    "node_benchmarks": {
                        "a": {
                            "peakflops": 1e12,
                            "bandwidth_mem": 1e11,
                        }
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
                }),
                encoding="utf-8",
            )

            ax = plot.roofline_model(path)
            point = ax.collections[0].get_offsets()[0]

            self.assertEqual(point[1], 100e9)
            self.assertIn("per node", ax.get_ylabel())

    def test_roofline_distinct_jobs_use_distinct_per_node_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roofline.json"
            path.write_text(
                json.dumps({
                    "node_benchmarks": {
                        "a": {
                            "peakflops": 4e12,
                            "bandwidth_mem": 1e11,
                        }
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
                }),
                encoding="utf-8",
            )

            ax = plot.roofline_model(path)

            self.assertEqual(
                [
                    float(collection.get_offsets()[0, 1])
                    for collection in ax.collections[:2]
                ],
                [100e9, 300e9],
            )
            self.assertIn("per node", ax.get_ylabel())

    def test_roofline_rejects_incomplete_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roofline.json"
            path.write_text(
                json.dumps({
                    "node_benchmarks": {
                        "a": {
                            "peakflops": 1e12,
                            "bandwidth_mem": 1e11,
                        }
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
                }),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "node hashes"):
                plot.roofline_model(path)


class AppLifecycleTests(unittest.TestCase):

    def test_app_closes_api_and_ssh_resources(self):
        app = app_module.App()

        api = Mock()
        forward_ctx = Mock()
        connection = Mock()

        app._api = api
        app.forward_ctx = forward_ctx
        app.connection = connection

        with patch.object(
                app_module.typer.Typer,
                "__call__",
                return_value="success",
        ):
            result = app()

        self.assertEqual(result, "success")

        api.close.assert_called_once()
        forward_ctx.close.assert_called_once()
        connection.close.assert_called_once()

        self.assertIsNone(app._api)
        self.assertIsNone(app.forward_ctx)
        self.assertIsNone(app.connection)

    def test_app_closes_resources_when_command_raises(self):
        app = app_module.App()

        api = Mock()
        forward_ctx = Mock()
        connection = Mock()

        app._api = api
        app.forward_ctx = forward_ctx
        app.connection = connection

        with (
                patch.object(
                    app_module.typer.Typer,
                    "__call__",
                    side_effect=RuntimeError("Command failed"),
                ),
                self.assertRaisesRegex(RuntimeError, "Command failed"),
        ):
            app()

        api.close.assert_called_once()
        forward_ctx.close.assert_called_once()
        connection.close.assert_called_once()

        self.assertIsNone(app._api)
        self.assertIsNone(app.forward_ctx)
        self.assertIsNone(app.connection)


if __name__ == "__main__":
    unittest.main()
