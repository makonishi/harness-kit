from __future__ import annotations

import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness_kit.install import apply_install_plan, build_install_plan
from tests.test_install import initialize_git


class RuntimeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        initialize_git(self.root)
        plan = build_install_plan(self.root, install_git_hook=False)
        if not plan.ok:
            raise AssertionError(plan.conflicts)
        apply_install_plan(plan)
        self.runtime = self.root / ".harness" / "harness.py"
        self.config_path = self.root / ".harness" / "config.json"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _config(self) -> dict[str, object]:
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def _write_config(self, value: dict[str, object]) -> None:
        self.config_path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _run(self, *args: str, stdin: dict[str, object] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(self.runtime), *args],
            cwd=self.root,
            input=json.dumps(stdin) if stdin is not None else None,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

    def test_full_check_runs_configured_command(self) -> None:
        config = self._config()
        command = f"{shlex.quote(sys.executable)} -c \"from pathlib import Path; Path('ran.txt').write_text('ok')\""
        config["checks"]["full"] = [
            {"name": "sentinel", "run": command, "when_changed": ["**/*"], "timeout_seconds": 30, "kind": "e2e"}
        ]
        self._write_config(config)

        result = self._run("check", "full")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "ran.txt").read_text(encoding="utf-8"), "ok")
        self.assertIn("full: passed", result.stdout)

    def test_pre_commit_cli_alias_runs_the_configured_stage(self) -> None:
        config = self._config()
        command = f"{shlex.quote(sys.executable)} -c \"from pathlib import Path; Path('pre-commit-ran.txt').write_text('ok')\""
        config["checks"]["pre_commit"] = [
            {
                "name": "pre-commit-sentinel",
                "run": command,
                "when_changed": ["*.txt"],
                "timeout_seconds": 30,
            }
        ]
        self._write_config(config)
        (self.root / "changed.txt").write_text("changed\n", encoding="utf-8")
        subprocess.run(["git", "add", "changed.txt"], cwd=self.root, check=True)

        result = self._run("check", "pre-commit")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "pre-commit-ran.txt").read_text(encoding="utf-8"), "ok")
        self.assertIn("pre_commit: passed", result.stdout)

    def test_policy_blocks_no_verify_with_structured_output(self) -> None:
        result = self._run(
            "hook",
            "policy",
            stdin={
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "git commit --no-verify -m bad"},
            },
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        specific = output["hookSpecificOutput"]
        self.assertEqual(specific["hookEventName"], "PreToolUse")
        self.assertEqual(specific["permissionDecision"], "deny")
        self.assertIn("WHY", specific["permissionDecisionReason"])
        self.assertIn("FIX", specific["permissionDecisionReason"])

        short_form = self._run(
            "hook",
            "policy",
            stdin={"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git commit -n -m bad"}},
        )
        self.assertEqual(json.loads(short_form.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

        hooks_path_mutation = self._run(
            "hook",
            "policy",
            stdin={
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "git config core.hooksPath /dev/null"},
            },
        )
        self.assertEqual(json.loads(hooks_path_mutation.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_policy_blocks_patch_to_protected_file(self) -> None:
        patch = "*** Begin Patch\n*** Update File: .codex/hooks.json\n@@\n-{}\n+{\\\"disabled\\\": true}\n*** End Patch"
        result = self._run(
            "hook",
            "policy",
            stdin={"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "tool_input": patch},
        )

        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_policy_fails_closed_when_config_is_invalid(self) -> None:
        self.config_path.write_text("{broken", encoding="utf-8")

        result = self._run(
            "hook",
            "policy",
            stdin={"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo safe"}},
        )

        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("invalid harness config", output["hookSpecificOutput"]["permissionDecisionReason"])

    def test_post_hook_returns_diagnostics_as_additional_context(self) -> None:
        config = self._config()
        config["checks"]["fast"] = [
            {"name": "always-fails", "run": f"{shlex.quote(sys.executable)} -c 'raise SystemExit(7)'", "when_changed": []}
        ]
        self._write_config(config)

        result = self._run("hook", "post", stdin={"hook_event_name": "PostToolUse"})

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        context = output["hookSpecificOutput"]["additionalContext"]
        self.assertIn("always-fails", context)
        self.assertIn("exited with status 7", context)

    def test_stop_hook_blocks_failure_and_avoids_recursive_loop(self) -> None:
        config = self._config()
        config["checks"]["stop"] = [
            {"name": "stop-fails", "run": f"{shlex.quote(sys.executable)} -c 'raise SystemExit(1)'", "when_changed": []}
        ]
        self._write_config(config)

        failed = self._run("hook", "stop", stdin={"hook_event_name": "Stop", "stop_hook_active": False})
        recursive = self._run("hook", "stop", stdin={"hook_event_name": "Stop", "stop_hook_active": True})

        self.assertEqual(json.loads(failed.stdout)["decision"], "block")
        self.assertEqual(recursive.stdout, "")
        self.assertEqual(recursive.returncode, 0)

    def test_doctor_accepts_a_complete_structure(self) -> None:
        config = self._config()
        config["checks"]["full"] = [
            {"name": "e2e", "run": "true", "when_changed": ["**/*"], "kind": "e2e"}
        ]
        self._write_config(config)

        result = self._run("doctor")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[OK]", result.stdout)

    def test_install_git_hook_restores_clone_local_configuration(self) -> None:
        plan = build_install_plan(self.root, install_git_hook=True)
        apply_install_plan(plan)
        subprocess.run(["git", "config", "--unset", "core.hooksPath"], cwd=self.root, check=True)

        result = self._run("install-git-hook")
        configured = subprocess.run(
            ["git", "config", "--get", "core.hooksPath"],
            cwd=self.root,
            text=True,
            stdout=subprocess.PIPE,
            check=True,
        ).stdout.strip()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(configured, ".githooks")


if __name__ == "__main__":
    unittest.main()
