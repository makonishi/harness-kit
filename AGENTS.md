# Repository guidance

- 実装は `src/harness_kit/`、CLI 入口は `bin/harness-kit` にある。
- 導入先へコピーされるランタイムの正本は `src/harness_kit/runtime.py`。標準ライブラリ以外へ依存させない。
- 検出規則は `src/harness_kit/detect.py`、導入時のマージ規則は `src/harness_kit/install.py` にある。
- 設計判断は `docs/adr/` を参照し、変更する判断は既存 ADR を書き換えず新しい ADR で置換する。
- 変更中は `python3 .harness/harness.py check fast`、完了前は `python3 .harness/harness.py check full` を実行する。
- 最低限 `python3 -m unittest discover -s tests -t . -v` を通す。
- 既存ファイルを黙って上書きする挙動、対象リポジトリ外への書き込み、外部依存の追加は禁止。

<!-- harness-kit:start -->
## Harness

- 作業開始時に `python3 .harness/harness.py session` で状態を確認する。
- 設計判断は `docs/adr/`、実行する検証は `.harness/config.json` を参照する。
- 変更中は `python3 .harness/harness.py check fast`、完了前は `python3 .harness/harness.py check full` を実行する。
- 一度に一つのスコープへ集中し、テスト結果を完了の根拠にする。
- Hook やチェックを迂回・弱体化しない。ガードレール変更が目的なら ADR と検証を同時に更新する。
<!-- harness-kit:end -->
