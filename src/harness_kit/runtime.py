# Managed by harness-kit. Source: src/harness_kit/runtime.py
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable


MANAGED_MARKER = "# Managed by harness-kit. Source: src/harness_kit/runtime.py"
HOOK_COMMAND_FRAGMENT = ".harness/harness.py"


def repository_root() -> Path:
    configured = os.environ.get("HARNESS_REPOSITORY_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    source = Path(__file__).resolve()
    if source.parent.name == ".harness":
        return source.parent.parent
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=Path.cwd(),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode == 0:
        candidate = Path(result.stdout.strip()).resolve()
        if (candidate / ".harness" / "config.json").exists():
            return candidate
    return source.parent.parent


def config_path(root: Path | None = None) -> Path:
    return (root or repository_root()) / ".harness" / "config.json"


def load_config(root: Path | None = None) -> dict[str, Any]:
    path = config_path(root)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"missing harness config: {path}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"invalid harness config: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"harness config must be a JSON object: {path}")
    return value


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def changed_files(root: Path, stage: str) -> list[str] | None:
    if stage in {"full", "stop"}:
        return None
    if stage == "pre_commit":
        return sorted(set(_lines(_git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMRD"))))

    values: set[str] = set()
    values.update(_lines(_git(root, "diff", "--name-only", "--diff-filter=ACMRD")))
    values.update(_lines(_git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMRD")))
    values.update(_lines(_git(root, "ls-files", "--others", "--exclude-standard")))
    return sorted(values)


def _matches(path: str, pattern: str) -> bool:
    normalized = path.replace(os.sep, "/")
    normalized_pattern = pattern.replace(os.sep, "/")
    if fnmatch.fnmatchcase(normalized, normalized_pattern):
        return True
    if normalized_pattern.startswith("**/"):
        return fnmatch.fnmatchcase(normalized, normalized_pattern[3:])
    return False


def _matching_files(files: list[str] | None, patterns: Iterable[str]) -> list[str] | None:
    if files is None:
        return None
    pattern_list = [str(pattern) for pattern in patterns]
    if not pattern_list:
        return files
    return [path for path in files if any(_matches(path, pattern) for pattern in pattern_list)]


def _safe_working_directory(root: Path, value: object) -> Path:
    candidate = (root / str(value or ".")).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise RuntimeError(f"check cwd escapes repository: {value}") from exc
    return candidate


def _diagnostic(name: str, command: str, detail: str, output: str = "") -> str:
    parts = [
        f"ERROR: harness check '{name}' failed",
        f"  WHY: {detail}",
        f"  FIX: run `{command}` locally, fix the reported issue, and rerun the same harness stage",
    ]
    trimmed = output.strip()
    if trimmed:
        lines = trimmed.splitlines()[-60:]
        rendered_output = "\n".join(f"    {line}" for line in lines)
        parts.append("  OUTPUT:\n" + rendered_output[-7000:])
    return "\n".join(parts)


def run_stage(stage: str, *, hook_mode: bool = False) -> tuple[int, list[str]]:
    if stage == "pre-commit":
        stage = "pre_commit"
    root = repository_root()
    config = load_config(root)
    checks_value = config.get("checks", {})
    if not isinstance(checks_value, dict):
        raise RuntimeError("config.checks must be an object")
    stage_checks = checks_value.get(stage, [])
    if not isinstance(stage_checks, list):
        raise RuntimeError(f"config.checks.{stage} must be an array")

    files = changed_files(root, stage)
    failures: list[str] = []
    selected_count = 0

    for raw_check in stage_checks:
        if not isinstance(raw_check, dict):
            failures.append(_diagnostic("invalid-config", "python3 .harness/harness.py doctor", f"checks.{stage} contains a non-object entry"))
            continue
        name = str(raw_check.get("name", "unnamed"))
        command = str(raw_check.get("run", "")).strip()
        if not command:
            failures.append(_diagnostic(name, "python3 .harness/harness.py doctor", "the check has no run command"))
            continue
        patterns = raw_check.get("when_changed", [])
        if not isinstance(patterns, list):
            failures.append(_diagnostic(name, "python3 .harness/harness.py doctor", "when_changed must be an array"))
            continue
        matching = _matching_files(files, (str(pattern) for pattern in patterns))
        if files is not None and not matching:
            continue

        selected_count += 1
        quoted_files = " ".join(shlex.quote(path) for path in (matching or []))
        rendered_command = command.replace("{changed_files}", quoted_files)
        try:
            timeout = int(raw_check.get("timeout_seconds", 600))
        except (TypeError, ValueError):
            failures.append(_diagnostic(name, command, "timeout_seconds must be an integer"))
            continue
        if timeout < 1:
            failures.append(_diagnostic(name, command, "timeout_seconds must be greater than zero"))
            continue
        cwd = _safe_working_directory(root, raw_check.get("cwd", "."))
        env = os.environ.copy()
        env["HARNESS_STAGE"] = stage
        env["HARNESS_CHANGED_FILES"] = "\n".join(matching or [])

        if not hook_mode:
            print(f"[harness] {stage}: {name}")
            print(f"[harness] $ {rendered_command}")

        try:
            kwargs: dict[str, Any] = {
                "args": rendered_command,
                "cwd": cwd,
                "env": env,
                "shell": True,
                "text": True,
                "timeout": timeout,
                "check": False,
            }
            if os.name != "nt":
                kwargs["executable"] = "/bin/sh"
            if hook_mode:
                kwargs["stdout"] = subprocess.PIPE
                kwargs["stderr"] = subprocess.STDOUT
            result = subprocess.run(**kwargs)
        except subprocess.TimeoutExpired as exc:
            captured = ""
            if exc.stdout:
                captured = exc.stdout.decode() if isinstance(exc.stdout, bytes) else exc.stdout
            failures.append(_diagnostic(name, rendered_command, f"timed out after {timeout} seconds", captured))
            continue
        except OSError as exc:
            failures.append(_diagnostic(name, rendered_command, f"could not start command: {exc}"))
            continue

        if result.returncode != 0:
            output = result.stdout if hook_mode and isinstance(result.stdout, str) else ""
            failures.append(_diagnostic(name, rendered_command, f"command exited with status {result.returncode}", output))

    if not hook_mode:
        if selected_count == 0:
            reason = "no configured checks" if not stage_checks else "no checks matched the changed files"
            print(f"[harness] {stage}: skipped ({reason})")
        if failures:
            print("\n\n".join(failures), file=sys.stderr)
        else:
            print(f"[harness] {stage}: passed")

    return (1 if failures else 0), failures


def _contains_harness_hook(path: Path) -> bool:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return HOOK_COMMAND_FRAGMENT in json.dumps(value, ensure_ascii=False)


def _doctor_result(kind: str, message: str) -> None:
    print(f"[{kind}] {message}")


def doctor() -> int:
    root = repository_root()
    errors: list[str] = []
    warnings: list[str] = []

    try:
        config = load_config(root)
    except RuntimeError as exc:
        _doctor_result("ERROR", str(exc))
        return 1

    if config.get("version") != 1:
        errors.append("config.version must be 1")
    checks = config.get("checks")
    if not isinstance(checks, dict):
        errors.append("config.checks must be an object")
        checks = {}
    else:
        for stage, entries in checks.items():
            if not isinstance(entries, list):
                errors.append(f"checks.{stage} must be an array")
                continue
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict) or not entry.get("name") or not entry.get("run"):
                    errors.append(f"checks.{stage}[{index}] must contain name and run")
                if isinstance(entry, dict):
                    try:
                        timeout = int(entry.get("timeout_seconds", 600))
                        if timeout < 1:
                            raise ValueError("must be positive")
                    except (TypeError, ValueError):
                        errors.append(f"checks.{stage}[{index}].timeout_seconds must be a positive integer")
    if not checks.get("full"):
        warnings.append("no full checks are configured")
    if not any(isinstance(item, dict) and item.get("kind") == "e2e" for item in checks.get("full", [])):
        warnings.append("no E2E check is configured in checks.full")

    policy = config.get("policy", {})
    if not isinstance(policy, dict):
        errors.append("config.policy must be an object")
    else:
        for index, item in enumerate(policy.get("denied_commands", [])):
            if not isinstance(item, dict):
                errors.append(f"policy.denied_commands[{index}] must be an object")
                continue
            try:
                re.compile(str(item.get("pattern", "")))
            except re.error as exc:
                errors.append(f"policy.denied_commands[{index}] has invalid regex: {exc}")

    for pointer in config.get("pointers", []):
        if not (root / str(pointer)).exists():
            errors.append(f"broken pointer: {pointer}")

    agents = root / "AGENTS.md"
    if not agents.exists():
        errors.append("AGENTS.md is missing")
    else:
        try:
            line_count = len(agents.read_text(encoding="utf-8").splitlines())
            if line_count > 50:
                warnings.append(f"AGENTS.md has {line_count} lines; keep the root guidance near 50 lines or less")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"could not read AGENTS.md: {exc}")

    runtime = root / ".harness" / "harness.py"
    try:
        first_line = runtime.read_text(encoding="utf-8").splitlines()[0]
        if first_line != MANAGED_MARKER:
            warnings.append(".harness/harness.py is not marked as a managed runtime")
    except (OSError, UnicodeDecodeError, IndexError):
        errors.append(".harness/harness.py is missing or unreadable")

    manifest_path = root / ".harness" / "manifest.json"
    platforms: list[str] = []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(manifest, dict) and isinstance(manifest.get("platforms"), list):
            platforms = [str(item) for item in manifest["platforms"]]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        warnings.append(".harness/manifest.json is missing or invalid")

    for platform, relative in (("codex", ".codex/hooks.json"), ("claude", ".claude/settings.json")):
        if platform in platforms and not _contains_harness_hook(root / relative):
            errors.append(f"{relative} does not contain harness hooks")

    hooks_path_result = _git(root, "config", "--get", "core.hooksPath")
    if hooks_path_result.returncode != 0 or not hooks_path_result.stdout.strip():
        warnings.append("Git core.hooksPath is not configured; run `python3 .harness/harness.py install-git-hook`")
    else:
        hook_dir = Path(hooks_path_result.stdout.strip())
        if not hook_dir.is_absolute():
            hook_dir = root / hook_dir
        hook_file = hook_dir / "pre-commit"
        try:
            if "harness-kit:start" not in hook_file.read_text(encoding="utf-8"):
                warnings.append(f"active pre-commit hook has no harness block: {hook_file}")
        except (OSError, UnicodeDecodeError):
            warnings.append(f"active pre-commit hook is missing or unreadable: {hook_file}")

    if errors:
        for message in errors:
            _doctor_result("ERROR", message)
    if warnings:
        for message in warnings:
            _doctor_result("WARN", message)
    if not errors:
        _doctor_result("OK", "harness structure is valid")
    return 1 if errors else 0


def install_git_hook() -> int:
    root = repository_root()
    manifest_path = root / ".harness" / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"harness: cannot read {manifest_path}: {exc}", file=sys.stderr)
        return 1
    raw_path = manifest.get("git_hooks_path") if isinstance(manifest, dict) else None
    if not isinstance(raw_path, str) or not raw_path.strip():
        print("harness: no tracked Git hooks path is recorded; rerun harness-kit init without --no-git-hook", file=sys.stderr)
        return 1
    hook_directory = (root / raw_path).resolve()
    try:
        hook_directory.relative_to(root.resolve())
    except ValueError:
        print(f"harness: refusing Git hooks path outside repository: {raw_path}", file=sys.stderr)
        return 1
    hook_file = hook_directory / "pre-commit"
    try:
        hook_text = hook_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"harness: cannot read tracked pre-commit hook {hook_file}: {exc}", file=sys.stderr)
        return 1
    if "harness-kit:start" not in hook_text:
        print(f"harness: tracked pre-commit hook has no harness block: {hook_file}", file=sys.stderr)
        return 1
    result = _git(root, "config", "core.hooksPath", raw_path)
    if result.returncode != 0:
        print(f"harness: could not set core.hooksPath: {result.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"[harness] configured Git core.hooksPath={raw_path}")
    return 0


def session_summary() -> int:
    root = repository_root()
    branch = _git(root, "branch", "--show-current")
    status = _git(root, "status", "--short")
    log = _git(root, "log", "-5", "--oneline")
    print(json.dumps(
        {
            "repository": str(root),
            "branch": branch.stdout.strip() if branch.returncode == 0 else None,
            "working_tree": status.stdout.splitlines() if status.returncode == 0 else [],
            "recent_commits": log.stdout.splitlines() if log.returncode == 0 else [],
            "next": {
                "fast_check": "python3 .harness/harness.py check fast",
                "full_check": "python3 .harness/harness.py check full",
                "restore_git_hook": "python3 .harness/harness.py install-git-hook",
            },
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


def _read_hook_input() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _tool_input(payload: dict[str, Any]) -> Any:
    return payload.get("tool_input", payload.get("toolInput", {}))


def _extract_command(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    if isinstance(value, dict):
        for key in ("command", "cmd", "script", "chars"):
            if key in value:
                return _extract_command(value[key])
    return ""


def _collect_paths(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"file_path", "filePath", "path"} and isinstance(child, str):
                found.add(child)
            found.update(_collect_paths(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_collect_paths(child))
    elif isinstance(value, str):
        for match in re.finditer(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", value, flags=re.MULTILINE):
            found.add(match.group(1).strip())
    return found


def _relative_path(root: Path, raw: str) -> str | None:
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _policy_violation(payload: dict[str, Any], config: dict[str, Any]) -> tuple[str, str] | None:
    root = repository_root()
    tool_input = _tool_input(payload)
    command = _extract_command(tool_input)
    policy = config.get("policy", {})
    if not isinstance(policy, dict):
        return "policy configuration is not a JSON object", "repair .harness/config.json and run the harness doctor"

    for rule in policy.get("denied_commands", []):
        if not isinstance(rule, dict):
            continue
        pattern = str(rule.get("pattern", ""))
        try:
            matched = bool(pattern and re.search(pattern, command, flags=re.IGNORECASE | re.MULTILINE))
        except re.error as exc:
            return f"policy contains an invalid command pattern: {exc}", "repair .harness/config.json and run the harness doctor"
        if matched:
            return str(rule.get("reason", "command is denied")), str(rule.get("fix", "use a safe alternative"))

    protected = [str(item) for item in policy.get("protected_paths", [])]
    candidate_paths = _collect_paths(tool_input)
    write_like_command = bool(re.search(r"(^|\s)(rm|mv|cp|tee|truncate|install)\b|sed\s+-i|(^|[^>])>{1,2}[^>]", command))
    if write_like_command:
        candidate_paths.update(path for path in protected if path and path in command)
    for raw_path in candidate_paths:
        relative = _relative_path(root, raw_path)
        if relative is None:
            continue
        if any(_matches(relative, pattern) for pattern in protected):
            return (
                f"{relative} is protected harness configuration",
                "fix product code instead; if changing the harness is the explicit task, have a human review and temporarily adjust policy.protected_paths",
            )
    return None


def _emit_policy_denial(reason: str, fix: str) -> int:
    message = f"ERROR: action blocked by repository harness\n  WHY: {reason}\n  FIX: {fix}\n  ADR: see the active harness adoption ADR"
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": message,
            "additionalContext": message,
        },
        "systemMessage": message,
    }, ensure_ascii=False))
    return 0


def hook_policy() -> int:
    payload = _read_hook_input()
    try:
        config = load_config()
    except RuntimeError as exc:
        return _emit_policy_denial(str(exc), "repair .harness/config.json and run `python3 .harness/harness.py doctor`")
    violation = _policy_violation(payload, config)
    if violation is None:
        return 0
    reason, fix = violation
    return _emit_policy_denial(reason, fix)


def hook_post() -> int:
    _read_hook_input()
    try:
        config = load_config()
        hooks = config.get("hooks", {})
        stage = str(hooks.get("post_stage", "fast")) if isinstance(hooks, dict) else "fast"
        _, failures = run_stage(stage, hook_mode=True)
    except RuntimeError as exc:
        failures = [f"ERROR: harness configuration failed\n  WHY: {exc}\n  FIX: run `python3 .harness/harness.py doctor`"]
    if failures:
        message = "\n\n".join(failures)[-9000:]
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": message,
            },
            "systemMessage": "Fast harness checks found issues; diagnostics were added to context.",
        }, ensure_ascii=False))
    return 0


