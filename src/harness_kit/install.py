from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .detect import Inspection, inspect_repository
from .templates import (
    END_MARKER,
    MANAGED_PYTHON_MARKER,
    START_MARKER,
    adr,
    agents_block,
    claude_block,
    claude_hooks,
    codex_hooks,
    config_for,
    config_schema,
    gitignore_block,
    manifest,
    pre_commit_block,
)


@dataclass(frozen=True)
class FileChange:
    path: Path
    content: str
    description: str
    mode: int | None = None


@dataclass
class InstallPlan:
    root: Path
    inspection: Inspection
    changes: list[FileChange] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    configure_hooks_path: str | None = None

    @property
    def ok(self) -> bool:
        return not self.conflicts


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def git_root(target: Path) -> Path:
    target = target.expanduser().resolve()
    result = _run_git(target, "rev-parse", "--show-toplevel")
    if result.returncode != 0:
        raise ValueError(f"対象は Git リポジトリではありません: {target}")
    return Path(result.stdout.strip()).resolve()


def discover_git_roots(target: Path, *, max_depth: int = 3) -> list[Path]:
    target = target.expanduser().resolve()
    if not target.is_dir():
        return []
    try:
        return [git_root(target)]
    except ValueError:
        pass

    ignored = {".git", ".cache", ".direnv", ".venv", "node_modules", "vendor"}
    discovered: set[Path] = set()

    def ignore_error(_: OSError) -> None:
        return None

    for current, directories, files in os.walk(target, topdown=True, followlinks=False, onerror=ignore_error):
        current_path = Path(current)
        try:
            depth = len(current_path.relative_to(target).parts)
        except ValueError:
            continue
        if depth > max_depth:
            directories[:] = []
            continue
        has_git_marker = ".git" in directories or ".git" in files
        if has_git_marker:
            try:
                discovered.add(git_root(current_path))
            except ValueError:
                pass
            directories[:] = []
            continue
        directories[:] = [name for name in directories if name not in ignored and not name.startswith(".")]
    return sorted(discovered, key=lambda path: str(path))


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"UTF-8 テキストとして読めません: {path}: {exc}") from exc


def _add_change(plan: InstallPlan, path: Path, content: str, description: str, mode: int | None = None) -> None:
    if path.is_symlink():
        plan.conflicts.append(f"シンボリックリンクを自動置換しません: {path}")
        return
    existing = _read_text(path)
    if existing == content:
        if mode is not None and path.exists() and stat.S_IMODE(path.stat().st_mode) != mode:
            plan.changes.append(FileChange(path, content, f"実行権限を設定: {path.relative_to(plan.root)}", mode))
        return
    plan.changes.append(FileChange(path, content, description, mode))


def _merge_markdown_block(path: Path, block: str, *, heading: str | None = None) -> str:
    existing = _read_text(path)
    if existing is None:
        prefix = f"{heading}\n\n" if heading else ""
        return prefix + block + "\n"
    start = existing.find(START_MARKER)
    end = existing.find(END_MARKER)
    if start >= 0 or end >= 0:
        if start < 0 or end < start:
            raise ValueError(f"管理ブロックのマーカーが壊れています: {path}")
        end += len(END_MARKER)
        before = existing[:start].rstrip()
        after = existing[end:].strip()
        parts = [part for part in (before, block, after) if part]
        return "\n\n".join(parts).rstrip() + "\n"
    return existing.rstrip() + "\n\n" + block + "\n"


def _merge_shell_block(path: Path, block: str) -> str:
    existing = _read_text(path)
    if existing is None:
        return "#!/bin/sh\nset -eu\n\n" + block + "\n"
    start_marker = "# harness-kit:start"
    end_marker = "# harness-kit:end"
    start = existing.find(start_marker)
    end = existing.find(end_marker)
    if start >= 0 or end >= 0:
        if start < 0 or end < start:
            raise ValueError(f"Git hook の管理ブロックが壊れています: {path}")
        end += len(end_marker)
        return (existing[:start].rstrip() + "\n\n" + block + existing[end:]).rstrip() + "\n"
    if ".harness/harness.py" in existing and "check pre-commit" in existing:
        return existing
    return existing.rstrip() + "\n\n" + block + "\n"


