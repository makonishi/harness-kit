# Harness Kit

既存の開発リポジトリへ、Coding Agent が自分の変更を機械的に検証できる最小ハーネスを安全に追加するためのキットです。特定の会社・言語・リポジトリ構成には依存しません。

[Harness Engineering ベストプラクティスの記事](https://nyosegawa.com/posts/harness-engineering-best-practices-2026/)にある「プロンプトではなく仕組みで品質を強制する」という考え方を、次の実行可能な部品にしています。

- 50行以下を目安にしたポインタ型 `AGENTS.md` と `CLAUDE.md`
- 既存のテスト・リンター・型チェックを束ねる `.harness/config.json`
- Codex / Claude Code の品質ループと完了ゲート
- 既知の危険操作と検証迂回を拒否する安全性ゲート
- Git pre-commit による即時フィードバック
- 決定理由を残す ADR

## 使い方

このリポジトリをクローンした場所から実行します。対象パスは例であり、任意の Git リポジトリを指定できます。

```bash
# まずは読み取り専用で検出結果を確認
./bin/harness-kit inspect dir-name

# 書き込まれる内容を確認
./bin/harness-kit init --dry-run dir-name

# Codex と Claude Code の両方に対応するハーネスを導入
./bin/harness-kit init dir-name

# 導入結果を機械的に検証
./bin/harness-kit audit dir-name
cd dir-name
python3 .harness/harness.py install-git-hook
python3 .harness/harness.py doctor
```

`init` は既存の `AGENTS.md`、`CLAUDE.md`、`.codex/hooks.json`、`.claude/settings.json` を消しません。Markdown には管理ブロックを追記し、JSON には不足している Hook だけを追加します。キット管理ファイルと同名の未知のファイルがある場合は上書きせず停止します。

Git の `core.hooksPath` はクローン間で共有されないため、新しいクローンでは `python3 .harness/harness.py install-git-hook` を一度実行します。`init` を実行したクローンでは自動設定済みです。

片方のエージェントだけを使う場合は `--platform codex` または `--platform claude` を指定します。Git hook をまだ有効にしたくない場合は `--no-git-hook` を指定できます。

### 複数リポジトリを含むワークスペース

指定したディレクトリ自体が Git リポジトリではなく、その配下に複数の Git リポジトリがある場合は `--recursive` を使います。たとえば `hoge` 配下に `fuga` と `foo` が別々の Git リポジトリとして置かれている構成です。

```bash
./bin/harness-kit inspect --recursive hoge
./bin/harness-kit init --recursive --dry-run hoge
./bin/harness-kit init --recursive hoge
./bin/harness-kit audit --recursive hoge
```

最大3階層まで探索します。`init --recursive` は全リポジトリの計画を先に検証し、既存ファイルとの競合が1件でもあれば、どのリポジトリにも書き込みません。個別に制御したい場合はワークスペースではなく各 Git リポジトリのパスを指定してください。

## 導入されるもの

| パス | 役割 |
| --- | --- |
| `AGENTS.md` | ビルド・検証・ADRへの短いルーティング指示 |
| `CLAUDE.md` | Claude Code から `AGENTS.md` を共有するポインタ |
| `.harness/config.json` | 検出したチェック、保護対象、Hook 動作の設定 |
| `.harness/harness.py` | 外部依存なしでチェックとポリシーを実行するランタイム |
| `.codex/hooks.json` | Codex の PreToolUse / PostToolUse / Stop Hooks |
| `.claude/settings.json` | Claude Code の同等 Hooks |
| `docs/adr/*-adopt-harness-kit.md` | 導入理由と検証方法を固定する ADR |
| Git `pre-commit` | `check pre-commit` をコミット直前に強制 |

Codex のプロジェクト Hook は信頼済みリポジトリで読み込まれ、初回または変更後にレビューが必要です。Codex CLI の `/hooks` で内容を確認して信頼してください。

エージェント Hook とローカル Git hook は早いフィードバックと事故防止のための防御層であり、完全なセキュリティ境界ではありません。マージ時の保証が必要なチェックは `python3 .harness/harness.py check full` を既存 CI の必須ジョブに追加し、ブランチ保護と組み合わせてください。

## 自動検出

現在は Node.js/TypeScript、Ruby/Rails、Python、Go、Rust、および `Makefile` の代表的な検証コマンドを検出します。検出結果は提案であり、導入後の `.harness/config.json` が最終的な真実です。

`.harness/config.json` と Hook 定義は、エージェントが検証を弱めて通過することを防ぐため既定で保護されます。チェック構成を変えるときは人間が差分をレビューして編集し、その後に `doctor` と `check full` を実行してください。

```json
{
  "checks": {
    "fast": [
      {
        "name": "lint",
        "run": "bundle exec rubocop",
        "when_changed": ["**/*.rb"],
        "timeout_seconds": 120
      }
    ],
    "pre_commit": [],
    "stop": [],
    "full": []
  }
}
```

- `fast`: ファイル編集後の短いフィードバックループ
- `pre_commit`: Git commit の直前
- `stop`: エージェントが完了を宣言する直前
- `full`: CI や手動の最終検証

CI では依存関係とサービスを準備した後に、次の1行を既存ジョブへ追加します。

```bash
python3 .harness/harness.py check full
```

汎用キットからプロジェクト固有の DB、ブラウザ、秘密情報を安全に準備することはできないため、CI ファイルそのものは自動生成しません。

## ランタイムの操作

```bash
python3 .harness/harness.py session
python3 .harness/harness.py check fast
python3 .harness/harness.py check pre-commit
python3 .harness/harness.py check stop
python3 .harness/harness.py check full
python3 .harness/harness.py doctor
python3 .harness/harness.py install-git-hook
```

`session` は作業ディレクトリ、ブランチ、差分、最近のコミットを構造化して表示します。セッションをまたぐ説明文書を増やす代わりに、Git と実行可能なチェックから現在状態を復元するための入口です。

## このリポジトリの開発

```bash
./bin/harness-kit inspect .
python3 -m unittest discover -s tests -t . -v
python3 .harness/harness.py doctor
python3 .harness/harness.py check full
```

設計判断は [`docs/adr/`](docs/adr/) に記録します。ランタイムは導入先へ単一ファイルとしてコピーされるため、`src/harness_kit/runtime.py` は Python 標準ライブラリ以外へ依存させません。

## 原典と仕様

- [Harness Engineering ベストプラクティス](https://nyosegawa.com/posts/harness-engineering-best-practices-2026/)
- [OpenAI Codex: AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
- [OpenAI Codex: Hooks](https://learn.chatgpt.com/docs/hooks)
- [Claude Code: Hooks](https://code.claude.com/docs/en/hooks)
