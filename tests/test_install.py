from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from harness_kit.install import apply_install_plan, build_install_plan


def initialize_git(root: Path) -> None:
    result = subprocess.run(
        ["git", "init", "-q", "-b", "main"],
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)


class InstallerTest(unittest.TestCase):
    def test_init_preserves_existing_guidance_and_hooks_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            (root / "AGENTS.md").write_text("# Existing rules\n\n- Keep this rule.\n", encoding="utf-8")
            (root / ".codex").mkdir()
            (root / ".codex" / "hooks.json").write_text(
                json.dumps(
                    {
                        "custom": "preserved",
                        "hooks": {
                            "SessionStart": [
                                {
                                    "hooks": [
                                        {"type": "command", "command": "echo existing"}
                                    ]
                                }
                            ]
                        },
                    }
                ),
                encoding="utf-8",
            )
            (root / "package.json").write_text(
                json.dumps({"scripts": {"lint": "eslint .", "test": "vitest run"}}),
                encoding="utf-8",
            )

            plan = build_install_plan(root)
            self.assertTrue(plan.ok, plan.conflicts)
            apply_install_plan(plan)

            agents = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("Keep this rule", agents)
            self.assertEqual(agents.count("<!-- harness-kit:start -->"), 1)
            codex = json.loads((root / ".codex" / "hooks.json").read_text(encoding="utf-8"))
            self.assertEqual(codex["custom"], "preserved")
            self.assertIn("SessionStart", codex["hooks"])
            self.assertIn("PostToolUse", codex["hooks"])
            config = json.loads((root / ".harness" / "config.json").read_text(encoding="utf-8"))
            self.assertIn("npm run lint", [item["run"] for item in config["checks"]["fast"]])
            manifest = json.loads((root / ".harness" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["git_hooks_path"], ".githooks")
            self.assertEqual(
                subprocess.run(
                    ["git", "config", "--get", "core.hooksPath"],
                    cwd=root,
                    text=True,
                    stdout=subprocess.PIPE,
                    check=True,
                ).stdout.strip(),
                ".githooks",
            )
            self.assertTrue((root / ".githooks" / "pre-commit").stat().st_mode & 0o111)

            second_plan = build_install_plan(root)
            self.assertTrue(second_plan.ok, second_plan.conflicts)
            self.assertEqual(second_plan.changes, [])
            self.assertIsNone(second_plan.configure_hooks_path)

    def test_dry_run_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            plan = build_install_plan(root)

            apply_install_plan(plan, dry_run=True)

            self.assertFalse((root / ".harness").exists())
            result = subprocess.run(
                ["git", "config", "--get", "core.hooksPath"],
                cwd=root,
                stdout=subprocess.PIPE,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)

    def test_invalid_existing_json_stops_before_any_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            (root / ".codex").mkdir()
            (root / ".codex" / "hooks.json").write_text("{broken", encoding="utf-8")

            plan = build_install_plan(root)

            self.assertFalse(plan.ok)
            with self.assertRaises(ValueError):
                apply_install_plan(plan)
            self.assertFalse((root / ".harness").exists())
            self.assertEqual((root / ".codex" / "hooks.json").read_text(encoding="utf-8"), "{broken")

    def test_codex_only_does_not_create_claude_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)

            plan = build_install_plan(root, platforms=("codex",), install_git_hook=False)
            apply_install_plan(plan)

            self.assertTrue((root / ".codex" / "hooks.json").exists())
            self.assertFalse((root / ".claude").exists())
            self.assertFalse((root / "CLAUDE.md").exists())
            manifest = json.loads((root / ".harness" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["platforms"], ["codex"])

    def test_unknown_runtime_is_reported_as_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            (root / ".harness").mkdir()
            (root / ".harness" / "harness.py").write_text("print('mine')\n", encoding="utf-8")

            plan = build_install_plan(root)

            self.assertFalse(plan.ok)
            self.assertTrue(any("未知の既存ファイル" in conflict for conflict in plan.conflicts))

    def test_existing_tracked_git_hook_path_is_used_and_protected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            subprocess.run(
                ["git", "config", "core.hooksPath", "tools/git-hooks"],
                cwd=root,
                check=True,
            )

            plan = build_install_plan(root)
            self.assertTrue(plan.ok, plan.conflicts)
            apply_install_plan(plan)

            config = json.loads((root / ".harness" / "config.json").read_text(encoding="utf-8"))
            manifest = json.loads((root / ".harness" / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("tools/git-hooks/pre-commit", config["policy"]["protected_paths"])
            self.assertNotIn(".githooks/pre-commit", config["policy"]["protected_paths"])
            self.assertEqual(manifest["git_hooks_path"], "tools/git-hooks")
            self.assertTrue((root / "tools" / "git-hooks" / "pre-commit").exists())

    def test_existing_config_is_the_source_of_truth_for_e2e_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            first_plan = build_install_plan(root, install_git_hook=False)
            apply_install_plan(first_plan)
            config_path = root / ".harness" / "config.json"
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["checks"]["full"] = [
                {"name": "behavior", "run": "true", "kind": "e2e"}
            ]
            config_path.write_text(json.dumps(config), encoding="utf-8")

            second_plan = build_install_plan(root, install_git_hook=False)

            self.assertFalse(any("E2E チェックは未検出" in warning for warning in second_plan.warnings))
            self.assertFalse(any("full チェックを検出できません" in warning for warning in second_plan.warnings))

    def test_existing_claude_pointer_is_not_duplicated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            (root / "CLAUDE.md").write_text("# Claude\n\n@AGENTS.md\n", encoding="utf-8")

            plan = build_install_plan(root, install_git_hook=False)
            apply_install_plan(plan)

            self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8").count("@AGENTS.md"), 1)

    def test_init_upgrades_managed_hooks_and_preserves_neighboring_handlers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            first_plan = build_install_plan(root, platforms=("codex",), install_git_hook=False)
            apply_install_plan(first_plan)

            hooks_path = root / ".codex" / "hooks.json"
            hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
            pre_tool_group = hooks["hooks"]["PreToolUse"][0]
            pre_tool_group["matcher"] = "NeverMatches"
            pre_tool_group["hooks"][0]["timeout"] = 1
            pre_tool_group["hooks"].append({"type": "command", "command": "echo keep-me"})
            hooks_path.write_text(json.dumps(hooks), encoding="utf-8")

            second_plan = build_install_plan(root, platforms=("codex",), install_git_hook=False)
            self.assertTrue(second_plan.ok, second_plan.conflicts)
            apply_install_plan(second_plan)

            upgraded = json.loads(hooks_path.read_text(encoding="utf-8"))
            pre_tool_groups = upgraded["hooks"]["PreToolUse"]
            self.assertTrue(any(group.get("matcher") == "Bash|apply_patch|Edit|Write" for group in pre_tool_groups))
            commands = [
                handler.get("command")
                for group in pre_tool_groups
                for handler in group.get("hooks", [])
                if isinstance(handler, dict)
            ]
            self.assertIn("echo keep-me", commands)
            policy_handlers = [command for command in commands if command and " hook policy" in command]
            self.assertEqual(len(policy_handlers), 1)
            managed_group = next(group for group in pre_tool_groups if group.get("matcher") == "Bash|apply_patch|Edit|Write")
            self.assertEqual(managed_group["hooks"][0]["timeout"], 30)

    def test_unrelated_existing_schema_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            (root / ".harness").mkdir()
            (root / ".harness" / "config.schema.json").write_text(
                json.dumps({"title": "Someone else's schema"}),
                encoding="utf-8",
            )

            plan = build_install_plan(root)

            self.assertFalse(plan.ok)
            self.assertTrue(any("config.schema.json" in conflict for conflict in plan.conflicts))

    def test_symlinked_claude_file_to_agents_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_git(root)
            (root / "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
            (root / "CLAUDE.md").symlink_to("AGENTS.md")

            plan = build_install_plan(root, install_git_hook=False)
            apply_install_plan(plan)

            self.assertTrue((root / "CLAUDE.md").is_symlink())
            self.assertIn("harness-kit:start", (root / "AGENTS.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