def _merge_hash_block(path: Path, block: str) -> str:
    existing = _read_text(path)
    if existing is None:
        return block + "\n"
    start_marker = "# harness-kit:start"
    end_marker = "# harness-kit:end"
    start = existing.find(start_marker)
    end = existing.find(end_marker)
    if start >= 0 or end >= 0:
        if start < 0 or end < start:
            raise ValueError(f"管理ブロックのマーカーが壊れています: {path}")
        end += len(end_marker)
        before = existing[:start].rstrip()
        after = existing[end:].strip()
        parts = [part for part in (before, block, after) if part]
        return "\n\n".join(parts).rstrip() + "\n"
    return existing.rstrip() + "\n\n" + block + "\n"


def _load_json_object(path: Path) -> dict[str, Any]:
    existing = _read_text(path)
    if existing is None:
        return {}
    try:
        value = json.loads(existing)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON が壊れているため安全にマージできません: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"JSON オブジェクトではないため安全にマージできません: {path}")
    return value


def _hook_action(command: object) -> str | None:
    text = str(command)
    for action in ("policy", "post", "stop"):
        if f" hook {action}" in text and ".harness/harness.py" in text:
            return action
    return None


def _merge_hooks_json(path: Path, additions: dict[str, list[dict[str, Any]]]) -> str:
    value = _load_json_object(path)
    hooks_value = value.setdefault("hooks", {})
    if not isinstance(hooks_value, dict):
        raise ValueError(f"hooks が JSON オブジェクトではありません: {path}")

    managed_actions = {
        action
        for groups in additions.values()
        for group in groups
        for handler in group.get("hooks", [])
        if isinstance(handler, dict)
        for action in [_hook_action(handler.get("command"))]
        if action
    }

    # 既存の Harness handler だけを取り除いて正規形を末尾へ戻す。
    # 同じ matcher group にある利用者独自 handler はそのまま残す。
    for event, groups in list(hooks_value.items()):
        if not isinstance(groups, list):
            continue
        cleaned_groups: list[Any] = []
        for group in groups:
            if not isinstance(group, dict):
                cleaned_groups.append(group)
                continue
            handlers = group.get("hooks", [])
            if not isinstance(handlers, list):
                cleaned_groups.append(group)
                continue
            cleaned_handlers = [
                handler
                for handler in handlers
                if not (
                    isinstance(handler, dict)
                    and _hook_action(handler.get("command")) in managed_actions
                )
            ]
            if len(cleaned_handlers) == len(handlers):
                cleaned_groups.append(group)
            elif cleaned_handlers:
                cleaned_group = dict(group)
                cleaned_group["hooks"] = cleaned_handlers
                cleaned_groups.append(cleaned_group)
        hooks_value[event] = cleaned_groups

    for event, groups in additions.items():
        current = hooks_value.setdefault(event, [])
        if not isinstance(current, list):
            raise ValueError(f"hooks.{event} が配列ではありません: {path}")
        current.extend(groups)
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _runtime_source() -> str:
    path = Path(__file__).with_name("runtime.py")
    return path.read_text(encoding="utf-8")


def _managed_schema(path: Path) -> bool:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(value, dict) and value.get("title") == "Harness Kit configuration"


def _next_adr_number(directory: Path) -> int:
    numbers: list[int] = []
    if directory.exists():
        for path in directory.glob("*.md"):
            match = re.match(r"^(\d+)", path.name)
            if match:
                numbers.append(int(match.group(1)))
    return max(numbers, default=0) + 1


def _existing_harness_adr(directory: Path) -> bool:
    if not directory.exists():
        return False
    for path in directory.glob("*.md"):
        try:
            if "<!-- harness-kit:adr -->" in path.read_text(encoding="utf-8"):
                return True
        except (OSError, UnicodeDecodeError):
            continue
    return False


