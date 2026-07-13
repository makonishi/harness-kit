from __future__ import annotations

from datetime import date
from typing import Any

from . import __version__
from .detect import Inspection


START_MARKER = "<!-- harness-kit:start -->"
END_MARKER = "<!-- harness-kit:end -->"
MANAGED_PYTHON_MARKER = "# Managed by harness-kit. Source: src/harness_kit/runtime.py"


def agents_block(adr_directory: str) -> str:
    return f"""{START_MARKER}
## Harness

- 作業開始時に `python3 .harness/harness.py session` で状態を確認する。
- 設計判断は `{adr_directory}/`、実行する検証は `.harness/config.json` を参照する。
- 変更中は `python3 .harness/harness.py check fast`、完了前は `python3 .harness/harness.py check full` を実行する。
- 一度に一つのスコープへ集中し、テスト結果を完了の根拠にする。
- Hook やチェックを迂回・弱体化しない。ガードレール変更が目的なら ADR と検証を同時に更新する。
{END_MARKER}"""


def claude_block() -> str:
    return f"""{START_MARKER}
@AGENTS.md
{END_MARKER}"""


def gitignore_block() -> str:
    return """# harness-kit:start
.harness/cache/
# harness-kit:end"""


def pre_commit_block() -> str:
    return """# harness-kit:start
python3 "$(git rev-parse --show-toplevel)/.harness/harness.py" check pre-commit || exit $?
# harness-kit:end"""


def _hook_command(action: str) -> str:
    return f'python3 "$(git rev-parse --show-toplevel)/.harness/harness.py" hook {action}'


def codex_hooks() -> dict[str, list[dict[str, Any]]]:
    return {
        "PreToolUse": [
            {
                "matcher": "Bash|apply_patch|Edit|Write",
                "hooks": [
                    {
                        "type": "command",
                        "command": _hook_command("policy"),
                        "timeout": 30,
                        "statusMessage": "Checking repository policy",
                    }
                ],
            }
        ],
        "PostToolUse": [
            {
                "matcher": "apply_patch|Edit|Write",
                "hooks": [
                    {
                        "type": "command",
                        "command": _hook_command("post"),
                        "timeout": 180,
                        "statusMessage": "Running fast checks",
                    }
                ],
            }
        ],
        "Stop": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": _hook_command("stop"),
                        "timeout": 1800,
                        "statusMessage": "Verifying completion",
                    }
                ],
            }
        ],
    }


def claude_hooks() -> dict[str, list[dict[str, Any]]]:
    return {
        "PreToolUse": [
            {
                "matcher": "Bash|Write|Edit|MultiEdit",
                "hooks": [
                    {
                        "type": "command",
                        "command": _hook_command("policy"),
                        "timeout": 30,
                    }
                ],
            }
        ],
        "PostToolUse": [
            {
                "matcher": "Write|Edit|MultiEdit",
                "hooks": [
                    {
                        "type": "command",
                        "command": _hook_command("post"),
                        "timeout": 180,
                    }
                ],
            }
        ],
        "Stop": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": _hook_command("stop"),
                        "timeout": 1800,
                    }
                ],
            }
        ],
    }


def config_for(inspection: Inspection, *, git_hooks_path: str | None = ".githooks") -> dict[str, Any]:
    protected_paths = [
        ".harness/config.json",
        ".harness/harness.py",
        ".harness/manifest.json",
        ".codex/hooks.json",
        ".claude/settings.json",
    ]
    if git_hooks_path:
        hook_prefix = git_hooks_path.rstrip("/")
        protected_paths.append("pre-commit" if hook_prefix == "." else f"{hook_prefix}/pre-commit")
    return {
        "$schema": "./config.schema.json",
        "version": 1,
        "project": {
            "name": inspection.project_name,
            "detected_stacks": list(inspection.stacks),
        },
        "checks": inspection.checks,
        "hooks": {
            "post_stage": "fast",
            "stop_stage": "stop",
        },
        "policy": {
            "protected_paths": protected_paths,
            "denied_commands": [
                {
                    "pattern": r"(^|\s)git\s+commit\b[^\n]*(--no-verify\b|\s-n(\s|$))",
                    "reason": "pre-commit 検証を迂回します",
                    "fix": "通常の git commit を使い、失敗したチェックを修正してください",
                },
                {
                    "pattern": r"(^|\s)git\s+-c\s+core\.hooksPath=\S+",
                    "reason": "追跡済み pre-commit Hook を一時的に無効化します",
                    "fix": "core.hooksPath を上書きせず、通常の git commit を使ってください",
                },
                {
                    "pattern": r"(^|\s)git\s+config\b[^\n]*(--unset(?:-all)?\s+core\.hooksPath\b|core\.hooksPath\s+\S+|--remove-section\s+core\b)",
                    "reason": "追跡済み pre-commit Hook の設定を変更または削除します",
                    "fix": "core.hooksPath を変更せず、Hook の失敗原因を修正してください",
                },
                {
                    "pattern": r"(^|\s)git\s+reset\s+--hard\b",
                    "reason": "未コミットの作業を破壊する可能性があります",
                    "fix": "git status と git diff を確認し、対象を限定した安全な操作を使ってください",
                },
                {
                    "pattern": r"(^|\s)git\s+clean\b[^\n]*-[^\n]*f",
                    "reason": "未追跡ファイルを破壊する可能性があります",
                    "fix": "git clean -n で対象を確認し、人間の承認を得てください",
                },
                {
                    "pattern": r"(^|[;&|]\s*)rm\s+-[^\n]*r[^\n]*f\s+(/|~|\.\.?)(\s|$)",
                    "reason": "広範囲の再帰削除です",
                    "fix": "削除対象を具体的なリポジトリ内パスへ限定してください",
                },
                {
                    "pattern": r"(^|\s)git\s+push\b[^\n]*(--force\b|-f\b)",
                    "reason": "共有履歴を書き換える可能性があります",
                    "fix": "通常の push を使うか、人間の明示的な承認を得てください",
                },
            ],
        },
        "pointers": [
            "AGENTS.md",
            inspection.adr_directory,
            ".harness/config.json",
        ],
    }