def hook_stop() -> int:
    payload = _read_hook_input()
    if payload.get("stop_hook_active") is True:
        return 0
    try:
        config = load_config()
        hooks = config.get("hooks", {})
        stage = str(hooks.get("stop_stage", "stop")) if isinstance(hooks, dict) else "stop"
        _, failures = run_stage(stage, hook_mode=True)
    except RuntimeError as exc:
        failures = [f"ERROR: harness configuration failed\n  WHY: {exc}\n  FIX: run `python3 .harness/harness.py doctor`"]
    if failures:
        message = ("Completion blocked because deterministic checks failed.\n\n" + "\n\n".join(failures))[-9000:]
        print(json.dumps({
            "decision": "block",
            "reason": message,
            "systemMessage": "Completion gate failed.",
        }, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Repository-local deterministic harness")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser("check", help="run one configured check stage")
    check_parser.add_argument("stage", help="stage name from .harness/config.json")

    subparsers.add_parser("doctor", help="validate harness structure and pointers")
    subparsers.add_parser("session", help="print a machine-readable session startup summary")
    subparsers.add_parser("install-git-hook", help="restore the tracked pre-commit hook in this clone")

    hook_parser = subparsers.add_parser("hook", help="internal lifecycle hook entrypoint")
    hook_parser.add_argument("action", choices=("policy", "post", "stop"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "check":
            return run_stage(args.stage)[0]
        if args.command == "doctor":
            return doctor()
        if args.command == "session":
            return session_summary()
        if args.command == "install-git-hook":
            return install_git_hook()
        if args.command == "hook":
            return {"policy": hook_policy, "post": hook_post, "stop": hook_stop}[args.action]()
    except RuntimeError as exc:
        print(f"harness: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
