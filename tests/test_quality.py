"""Exercise the checks that run on contributions, independently of the installer."""
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
import xml.etree.ElementTree as ET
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

    def test_installer_without_version_metadata_is_rejected_before_signing_checks(self):
        verifier = ROOT / "installer/verify-signature.ps1"
        with tempfile.TemporaryDirectory() as folder:
            installer = Path(folder) / "ReadOnCue-Setup.exe"
            installer.write_bytes(b"not an executable")
            result = subprocess.run(
                ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(verifier),
                 "-Path", str(installer), "-Version", "1.0", "-Publisher", "Example"],
                capture_output=True, timeout=15, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"Unexpected installer name, product or version.", result.stderr)
            self.assertEqual(result.stdout, b"")

    def test_hidden_tests_have_bridges_and_ffmpeg(self):
        self.assertNotIn("continue-on-error", self.job)
        steps = self.job["steps"]
        for step in steps:
            self.assertNotIn("continue-on-error", step)
        # runner-tools sets PATH in the current PowerShell process only.
        script = next(s["run"] for s in steps if "tests/run_hidden.py" in s.get("run", ""))
        commands = [line.strip() for line in script.splitlines()]
        run = commands.index("python -B -m coverage run tests/run_hidden.py")
        self.assertIn("if ($env:GITHUB_EVENT_NAME -eq 'push') {", commands[:run])
        self.assertIn("$compiler = & ./installer/runner-tools.ps1", commands[:run])
        self.assertIn("./tests/test_build.ps1 -CompilerPath $compiler", commands[:run])
        self.assertIn("./installer/runner-tools.ps1 -FFmpegOnly", commands[:run])
        self.assertIn("./tests/test_build.ps1", commands[:run])
        self.assertEqual(run, len(commands) - 1)

    def test_build_coverage_distinguishes_hit_and_skipped_lines(self):
        self.check_build_coverage(package=False)

    def test_packaging_checks_the_unsigned_binary_and_records_the_verifier(self):
        self.check_build_coverage(package=True)

    def check_build_coverage(self, package):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("tests", "installer", "build", "browser"):
                (root / name).mkdir()
            script = root / "tests/test_build.ps1"
            script.write_bytes((ROOT / "tests/test_build.ps1").read_bytes())
            expected = "$Installer -and $CompilerPath -eq 'Test Compiler'" if package else "$TestsOnly"
            (root / "build.ps1").write_text(
                'param([switch]$TestsOnly, [switch]$Installer, [string]$CompilerPath)\n'
                f'if ({expected}) {{ return }}\nthrow "Wrong build mode"\n', encoding="utf-8")
            measured = ["installer/signature-policy.ps1"]
            if package:
                measured.append("installer/verify-signature.ps1")
                (root / "tests/test_upgrade.ps1").write_text(
                    "param([string]$CompilerPath)\nif ($CompilerPath -ne 'Test Compiler') { throw 'Wrong compiler' }\n"
                    "Set-Content -Path build/upgrade.txt -Value OK\n", encoding="utf-8")
            browser = ["browser/install.ps1", "browser/stage.ps1", "browser/extension-path.ps1"]
            for name in measured + browser:
                (root / name).write_text(
                    '$n = 1\nif ($n -eq 0) {\n    throw "Not executed"\n}\n', encoding="utf-8")
            signing = "test_signing.ps1" if package else "test_signature_policy.ps1"
            for suite, paths in [(signing, measured), ("test_browser_install.ps1", browser)]:
                (root / "tests" / suite).write_text(
                    "".join(f'& "$PSScriptRoot/../{name}"\n' for name in paths), encoding="utf-8")
            args = ["-CompilerPath", "Test Compiler"] if package else []
            subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script), *args],
                           cwd=root, check=True, timeout=20)
            self.assertEqual((root / "build/upgrade.txt").exists(), package)
            report = ET.parse(root / "build/powershell-coverage.xml")
            lines = {(file.get("path"), line.get("lineNumber")): line.get("covered")
                     for file in report.iter("file") for line in file.iter("lineToCover")}
            for file in ["build.ps1", *measured, *browser]:
                self.assertEqual(lines[file, "2"], "true")
                self.assertEqual(lines[file, "3"], "false")