def config_schema() -> dict[str, Any]:
    check = {
        "type": "object",
        "additionalProperties": False,
        "required": ["name", "run"],
        "properties": {
            "name": {"type": "string", "minLength": 1},
            "run": {"type": "string", "minLength": 1},
            "when_changed": {"type": "array", "items": {"type": "string"}},
            "timeout_seconds": {"type": "integer", "minimum": 1},
            "kind": {"type": "string"},
            "cwd": {"type": "string"},
        },
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Harness Kit configuration",
        "type": "object",
        "additionalProperties": False,
        "required": ["version", "checks", "policy"],
        "properties": {
            "$schema": {"type": "string"},
            "version": {"const": 1},
            "project": {"type": "object"},
            "checks": {
                "type": "object",
                "additionalProperties": {"type": "array", "items": check},
            },
            "hooks": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "post_stage": {"type": "string"},
                    "stop_stage": {"type": "string"},
                },
            },
            "policy": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "protected_paths": {"type": "array", "items": {"type": "string"}},
                    "denied_commands": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["pattern", "reason", "fix"],
                            "properties": {
                                "pattern": {"type": "string"},
                                "reason": {"type": "string"},
                                "fix": {"type": "string"},
                            },
                        },
                    },
                },
            },
            "pointers": {"type": "array", "items": {"type": "string"}},
        },
    }


def manifest(platforms: tuple[str, ...], git_hooks_path: str | None = None) -> dict[str, Any]:
    value: dict[str, Any] = {
        "kit_version": __version__,
        "config_version": 1,
        "platforms": sorted(set(platforms)),
        "managed_runtime": ".harness/harness.py",
    }
    if git_hooks_path:
        value["git_hooks_path"] = git_hooks_path
    return value


def adr(project_name: str, adr_number: int, *, today: date | None = None) -> str:
    current_date = today or date.today()
    return f"""# ADR-{adr_number:04d}: リポジトリローカルの Coding Agent ハーネスを採用する

- Status: Accepted
- Date: {current_date.isoformat()}

## Context

Coding Agent の指示遵守だけでは、リンター、テスト、安全性ポリシー、完了条件の実行が保証されない。`{project_name}` の既存開発フローを、人間とエージェントが同じコマンドで検証できる必要がある。

## Decision

- `AGENTS.md` は詳細説明ではなく、実行可能なコマンドとこの ADR 群へのポインタにする。
- `.harness/config.json` をチェック構成の機械可読な正本にする。
- PostToolUse、Stop、Git pre-commit から同じ `.harness/harness.py` を呼ぶ。
- 既存のリンター、型チェック、テストを再利用し、エージェント専用の検証系は作らない。
- ルール違反は WHAT / WHY / FIX を含む診断としてエージェントへ返す。

## Consequences

- チェック追加は将来のすべての人間・エージェント作業へ適用される。
- Hook の初回利用時は内容をレビューして信頼する必要がある。
- プロジェクト固有の依存関係、DB、E2E 環境は既存のセットアップで準備する。
- この判断を変更するときは本 ADR を書き換えず、新しい ADR で Superseded にする。

## Verification

```bash
python3 .harness/harness.py doctor
python3 .harness/harness.py check full
```

<!-- harness-kit:adr -->
"""
