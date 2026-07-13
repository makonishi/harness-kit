from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_install import initialize_git


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
CLI = REPOSITORY_ROOT / "bin" / "harness-kit"


class CliEndToEndTest(unittest.TestCase):
    def test_cli_initializes_and_audits_a_sample_repository(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            initialize_git(target)
            (target / "package.json").write_text(
                json.dumps(
                    {
                        "name": "sample-app",
                        "scripts": {
                            "lint": "eslint .",
                            "test": "vitest run",
                            "test:e2e": "playwright test",
                        },
                    }
                ),
                encoding="utf-8",
            )

            initialized = subprocess.run(
                [str(CLI), "init", str(target)],
                cwd=REPOSITORY_ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            audited = subprocess.run(
                [str(CLI), "audit", "--json", str(target)],
                cwd=REPOSITORY_ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            repeated = subprocess.run(
                [str(CLI), "init", "--dry-run", str(target)],
                cwd=REPOSITORY_ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

            self.assertEqual(initialized.returncode, 0, initialized.stdout + initialized.stderr)
            self.assertEqual(audited.returncode, 0, audited.stdout + audited.stderr)
            report = json.loads(audited.stdout)
            self.assertEqual(report["summary"]["fail"], 0)
            self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
            self.assertIn("ファイル変更はありません", repeated.stdout)

    def test_recursive_mode_initializes_each_nested_repository(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            repositories = [workspace / "frontend", workspace / "server"]
            for index, repository in enumerate(repositories):
                repository.mkdir()
                initialize_git(repository)
                (repository / "package.json").write_text(
                    json.dumps(
                        {
                            "name": f"sample-{index}",
                            "scripts": {"lint": "eslint .", "test": "vitest run"},
                        }
                    ),
                    encoding="utf-8",
                )

            inspected = subprocess.run(
                [str(CLI), "inspect", "--recursive", "--json", str(workspace)],
                cwd=REPOSITORY_ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            initialized = subprocess.run(
                [str(CLI), "init", "--recursive", str(workspace)],
                cwd=REPOSITORY_ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            audited = subprocess.run(
                [str(CLI), "audit", "--recursive", "--json", str(workspace)],
                cwd=REPOSITORY_ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

            self.assertEqual(inspected.returncode, 0, inspected.stdout + inspected.stderr)
            self.assertEqual(len(json.loads(inspected.stdout)["repositories"]), 2)
            self.assertEqual(initialized.returncode, 0, initialized.stdout + initialized.stderr)
            self.assertIn("2 リポジトリ", initialized.stdout)
            self.assertFalse((workspace / ".harness").exists())
            self.assertTrue(all((repository / ".harness" / "config.json").exists() for repository in repositories))
            self.assertEqual(audited.returncode, 0, audited.stdout + audited.stderr)
            audit_report = json.loads(audited.stdout)
            self.assertEqual(len(audit_report["repositories"]), 2)
            self.assertEqual(audit_report["summary"]["fail"], 0)

    def test_recursive_mode_does_not_write_any_repository_when_a_plan_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            clean = workspace / "clean"
            conflicting = workspace / "conflicting"
            for repository in (clean, conflicting):
                repository.mkdir()
                initialize_git(repository)
            (conflicting / ".codex").mkdir()
            (conflicting / ".codex" / "hooks.json").write_text("{broken", encoding="utf-8")

            result = subprocess.run(
                [str(CLI), "init", "--recursive", str(workspace)],
                cwd=REPOSITORY_ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("既存ファイルは変更していません", result.stderr)
            self.assertFalse((clean / ".harness").exists())
            self.assertFalse((conflicting / ".harness").exists())

    def test_non_repository_workspace_suggests_recursive_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            repository = workspace / "app"
            repository.mkdir()
            initialize_git(repository)

            result = subprocess.run(
                [str(CLI), "inspect", str(workspace)],
                cwd=REPOSITORY_ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("--recursive", result.stderr)


if __name__ == "__main__":
    unittest.main()
