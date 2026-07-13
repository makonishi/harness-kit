from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


STAGES = ("fast", "pre_commit", "stop", "full")


@dataclass(frozen=True)
class Inspection:
    target: Path
    project_name: str
    stacks: tuple[str, ...]
    checks: dict[str, list[dict[str, Any]]]
    adr_directory: str
    warnings: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "target": str(self.target),
            "project_name": self.project_name,
            "stacks": list(self.stacks),
            "checks": self.checks,
            "adr_directory": self.adr_directory,
            "warnings": list(self.warnings),
        }


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _patterns(*values: str) -> list[str]:
    return list(values)


def _add(
    checks: dict[str, list[dict[str, Any]]],
    stages: tuple[str, ...],
    *,
    name: str,
    run: str,
    when_changed: list[str],
    timeout: int,
    kind: str = "check",
) -> None:
    item = {
        "name": name,
        "run": run,
        "when_changed": when_changed,
        "timeout_seconds": timeout,
        "kind": kind,
    }
    for stage in stages:
        if not any(existing["run"] == run for existing in checks[stage]):
            checks[stage].append(dict(item))


def _package_runner(target: Path, package_json: dict[str, Any]) -> tuple[str, str | None]:
    runners = {"pnpm": "pnpm run", "yarn": "yarn", "bun": "bun run", "npm": "npm run"}
    declared = str(package_json.get("packageManager", "")).split("@", 1)[0]
    if declared in runners:
        return runners[declared], None

    detected: list[str] = []
    if (target / "pnpm-lock.yaml").exists():
        detected.append("pnpm")
    if (target / "yarn.lock").exists():
        detected.append("yarn")
    if (target / "bun.lock").exists() or (target / "bun.lockb").exists():
        detected.append("bun")
    if (target / "package-lock.json").exists() or (target / "npm-shrinkwrap.json").exists():
        detected.append("npm")
    if len(detected) <= 1:
        selected = detected[0] if detected else "npm"
        return runners[selected], None

    execution_text = "\n".join(
        _read_text(target / name)
        for name in ("Makefile", "Dockerfile", "compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")
    )
    mentioned = [manager for manager in detected if re.search(rf"\b{re.escape(manager)}\b", execution_text)]
    selected = mentioned[0] if len(mentioned) == 1 else detected[0]
    warning = f"複数の Node.js lockfile ({', '.join(detected)}) を検出しました。実行入口から {selected} を選択したため、不要な lockfile を整理してください。"
    return runners[selected], warning


def _python_runner(target: Path) -> str:
    if (target / "uv.lock").exists():
        return "uv run "
    if (target / "poetry.lock").exists():
        return "poetry run "
    return ""