def _path_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def build_install_plan(
    target: Path,
    *,
    platforms: tuple[str, ...] = ("codex", "claude"),
    install_git_hook: bool = True,
) -> InstallPlan:
    root = git_root(target)
    inspection = inspect_repository(root)
    plan = InstallPlan(root=root, inspection=inspection, warnings=list(inspection.warnings))

    try:
        agents_content = _merge_markdown_block(root / "AGENTS.md", agents_block(inspection.adr_directory), heading="# Repository guidance")
        _add_change(plan, root / "AGENTS.md", agents_content, "AGENTS.md に短い Harness ポインタを追加")
        if len(agents_content.splitlines()) > 50:
            plan.warnings.append(f"AGENTS.md は導入後 {len(agents_content.splitlines())} 行です。詳細を近接ファイルや Skills へ分割してください。")

        if "claude" in platforms:
            claude_path = root / "CLAUDE.md"
            if claude_path.is_symlink() and claude_path.resolve() == (root / "AGENTS.md").resolve():
                pass
            else:
                existing_claude = _read_text(claude_path)
                already_includes_agents = bool(existing_claude and re.search(r"(?m)^\s*@AGENTS\.md\s*$", existing_claude))
                if not already_includes_agents or START_MARKER in (existing_claude or ""):
                    claude_content = _merge_markdown_block(claude_path, claude_block())
                    _add_change(plan, claude_path, claude_content, "CLAUDE.md から AGENTS.md を参照")

        ignore_content = _merge_hash_block(root / ".gitignore", gitignore_block())
        _add_change(plan, root / ".gitignore", ignore_content, ".harness/cache を Git 対象外に追加")
    except ValueError as exc:
        plan.conflicts.append(str(exc))

    harness_dir = root / ".harness"
    runtime_path = harness_dir / "harness.py"
    runtime_existing = _read_text(runtime_path)
    is_development_wrapper = bool(
        runtime_existing
        and "from harness_kit.runtime import main" in runtime_existing
        and (root / "src" / "harness_kit" / "runtime.py").exists()
    )
    if is_development_wrapper:
        pass
    elif runtime_existing is None or runtime_existing.startswith(MANAGED_PYTHON_MARKER):
        _add_change(plan, runtime_path, _runtime_source(), "リポジトリローカル Harness ランタイムを配置", 0o755)
    else:
        plan.conflicts.append(f"未知の既存ファイルを上書きしません: {runtime_path}")

    schema_file = harness_dir / "config.schema.json"
    if not schema_file.exists() or _managed_schema(schema_file):
        _add_change(
            plan,
            schema_file,
            json.dumps(config_schema(), ensure_ascii=False, indent=2) + "\n",
            "Harness 設定の JSON Schema を配置",
        )
    else:
        plan.conflicts.append(f"未知の既存ファイルを上書きしません: {schema_file}")

    manifest_file = harness_dir / "manifest.json"
    current_manifest: dict[str, Any] = {}
    if manifest_file.exists():
        try:
            current_manifest = _load_json_object(manifest_file)
            if current_manifest.get("managed_runtime") != ".harness/harness.py":
                raise ValueError(f"未知の既存ファイルを上書きしません: {manifest_file}")
        except ValueError as exc:
            plan.conflicts.append(str(exc))

    for platform, relative, additions in (
        ("codex", ".codex/hooks.json", codex_hooks()),
        ("claude", ".claude/settings.json", claude_hooks()),
    ):
        if platform not in platforms:
            continue
        path = root / relative
        try:
            content = _merge_hooks_json(path, additions)
            _add_change(plan, path, content, f"{platform} の品質・安全性・完了 Hooks を追加")
        except ValueError as exc:
            plan.conflicts.append(str(exc))

    adr_dir = root / inspection.adr_directory
    if not _existing_harness_adr(adr_dir):
        number = _next_adr_number(adr_dir)
        adr_path = adr_dir / f"{number:04d}-adopt-harness-kit.md"
        _add_change(plan, adr_path, adr(inspection.project_name, number), "Harness 採用 ADR を作成")

    manifest_git_hooks_path = str(current_manifest.get("git_hooks_path", "")) or None
    if install_git_hook:
        hooks_path_result = _run_git(root, "config", "--get", "core.hooksPath")
        raw_hooks_path = hooks_path_result.stdout.strip() if hooks_path_result.returncode == 0 else ""
        if raw_hooks_path:
            hook_dir = Path(raw_hooks_path).expanduser()
            if not hook_dir.is_absolute():
                hook_dir = root / hook_dir
            git_dir = root / ".git"
            if not _path_within(hook_dir, root) or _path_within(hook_dir, git_dir):
                plan.warnings.append(
                    f"既存 core.hooksPath ({raw_hooks_path}) は追跡可能なリポジトリ内パスではないため変更しません。pre-commit から `python3 .harness/harness.py check pre-commit` を呼んでください。"
                )
                hook_dir = None
        else:
            hook_dir = root / ".githooks"
            plan.configure_hooks_path = ".githooks"
        if hook_dir is not None:
            manifest_git_hooks_path = hook_dir.resolve().relative_to(root.resolve()).as_posix()
            hook_path = hook_dir / "pre-commit"
            try:
                hook_content = _merge_shell_block(hook_path, pre_commit_block())
                _add_change(plan, hook_path, hook_content, "Git pre-commit に Harness チェックを追加", 0o755)
            except ValueError as exc:
                plan.conflicts.append(str(exc))

    config_file = harness_dir / "config.json"
    if not config_file.exists():
        _add_change(
            plan,
            config_file,
            json.dumps(
                config_for(inspection, git_hooks_path=manifest_git_hooks_path),
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            "検出結果から Harness チェック設定を作成",
        )
    else:
        try:
            existing_config = _load_json_object(config_file)
            if existing_config.get("version") != 1:
                plan.conflicts.append(f"未対応の既存 Harness 設定です: {config_file}")
            existing_checks = existing_config.get("checks", {})
            configured_full = existing_checks.get("full", []) if isinstance(existing_checks, dict) else []
            if isinstance(configured_full, list) and configured_full:
                plan.warnings = [
                    warning
                    for warning in plan.warnings
                    if "full チェックを検出できませんでした" not in warning
                ]
            if isinstance(configured_full, list) and any(
                isinstance(item, dict) and item.get("kind") == "e2e"
                for item in configured_full
            ):
                plan.warnings = [
                    warning
                    for warning in plan.warnings
                    if "E2E チェックは未検出です" not in warning
                ]
        except ValueError as exc:
            plan.conflicts.append(str(exc))

    if not any(str(manifest_file) in conflict for conflict in plan.conflicts):
        merged_platforms = tuple(sorted(set(map(str, current_manifest.get("platforms", []))) | set(platforms)))
        manifest_content = manifest(merged_platforms, manifest_git_hooks_path)
        _add_change(plan, manifest_file, json.dumps(manifest_content, ensure_ascii=False, indent=2) + "\n", "Harness 導入メタデータを配置")

    return plan


def _atomic_write(change: FileChange) -> None:
    change.path.parent.mkdir(parents=True, exist_ok=True)
    temporary = change.path.with_name(f".{change.path.name}.harness-kit-{os.getpid()}.tmp")
    try:
        temporary.write_text(change.content, encoding="utf-8")
        if change.mode is not None:
            temporary.chmod(change.mode)
        elif change.path.exists():
            temporary.chmod(stat.S_IMODE(change.path.stat().st_mode))
        os.replace(temporary, change.path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def apply_install_plan(plan: InstallPlan, *, dry_run: bool = False) -> None:
    if not plan.ok:
        raise ValueError("競合があるため導入を中止しました")
    if dry_run:
        return
    for change in plan.changes:
        _atomic_write(change)
    if plan.configure_hooks_path:
        result = _run_git(plan.root, "config", "core.hooksPath", plan.configure_hooks_path)
        if result.returncode != 0:
            raise RuntimeError(f"core.hooksPath を設定できませんでした: {result.stderr.strip()}")


def audit_repository(target: Path) -> dict[str, Any]:
    root = git_root(target)
    results: list[dict[str, str]] = []

    def add(name: str, status_value: str, detail: str) -> None:
        results.append({"name": name, "status": status_value, "detail": detail})

    agents = root / "AGENTS.md"
    if agents.exists():
        try:
            text = agents.read_text(encoding="utf-8")
            if START_MARKER in text and END_MARKER in text:
                add("instructions", "pass", f"AGENTS.md に Harness ポインタあり ({len(text.splitlines())} 行)")
            else:
                add("instructions", "warn", "AGENTS.md はあるが Harness ポインタなし")
            if len(text.splitlines()) > 50:
                add("instruction-size", "warn", f"AGENTS.md は {len(text.splitlines())} 行; 50行以下への分割を推奨")
            else:
                add("instruction-size", "pass", "ルート指示は簡潔")
        except (OSError, UnicodeDecodeError) as exc:
            add("instructions", "fail", f"AGENTS.md を読めない: {exc}")
    else:
        add("instructions", "fail", "AGENTS.md がない")

    config_file = root / ".harness" / "config.json"
    runtime_file = root / ".harness" / "harness.py"
    if config_file.exists() and runtime_file.exists():
        add("runtime", "pass", ".harness の設定とランタイムあり")
    else:
        add("runtime", "fail", ".harness/config.json または .harness/harness.py がない")

    platforms: list[str] = []
    try:
        installed_manifest = json.loads((root / ".harness" / "manifest.json").read_text(encoding="utf-8"))
        platforms = [str(item) for item in installed_manifest.get("platforms", [])]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        add("manifest", "warn", "Harness manifest がないか壊れている")

    for platform, relative in (("codex", ".codex/hooks.json"), ("claude", ".claude/settings.json")):
        if platform not in platforms:
            continue
        path = root / relative
        try:
            text = path.read_text(encoding="utf-8")
            status_value = "pass" if ".harness/harness.py" in text else "fail"
            add(f"{platform}-hooks", status_value, f"{relative} " + ("に Harness Hook あり" if status_value == "pass" else "に Harness Hook なし"))
        except (OSError, UnicodeDecodeError):
            add(f"{platform}-hooks", "fail", f"{relative} がないか読めない")

    adr_dir = root / inspect_repository(root).adr_directory
    if _existing_harness_adr(adr_dir):
        add("adr", "pass", f"{adr_dir.relative_to(root)} に Harness 採用 ADR あり")
    else:
        add("adr", "warn", "Harness 採用 ADR がない")

    hooks_path_result = _run_git(root, "config", "--get", "core.hooksPath")
    if hooks_path_result.returncode == 0 and hooks_path_result.stdout.strip():
        hook_dir = Path(hooks_path_result.stdout.strip())
        if not hook_dir.is_absolute():
            hook_dir = root / hook_dir
        hook = hook_dir / "pre-commit"
        try:
            active = "harness-kit:start" in hook.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            active = False
        add("pre-commit", "pass" if active else "warn", "Harness pre-commit が有効" if active else "有効な Harness pre-commit を確認できない")
    else:
        add("pre-commit", "warn", "core.hooksPath が未設定")

    try:
        config = _load_json_object(config_file)
        full = config.get("checks", {}).get("full", [])
        if full:
            add("full-check", "pass", f"full ステージに {len(full)} チェック")
        else:
            add("full-check", "fail", "full ステージが空")
        has_e2e = any(isinstance(item, dict) and item.get("kind") == "e2e" for item in full)
        add("e2e", "pass" if has_e2e else "warn", "E2E チェックあり" if has_e2e else "E2E チェック未設定")
    except (ValueError, AttributeError) as exc:
        add("configuration", "fail", str(exc))

    counts = {status_value: sum(item["status"] == status_value for item in results) for status_value in ("pass", "warn", "fail")}
    return {"target": str(root), "summary": counts, "checks": results}
