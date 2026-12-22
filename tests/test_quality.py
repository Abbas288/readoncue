"""Exercise the checks that run on contributions, independently of the installer."""
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


class WindowsChecks(unittest.TestCase):
    def setUp(self):
        source = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        # Keep GitHub's "on" key and boolean spellings as strings.
        self.workflow = yaml.load(source, Loader=yaml.BaseLoader)
        self.job = self.workflow["jobs"]["windows"]

    def test_runs_for_changes_to_main(self):
        events = self.workflow["on"]
        for event in ("pull_request", "push"):
            self.assertIn("main", events[event]["branches"])
        self.assertNotIn("pull_request_target", events)
        self.assertTrue(self.job["runs-on"].startswith("windows-"))

    def test_contributions_run_without_release_credentials(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)
        self.assertNotIn("secrets.", str(self.job))
        checkout = next(s for s in self.job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
        self.assertEqual(checkout["with"]["persist-credentials"], "false")

    def test_hidden_tests_have_bridges_and_ffmpeg(self):
        self.assertNotIn("continue-on-error", self.job)
        steps = self.job["steps"]
        for step in steps:
            self.assertNotIn("continue-on-error", step)
        # runner-tools sets PATH in the current PowerShell process only.
        script = next(s["run"] for s in steps if "tests/run_hidden.py" in s.get("run", ""))
        commands = [line.strip() for line in script.splitlines()]
        run = commands.index("python -B tests/run_hidden.py")
        self.assertIn("./installer/runner-tools.ps1 -FFmpegOnly", commands[:run])
        self.assertIn("./build.ps1 -TestsOnly", commands[:run])
        self.assertEqual(run, len(commands) - 1)


class RuffChecks(unittest.TestCase):
    def test_check_runs_in_windows_job(self):
        source = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        steps = yaml.load(source, Loader=yaml.BaseLoader)["jobs"]["windows"]["steps"]
        self.assertIn("python -m ruff check .", [step.get("run") for step in steps])

    def test_directory_scan_checks_python_and_the_windowed_player(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "ruff.toml").write_bytes((ROOT / "ruff.toml").read_bytes())
            files = ("reader_hook.py", "reader_widget.pyw")
            for name in files:
                (root / name).write_text("play(missing)\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format=json", "."],
                cwd=root, capture_output=True, encoding="utf-8", check=False,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            flagged = {Path(item["filename"]).name for item in json.loads(result.stdout)
                       if item["code"] == "F821"}
            self.assertEqual(flagged, set(files))


class SonarChecks(unittest.TestCase):
    def test_codex_requests_read_access_only(self):
        config = tomllib.loads((ROOT / "tools/sonarqube.toml").read_text(encoding="utf-8"))
        server = config["mcp_servers"]["sonarqube"]
        self.assertEqual(server["url"], "https://api.sonarcloud.io/mcp")
        self.assertEqual(server["scopes"], ["mcp:tools:read"])
        self.assertNotIn("bearer_token_env_var", server)
        self.assertNotIn("http_headers", server)

    def test_scan_includes_windowed_player_and_separates_tests(self):
        source = (ROOT / "sonar-project.properties").read_text(encoding="utf-8")
        settings = dict(line.split("=", 1) for line in source.splitlines()
                        if line and not line.startswith("#"))
        self.assertEqual(settings["sonar.sources"], ".")
        self.assertEqual(settings["sonar.tests"], "tests")
        self.assertEqual(settings["sonar.python.version"], "3.13")
        self.assertIn("tests/**", settings["sonar.exclusions"].split(","))
        self.assertEqual(set(settings["sonar.python.file.suffixes"].split(",")), {"py", "pyw"})

    def test_only_the_main_branch_scan_can_request_an_identity_token(self):
        source = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        job = yaml.load(source, Loader=yaml.BaseLoader)["jobs"]["sonar"]
        self.assertIn("github.event_name == 'push'", job["if"])
        self.assertIn("github.ref == 'refs/heads/main'", job["if"])
        self.assertIn("vars.SONAR_ENABLED == 'true'", job["if"])
        self.assertNotIn("||", job["if"])
        self.assertEqual(job["needs"], "windows")
        self.assertEqual(job["permissions"], {"contents": "read", "id-token": "write"})
        self.assertNotIn("secrets.", source)

    def test_scan_uses_the_project_bound_to_the_repository(self):
        source = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        checkout, auth, scan = yaml.load(source, Loader=yaml.BaseLoader)["jobs"]["sonar"]["steps"]
        self.assertEqual(checkout["with"]["fetch-depth"], "0")
        self.assertEqual(checkout["with"]["persist-credentials"], "false")
        self.assertRegex(auth["uses"], r"^SonarSource/sonarqube-auth-action@[a-f0-9]{40}$")
        self.assertRegex(scan["uses"], r"^SonarSource/sonarqube-scan-action@[a-f0-9]{40}$")
        self.assertEqual(auth["id"], "auth")
        self.assertIn("-Dsonar.organization=${{ steps.auth.outputs.organization }}", scan["with"]["args"])
        self.assertIn("-Dsonar.projectKey=${{ steps.auth.outputs.project-key }}", scan["with"]["args"])
