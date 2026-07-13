# ADR-0001: リポジトリローカルのハーネスを安全に配布する

- Status: Accepted
- Date: 2026-07-14

## Context

Harness Engineering の原則を複数の開発リポジトリへ適用したい。導入先は Ruby、Node.js、Python などが混在し、既存の `AGENTS.md`、Hooks、Git hook を持つ可能性がある。特定リポジトリ向けのファイルコピーでは再利用できず、無条件上書きは既存ガードレールを破壊する。

## Decision

- Python 標準ライブラリだけで動く `harness-kit` CLI を配布する。
- 導入先を検査し、既存のプロジェクトコマンドを `.harness/config.json` に接続する。
- Markdown はマーカー付きブロック、JSON Hooks は構造的マージで追加する。
- 導入先ランタイムは `.harness/harness.py` の単一ファイルとし、キット本体への実行時依存を持たせない。
- 未知の同名ファイル、壊れた JSON、リポジトリ外の Hook パスは自動上書きしない。
- Git 管理されていないワークスペースでは、配下の各 Git ルートを検出し、全計画に競合がないことを確認してからまとめて導入する。
- CI はプロジェクト固有のセットアップを必要とするため生成せず、既存 CI から `check full` を呼ぶ。

## Consequences

- クローン後のキットだけで、任意のローカル Git リポジトリへ導入できる。
- 複数リポジトリを含むワークスペースにも同じ操作を適用できる。
- 検出されたコマンドは安全な初期値であり、導入先でレビューする必要がある。
- 新しい言語や既存 Hook 管理方式への対応は、検出規則とマージ規則のテストを追加して拡張する。

## Verification

```bash
python3 -m unittest discover -s tests -t . -v
python3 .harness/harness.py doctor
python3 .harness/harness.py check full
```

<!-- harness-kit:adr -->
