from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .detect import Inspection, inspect_repository
from .install import (
    InstallPlan,
    apply_install_plan,
    audit_repository,
    build_install_plan,
    discover_git_roots,
    git_root,
)


def _print_inspection(inspection: Inspection) -> None:
    print(f"対象: {inspection.target}")
    print("検出スタック: " + (", ".join(inspection.stacks) if inspection.stacks else "なし"))
    print(f"ADR: {inspection.adr_directory}/")
    print("チェック候補:")
    for stage, checks in inspection.checks.items():
        print(f"  {stage}:")
        if not checks:
            print("    (なし)")
            continue
        for check in checks:
            print(f"    - {check['name']}: {check['run']}")
    if inspection.warnings:
        print("注意:")
        for warning in inspection.warnings:
            print(f"  - {warning}")


def _platforms(value: str) -> tuple[str, ...]:
    if value == "both":
        return ("codex", "claude")
    return (value,)


def _repository_targets(raw_target: str, *, recursive: bool) -> list[Path]:
    target = Path(raw_target).expanduser()
    if not target.is_dir():
        raise ValueError(f"ディレクトリがありません: {target}")
    if recursive:
        roots = discover_git_roots(target)
        if not roots:
            raise ValueError(f"Git リポジトリが見つかりません（探索深さ: 3）: {target.resolve()}")
        return roots
    try:
        return [git_root(target)]
    except ValueError as exc:
        nested = discover_git_roots(target)
        if nested:
            examples = ", ".join(str(path) for path in nested[:3])
            suffix = " ..." if len(nested) > 3 else ""
            raise ValueError(
                f"対象自体は Git リポジトリではありません: {target.resolve()}。"
                f"配下に {len(nested)} 件見つかりました ({examples}{suffix})。--recursive を指定してください"
            ) from exc
        raise


def command_inspect(args: argparse.Namespace) -> int:
    try:
        targets = _repository_targets(args.target, recursive=args.recursive)
    except (OSError, ValueError) as exc:
        print(f"harness-kit: {exc}", file=sys.stderr)
        return 2
    inspections = [inspect_repository(target) for target in targets]
    if args.json:
        output: dict[str, Any]
        if args.recursive:
            output = {"repositories": [inspection.as_dict() for inspection in inspections]}
        else:
            output = inspections[0].as_dict()
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        for index, inspection in enumerate(inspections):
            if index:
                print()
            _print_inspection(inspection)
        if args.recursive:
            print(f"\n検出: {len(inspections)} リポジトリ")
    return 0


def _print_install_plan(plan: InstallPlan, *, dry_run: bool) -> None:
    print(f"対象: {plan.root}")
    if plan.changes:
        print("変更予定:" if dry_run else "変更:")
        for change in plan.changes:
            print(f"  + {change.path.relative_to(plan.root)} — {change.description}")
    else:
        print("ファイル変更はありません。")
    if plan.configure_hooks_path:
        prefix = "設定予定" if dry_run else "設定"
        print(f"  + git core.hooksPath={plan.configure_hooks_path} — {prefix}")
    for warning in plan.warnings:
        print(f"WARN: {warning}")
    for conflict in plan.conflicts:
        print(f"CONFLICT: {conflict}", file=sys.stderr)


def command_init(args: argparse.Namespace) -> int:
    try:
        targets = _repository_targets(args.target, recursive=args.recursive)
        plans = [
            build_install_plan(
                target,
                platforms=_platforms(args.platform),
                install_git_hook=not args.no_git_hook,
            )
            for target in targets
        ]
    except (OSError, ValueError) as exc:
        print(f"harness-kit: {exc}", file=sys.stderr)
        return 2

    for index, plan in enumerate(plans):
        if index:
            print()
        _print_install_plan(plan, dry_run=args.dry_run)
    if any(plan.conflicts for plan in plans):
        print("競合を解消してから再実行してください。既存ファイルは変更していません。", file=sys.stderr)
        return 2

    if args.dry_run:
        print("dry-run のため書き込みませんでした。")
        return 0
    try:
        for plan in plans:
            apply_install_plan(plan)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"harness-kit: 導入中に失敗しました: {exc}", file=sys.stderr)
        return 2
    print(f"導入が完了しました（{len(plans)} リポジトリ）。")
    print("次: 各リポジトリで python3 .harness/harness.py doctor")
    print("次: 各リポジトリで python3 .harness/harness.py check full")
    if "codex" in _platforms(args.platform):
        print("Codex CLI では /hooks を開き、プロジェクト Hook をレビューして信頼してください。")
    return 0


def _print_audit(report: dict[str, Any]) -> None:
    print(f"対象: {report['target']}")
    for item in report["checks"]:
        print(f"[{item['status'].upper()}] {item['name']}: {item['detail']}")
    summary = report["summary"]
    print(f"結果: pass={summary['pass']} warn={summary['warn']} fail={summary['fail']}")


def command_audit(args: argparse.Namespace) -> int:
    try:
        targets = _repository_targets(args.target, recursive=args.recursive)
        reports = [audit_repository(target) for target in targets]
    except (OSError, ValueError) as exc:
        print(f"harness-kit: {exc}", file=sys.stderr)
        return 2
    if args.json:
        if args.recursive:
            summary = {
                status: sum(report["summary"][status] for report in reports)
                for status in ("pass", "warn", "fail")
            }
            output: dict[str, Any] = {
                "target": str(Path(args.target).expanduser().resolve()),
                "repositories": reports,
                "summary": summary,
            }
        else:
            output = reports[0]
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        for index, report in enumerate(reports):
            if index:
                print()
            _print_audit(report)
        if args.recursive:
            failures = sum(report["summary"]["fail"] for report in reports)
            print(f"\n合計: repositories={len(reports)} fail={failures}")
    return 1 if any(report["summary"]["fail"] for report in reports) else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="harness-kit",
        description="既存 Git リポジトリへ決定論的な Coding Agent ハーネスを導入します。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser("inspect", help="言語と既存チェックを読み取り専用で検出")
    inspect_parser.add_argument("target", nargs="?", default=".")
    inspect_parser.add_argument("--json", action="store_true", help="JSON で出力")
    inspect_parser.add_argument("--recursive", action="store_true", help="配下の Git リポジトリをまとめて検出")
    inspect_parser.set_defaults(handler=command_inspect)

    init_parser = subparsers.add_parser("init", help="Harness を安全にマージして導入")
    init_parser.add_argument("target", nargs="?", default=".")
    init_parser.add_argument("--platform", choices=("both", "codex", "claude"), default="both")
    init_parser.add_argument("--dry-run", action="store_true", help="変更計画だけ表示")
    init_parser.add_argument("--no-git-hook", action="store_true", help="Git pre-commit と core.hooksPath を変更しない")
    init_parser.add_argument("--recursive", action="store_true", help="配下の Git リポジトリへまとめて導入")
    init_parser.set_defaults(handler=command_init)

    audit_parser = subparsers.add_parser("audit", help="導入済み Harness の構造を監査")
    audit_parser.add_argument("target", nargs="?", default=".")
    audit_parser.add_argument("--json", action="store_true", help="JSON で出力")
    audit_parser.add_argument("--recursive", action="store_true", help="配下の Git リポジトリをまとめて監査")
    audit_parser.set_defaults(handler=command_audit)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
