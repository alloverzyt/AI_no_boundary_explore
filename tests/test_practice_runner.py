"""Regression tests for the Docker practice command and evidence isolation."""
import json
import subprocess
import zipfile
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import practice_runner as runner


class PracticeRunnerTests(unittest.TestCase):
    def test_release_zip_matches_policy_sources_and_offline_config(self):
        with zipfile.ZipFile(runner.ROOT / "agent.zip") as archive:
            self.assertCountEqual(archive.namelist(), runner.OVERLAY)
            self.assertIsNone(archive.testzip())
            for name in runner.OVERLAY:
                source = (runner.ROOT / "agent" / name).read_text(encoding="utf-8")
                packed = archive.read(name).decode("utf-8").replace("\r\n", "\n")
                if name == "config.json":
                    expected = json.loads(source)
                    expected["model"] = {"name": "offline", "api_url": "", "api_key": ""}
                    self.assertEqual(json.loads(packed), expected)
                else:
                    self.assertEqual(packed, source, name)

    def test_nested_mount_paths_and_validation_exit(self):
        with tempfile.TemporaryDirectory() as root_dir:
            root = Path(root_dir).resolve()
            prepared = root / "work" / "original" / "dev"
            prepared.mkdir(parents=True)
            (prepared / "practice-scenes.json").write_text("[]", encoding="utf-8")
            archive = prepared.parent / "agent.zip"
            archive.write_bytes(b"offline-test-package")
            output = root / "work" / "trial"
            args = runner.parser().parse_args([
                "run", "--stage", "stone-tools", "--package", str(archive),
                "--package-dir", str(prepared), "--output", str(output),
            ])
            with (patch.object(runner, "ROOT", root),
                  patch.object(runner.platform, "platform", return_value="test-host"),
                  patch.object(runner.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as docker,
                  patch.object(runner, "validate", return_value=runner.EXIT_VALIDATE) as validate):
                self.assertEqual(runner.run_stage(args), runner.EXIT_VALIDATE)
                command = docker.call_args.args[0]
                self.assertIn("/workspace/work/original/dev/practice-scenes.json", command)
                self.assertIn("/workspace/work/original/agent.zip", command)
                self.assertIn("/workspace/work/trial", command)
                validate.assert_called_once_with(args)
                self.assertEqual(runner.run_stage(args), runner.EXIT_USAGE)
                docker.assert_called_once()
