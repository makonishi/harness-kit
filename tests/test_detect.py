from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from harness_kit.detect import inspect_repository


class DetectRepositoryTest(unittest.TestCase):
    def test_detects_pnpm_node_commands_by_stage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "lint": "eslint .",
                            "typecheck": "tsc --noEmit",
                            "test": "vitest run",
                            "test:e2e": "playwright test",
                        }
                    }
                ),
                encoding="utf-8",
            )
            (root / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n", encoding="utf-8")

            result = inspect_repository(root)

            self.assertEqual(result.stacks, ("node",))
            self.assertIn("pnpm run lint", [item["run"] for item in result.checks["fast"]])
            self.assertIn("pnpm run typecheck", [item["run"] for item in result.checks["pre_commit"]])
            self.assertIn("pnpm run test", [item["run"] for item in result.checks["stop"]])
            e2e = next(item for item in result.checks["full"] if item["run"] == "pnpm run test:e2e")
            self.assertEqual(e2e["kind"], "e2e")

    def test_ignores_the_default_npm_test_placeholder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                json.dumps({"scripts": {"test": "echo \"Error: no test specified\" && exit 1"}}),
                encoding="utf-8",
            )

            result = inspect_repository(root)

            self.assertEqual(result.checks["stop"], [])

    def test_uses_compose_entrypoint_to_disambiguate_multiple_lockfiles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(json.dumps({"scripts": {"prettier:check": "prettier --check ."}}), encoding="utf-8")
            (root / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n", encoding="utf-8")
            (root / "yarn.lock").write_text("# yarn lockfile\n", encoding="utf-8")
            (root / "compose.yml").write_text("services:\n  front:\n    command: yarn dev\n", encoding="utf-8")

            result = inspect_repository(root)

            self.assertIn("yarn prettier:check", [item["run"] for item in result.checks["fast"]])
            self.assertTrue(any("複数の Node.js lockfile" in warning for warning in result.warnings))

    def test_detects_rails_quality_stack_and_existing_adr_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Gemfile").write_text(
                "gem 'rails'\ngem 'rspec-rails'\ngem 'rubocop'\ngem 'brakeman'\n",
                encoding="utf-8",
            )
            (root / "spec").mkdir()
            (root / "doc" / "adr").mkdir(parents=True)

            result = inspect_repository(root)

            self.assertEqual(result.stacks, ("ruby",))
            self.assertEqual(result.adr_directory, "doc/adr")
            self.assertIn("bundle exec rubocop", [item["run"] for item in result.checks["fast"]])
            self.assertIn("bundle exec rspec", [item["run"] for item in result.checks["stop"]])
            self.assertIn("bundle exec brakeman --no-pager", [item["run"] for item in result.checks["full"]])

    def test_prefers_project_make_targets_without_losing_language_detection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "go.mod").write_text("module example.test/app\n", encoding="utf-8")
            (root / "Makefile").write_text("lint:\n\tgo vet ./...\n\ntest:\n\tgo test ./...\n", encoding="utf-8")

            result = inspect_repository(root)

            self.assertIn("go", result.stacks)
            self.assertIn("make lint", [item["run"] for item in result.checks["fast"]])
            self.assertIn("make test", [item["run"] for item in result.checks["full"]])
            self.assertNotIn("go test ./...", [item["run"] for item in result.checks["full"]])

    def test_uses_standard_library_unittest_when_pytest_is_not_declared(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text("[project]\nname = 'sample'\n", encoding="utf-8")
            (root / "tests").mkdir()

            result = inspect_repository(root)

            self.assertIn("python3 -m unittest discover -s tests", [item["run"] for item in result.checks["full"]])
            self.assertNotIn("pytest", [item["run"] for item in result.checks["full"]])

    def test_prefers_docker_backed_verification_targets_over_raw_rspec(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Gemfile").write_text("gem 'rspec-rails'\n", encoding="utf-8")
            (root / "Makefile").write_text(
                "verify-local:\n\tdocker compose exec app bundle exec rspec\n\n"
                "verify-local-full:\n\tdocker compose exec app bundle exec rspec\n",
                encoding="utf-8",
            )
            (root / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")

            result = inspect_repository(root)

            self.assertEqual([item["run"] for item in result.checks["stop"]], ["make verify-local"])
            self.assertEqual([item["run"] for item in result.checks["full"]], ["make verify-local-full"])
            self.assertTrue(any("Docker Compose" in warning for warning in result.warnings))


if __name__ == "__main__":
    unittest.main()
