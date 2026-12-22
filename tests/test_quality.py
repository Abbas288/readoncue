"""Exercise the checks that run on contributions, independently of the installer."""
from pathlib import Path
import unittest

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