class RuffChecks(unittest.TestCase):
    def test_check_runs_in_windows_job(self):
        source = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        steps = yaml.load(source, Loader=yaml.BaseLoader)["jobs"]["windows"]["steps"]
        self.assertIn("python -m ruff check .", [step.get("run") for step in steps])

    def test_directory_scan_checks_python_and_the_windowed_player(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
            (root / "src").mkdir()
            files = ("src/reader_hook.py", "src/reader_widget.pyw")
            for name in files:
                (root / name).write_text("play(missing)\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format=json", "."],
                cwd=root, capture_output=True, encoding="utf-8", check=False,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            flagged = {Path(item["filename"]).relative_to(root).as_posix() for item in json.loads(result.stdout)
                       if item["code"] == "F821"}
            self.assertEqual(flagged, set(files))


class SonarChecks(unittest.TestCase):
    def test_windows_coverage_uses_portable_paths_for_both_entry_points(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
            (root / "src").mkdir()
            (root / "src/reader_hook.py").write_text("value = 1\n", encoding="utf-8")
            (root / "src/reader_widget.pyw").write_text("value = 2\n", encoding="utf-8")
            (root / "tests").mkdir()
            (root / "tests/run_hidden.py").write_text(
                'import runpy\nrunpy.run_path("src/reader_widget.pyw")\nrunpy.run_path("src/reader_hook.py")\n',
                encoding="utf-8")
            for args in (["run", "tests/run_hidden.py"], ["xml"]):
                subprocess.run([sys.executable, "-B", "-m", "coverage", *args],
                               cwd=root, check=True, stdout=subprocess.PIPE)
            report = ET.parse(root / "build/coverage.xml")
            self.assertEqual({Path(s.text or ".") for s in report.findall("sources/source")}, {Path(".")})
            measured = {item.get("filename"): item.get("line-rate") for item in report.iter("class")}
            self.assertEqual(measured, {"src/reader_hook.py": "1", "src/reader_widget.pyw": "1"})

    def test_sonar_receives_only_the_current_windows_report(self):
        source = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        jobs = yaml.load(source, Loader=yaml.BaseLoader)["jobs"]
        runner, report, upload = jobs["windows"]["steps"][-3:]
        self.assertIn("coverage run tests/run_hidden.py", runner["run"])
        self.assertEqual(report["run"], "python -m coverage xml")
        self.assertEqual(upload["if"], jobs["sonar"]["if"])
        self.assertRegex(upload["uses"], r"^actions/upload-artifact@[a-f0-9]{40}$")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        self.assertEqual(upload["with"]["path"].splitlines(),
                         ["build/coverage.xml", "build/powershell-coverage.xml"])
        download = jobs["sonar"]["steps"][1]
        self.assertRegex(download["uses"], r"^actions/download-artifact@[a-f0-9]{40}$")
        self.assertEqual(download["with"], {"name": upload["with"]["name"], "path": "build"})
        settings = (ROOT / "sonar-project.properties").read_text(encoding="utf-8")
        self.assertIn("sonar.python.coverage.reportPaths=build/coverage.xml", settings.splitlines())
        self.assertIn("sonar.coverageReportPaths=build/powershell-coverage.xml", settings.splitlines())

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
        checkout, _, auth, scan = yaml.load(source, Loader=yaml.BaseLoader)["jobs"]["sonar"]["steps"]
        self.assertEqual(checkout["with"]["fetch-depth"], "0")
        self.assertEqual(checkout["with"]["persist-credentials"], "false")
        self.assertRegex(auth["uses"], r"^SonarSource/sonarqube-auth-action@[a-f0-9]{40}$")
        self.assertRegex(scan["uses"], r"^SonarSource/sonarqube-scan-action@[a-f0-9]{40}$")
        self.assertEqual(auth["id"], "auth")
        self.assertIn("-Dsonar.organization=${{ steps.auth.outputs.organization }}", scan["with"]["args"])
        self.assertIn("-Dsonar.projectKey=${{ steps.auth.outputs.project-key }}", scan["with"]["args"])