def _make_targets(target: Path) -> set[str]:
    text = _read_text(target / "Makefile")
    return set(re.findall(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", text, flags=re.MULTILINE))


def _adr_directory(target: Path) -> str:
    candidates = ("docs/adr", "doc/adr", "docs/decisions", "adr")
    for candidate in candidates:
        if (target / candidate).is_dir():
            return candidate
    return "docs/adr"


def inspect_repository(target: Path) -> Inspection:
    target = target.expanduser().resolve()
    checks: dict[str, list[dict[str, Any]]] = {stage: [] for stage in STAGES}
    stacks: list[str] = []
    warnings: list[str] = []

    make_targets = _make_targets(target)
    make_patterns = _patterns("Makefile", "**/*")
    make_capabilities: set[str] = set()

    def first_make_target(*names: str) -> str | None:
        return next((name for name in names if name in make_targets), None)

    for capability, names, stages, timeout, kind in (
        ("format", ("format-check", "format_check", "check-format"), ("fast", "pre_commit", "full"), 180, "check"),
        ("lint", ("lint",), ("fast", "pre_commit", "full"), 180, "check"),
        ("typecheck", ("typecheck", "type-check", "check-types"), ("fast", "pre_commit", "full"), 300, "check"),
        ("e2e", ("e2e", "test-e2e", "test_e2e"), ("full",), 1200, "e2e"),
    ):
        selected = first_make_target(*names)
        if selected:
            make_capabilities.add(capability)
            _add(checks, stages, name=f"make-{selected}", run=f"make {selected}", when_changed=make_patterns, timeout=timeout, kind=kind)

    make_stop_target = first_make_target("test", "spec", "verify", "verify-local", "check")
    make_full_target = first_make_target("ci", "verify-local-full", "verify-full", "verify", "check", "test", "spec")
    if make_stop_target:
        _add(checks, ("stop",), name=f"make-{make_stop_target}", run=f"make {make_stop_target}", when_changed=make_patterns, timeout=1200)
    if make_full_target:
        _add(checks, ("full",), name=f"make-{make_full_target}", run=f"make {make_full_target}", when_changed=make_patterns, timeout=1800)

    has_bin_ci = (target / "bin/ci").is_file()
    if has_bin_ci:
        _add(checks, ("full",), name="project-ci", run="bin/ci", when_changed=_patterns("**/*"), timeout=1800)

    project_full = bool(make_full_target or has_bin_ci)

    def detected_stages(capability: str, stages: tuple[str, ...]) -> tuple[str, ...]:
        if capability in make_capabilities:
            return ()
        selected: list[str] = []
        for stage in stages:
            if stage == "full" and project_full:
                continue
            if stage == "stop" and capability == "test" and make_stop_target:
                continue
            selected.append(stage)
        return tuple(selected)

    def add_detected(
        capability: str,
        stages: tuple[str, ...],
        *,
        name: str,
        run: str,
        when_changed: list[str],
        timeout: int,
        kind: str = "check",
    ) -> None:
        selected = detected_stages(capability, stages)
        if selected:
            _add(checks, selected, name=name, run=run, when_changed=when_changed, timeout=timeout, kind=kind)

    package_json = _read_json(target / "package.json")
    scripts = package_json.get("scripts") if isinstance(package_json.get("scripts"), dict) else {}
    if (target / "package.json").exists():
        stacks.append("node")
        runner, package_warning = _package_runner(target, package_json)
        if package_warning:
            warnings.append(package_warning)
        js_patterns = _patterns(
            "**/*.js", "**/*.jsx", "**/*.mjs", "**/*.cjs", "**/*.ts", "**/*.tsx",
            "**/*.json", "package.json", "pnpm-lock.yaml", "yarn.lock", "package-lock.json",
        )
        script_groups = (
            ("format", ("format:check", "format-check", "check:format", "prettier:check"), ("fast", "pre_commit", "full"), 180, "check"),
            ("lint", ("lint",), ("fast", "pre_commit", "full"), 180, "check"),
            ("typecheck", ("typecheck", "type-check", "check:types"), ("fast", "pre_commit", "full"), 300, "check"),
            ("test", ("test", "test:unit", "test:jest"), ("stop", "full"), 900, "check"),
            ("build", ("build",), ("full",), 900, "check"),
            ("e2e", ("test:e2e", "e2e"), ("full",), 1200, "e2e"),
        )
        for capability, names, stages, timeout, kind in script_groups:
            selected = next((name for name in names if name in scripts), None)
            if not selected:
                continue
            body = str(scripts[selected])
            if selected == "test" and "no test specified" in body.lower():
                continue
            add_detected(
                capability,
                stages,
                name=f"node-{selected.replace(':', '-')}",
                run=f"{runner} {selected}",
                when_changed=js_patterns,
                timeout=timeout,
                kind=kind,
            )

    gem_text = "\n".join((_read_text(target / "Gemfile"), _read_text(target / "Gemfile.lock")))
    if (target / "Gemfile").exists():
        stacks.append("ruby")
        ruby_patterns = _patterns("**/*.rb", "Gemfile", "Gemfile.lock", "*.gemspec", "**/*.rake")
        if re.search(r"\brubocop\b", gem_text, flags=re.IGNORECASE) or (target / ".rubocop.yml").exists():
            add_detected(
                "lint",
                ("fast", "pre_commit", "full"),
                name="ruby-rubocop",
                run="bundle exec rubocop",
                when_changed=ruby_patterns,
                timeout=300,
            )
        if re.search(r"\bsorbet\b", gem_text, flags=re.IGNORECASE):
            add_detected("typecheck", ("fast", "pre_commit", "full"), name="ruby-sorbet", run="bundle exec srb tc", when_changed=ruby_patterns, timeout=300)
        elif re.search(r"\bsteep\b", gem_text, flags=re.IGNORECASE):
            add_detected("typecheck", ("fast", "pre_commit", "full"), name="ruby-steep", run="bundle exec steep check", when_changed=ruby_patterns, timeout=300)
        if (target / "spec").is_dir() or re.search(r"\brspec\b", gem_text, flags=re.IGNORECASE):
            add_detected("test", ("stop", "full"), name="ruby-rspec", run="bundle exec rspec", when_changed=ruby_patterns, timeout=1200)
        elif (target / "test").is_dir() and (target / "bin/rails").exists():
            add_detected("test", ("stop", "full"), name="rails-test", run="bin/rails test", when_changed=ruby_patterns, timeout=1200)
        if re.search(r"\bbrakeman\b", gem_text, flags=re.IGNORECASE):
            add_detected("security", ("full",), name="rails-brakeman", run="bundle exec brakeman --no-pager", when_changed=ruby_patterns, timeout=600, kind="security")

    python_sources = "\n".join(
        _read_text(target / name)
        for name in ("pyproject.toml", "requirements.txt", "requirements-dev.txt", "uv.lock", "poetry.lock")
    )
    if (target / "pyproject.toml").exists() or (target / "requirements.txt").exists():
        stacks.append("python")
        runner = _python_runner(target)
        py_patterns = _patterns("**/*.py", "pyproject.toml", "requirements*.txt", "uv.lock", "poetry.lock")
        if re.search(r"\bruff\b", python_sources, flags=re.IGNORECASE):
            add_detected("lint", ("fast", "pre_commit", "full"), name="python-ruff", run=f"{runner}ruff check .", when_changed=py_patterns, timeout=180)
            add_detected("format", ("fast", "pre_commit", "full"), name="python-format", run=f"{runner}ruff format --check .", when_changed=py_patterns, timeout=180)
        if re.search(r"\bmypy\b", python_sources, flags=re.IGNORECASE):
            add_detected("typecheck", ("fast", "pre_commit", "full"), name="python-mypy", run=f"{runner}mypy .", when_changed=py_patterns, timeout=300)
        elif re.search(r"\bpyright\b", python_sources, flags=re.IGNORECASE):
            add_detected("typecheck", ("fast", "pre_commit", "full"), name="python-pyright", run=f"{runner}pyright", when_changed=py_patterns, timeout=300)
        if re.search(r"\bpytest\b", python_sources, flags=re.IGNORECASE):
            add_detected("test", ("stop", "full"), name="python-pytest", run=f"{runner}pytest", when_changed=py_patterns, timeout=900)
        elif (target / "tests").is_dir():
            python_command = f"{runner}python -m unittest discover -s tests" if runner else "python3 -m unittest discover -s tests"
            add_detected("test", ("stop", "full"), name="python-unittest", run=python_command, when_changed=py_patterns, timeout=900)

    if (target / "go.mod").exists():
        stacks.append("go")
        go_patterns = _patterns("**/*.go", "go.mod", "go.sum")
        add_detected("lint", ("fast", "pre_commit", "full"), name="go-vet", run="go vet ./...", when_changed=go_patterns, timeout=300)
        if any((target / name).exists() for name in (".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json")):
            add_detected("lint", ("fast", "pre_commit", "full"), name="go-golangci-lint", run="golangci-lint run", when_changed=go_patterns, timeout=300)
        add_detected("test", ("stop", "full"), name="go-test", run="go test ./...", when_changed=go_patterns, timeout=900)

    if (target / "Cargo.toml").exists():
        stacks.append("rust")
        rust_patterns = _patterns("**/*.rs", "Cargo.toml", "Cargo.lock")
        add_detected("format", ("fast", "pre_commit", "full"), name="rust-format", run="cargo fmt -- --check", when_changed=rust_patterns, timeout=180)
        add_detected("lint", ("pre_commit", "full"), name="rust-clippy", run="cargo clippy --all-targets --all-features -- -D warnings", when_changed=rust_patterns, timeout=600)
        add_detected("test", ("stop", "full"), name="rust-test", run="cargo test --all", when_changed=rust_patterns, timeout=1200)

    if not stacks:
        warnings.append("既知の言語スタックを検出できませんでした。導入後に .harness/config.json へチェックを追加してください。")
    if not checks["full"]:
        warnings.append("full チェックを検出できませんでした。完了条件を手動で設定してください。")
    if not any(item.get("kind") == "e2e" for item in checks["full"]):
        warnings.append("E2E チェックは未検出です。プロジェクトの実行面に合う決定論的 E2E を追加してください。")
    if any((target / name).exists() for name in ("compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")):
        warnings.append("Docker Compose を検出しました。生成されたコマンドがホスト実行かコンテナ実行かを .harness/config.json で確認してください。")

    return Inspection(
        target=target,
        project_name=target.name,
        stacks=tuple(stacks),
        checks=checks,
        adr_directory=_adr_directory(target),
        warnings=tuple(warnings),
    )
