# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## プロジェクトの現状

**MVP (v0.1) 実装済み。** units / overflow / solver / plan / openpyxl backend と
`Report.render`(入力検証と solver → backend の配線)まで揃い、テストも全て有効。
ここからの作業は MVP スコープ外の機能追加(README の「将来構想」)や品質改善が中心。
新しい API を足す前に、README.md の「API スケッチ」節が設計の意図の一次情報である点に注意。

**変更を頼まれたら、`develop` スキル(`.claude/skills/develop/SKILL.md`)に従い、仕様整理 → 計画 → 実装 → レビュー → PR
まで進める。** これはリポジトリの持ち主からの常設の指示で、変更の依頼には PR の作成までが含まれる。質問や調査だけの
依頼と、範囲を限った依頼(「計画だけ」「PR は不要」など)では、その範囲で止める。

機能の追加で直す場所の一覧、レイアウトの不具合の切り分け、紙での見え方の確認、リリースの手順は
[`docs/playbook.md`](docs/playbook.md) にある。**着手する前に、該当する節を読む。**
直す場所の一覧には、忘れても CI では見つからないものが多い。手順や直す場所が変わる変更では、この文書も直す。

## 開発コマンド

Nix + direnv 前提の環境。`.envrc` で `use flake` しているため、`direnv allow` 済みなら
devShell の Python(pydantic / openpyxl / fonttools / reportlab / pypdf / pytest / pytest-cov / mypy / ruff 入り)が自動で有効になる。
direnv を使わない場合は `nix develop` に入るか、`pip install -e ".[dev]"` する。

devShell の ruff / mypy は nixpkgs の版で、CI の版より古いことがある(CI で通るコードでも devShell の mypy だけが落ちる)。
**PR 前の検査は、`.venv` に `pip install -e ".[dev]"` した環境で行う。** devShell には `schemaxl` コマンドが無いので、
`python -m schemaxl` を使う。

```bash
scripts/check.sh             # PR を出す前の検査をすべて流す(CI の test ジョブと同じ)
pytest                       # テスト実行
pytest tests/test_solver.py  # 単一ファイル
pytest tests/test_solver.py::test_resolve_page_breaks_avoid_row  # 単一テスト
pytest --update-snapshots    # tests/snapshots(配置計画)を今の出力で書き換える
pytest --cov                 # カバレッジつき(全体 90% 未満で失敗)
coverage report --include='*/schemaxl/core/*' --fail-under=95      # core の閾値(CI と同じ)
coverage report --include='*/schemaxl/backends/*' --fail-under=85  # backends の閾値

ruff check .                 # lint
ruff format --check .        # フォーマット検証(CI と同じ)
ruff format .                # フォーマット適用
mypy                         # 型チェック(strict。packages=["schemaxl"] を対象)

# 依存の下限の版でのテスト。pyproject.toml の依存を変えたときに流す
uv venv --python 3.10 .venv/min
uv pip install --python .venv/min/bin/python --resolution lowest-direct -e ".[dev]"
.venv/min/bin/python -m pytest
```

CI(`.github/workflows/ci.yml`)は Python 3.10 / 3.11 / 3.12 / 3.13 で
`ruff check` → `ruff format --check` → `mypy` → `pytest --cov` → 層ごとのカバレッジ閾値
(core 95% / backends 85%)の順に回し、別ジョブで sdist / wheel のビルドと `twine check`、
`pyproject.toml` に書いた依存の下限の版でのテストを行う。
`mypy` は `strict = true`、`ruff` は `line-length = 100`。これらを緑にすることがマージ条件。
ruff / mypy はマイナーまで固定している(更新は Dependabot の PR 経由)。`flake.lock` を週 1 回更新するワークフローには
secret の `FLAKE_UPDATE_TOKEN` が要る。無いと、今のリポジトリの設定では PR を作れずに失敗する。

変更は `CHANGELOG.md` の Unreleased に追記する。リリースは `__version__` を上げて
`v<version>` タグを push する(`.github/workflows/release.yml` がタグと `__version__` の
一致を確かめてから Trusted Publishing で PyPI へ公開する)。

テストは units / overflow / solver(I/O レス)/ backend(読み戻し)/ render(E2E)
の各層に対応する。層をまたぐものとして、`tests/test_extreme.py` が境界の値(空文字・区切りの無い長い語など)を
流しても紙に収まることと、`PlacementPlan` が `tests/snapshots/` から変わっていないことを確かめる。レイアウトを意図して
変えたときは `--update-snapshots` で書き換え、差分が意図どおりかを読んでからコミットする。
solver 層のテストにファイル I/O や openpyxl を持ち込まないこと。

## アーキテクチャ

核となる設計判断は **「制約を解く純粋関数」と「紙に書き出す副作用」の分離**。
データは一方向に流れる:

```
Pydantic モデル(単一の真実)
  → solver(列幅・行高・改ページを解決)      ※純粋関数・I/O なし
  → PlacementPlan(どのセルに何を書くかの中間表現)  ※出力ライブラリ非依存の純データ
  → openpyxl / PDF backend(唯一の副作用境界)  ※レイアウト判断は一切しない
```

この分離を壊さないことが最重要:
- **solver 層(`core/solver.py`)にファイル I/O や openpyxl を持ち込まない。** 純粋性が
  `tests/test_solver.py` での I/O レス単体テストを成立させている。
- **backend(`backends/`)にレイアウト判断を書かない。** 幅・高さ・改ページ・折り返した後の行
  (`CellPlacement.lines`)はすべて solver が決定済みという前提で、`PlacementPlan` を機械的に写すだけ。
- **`PlacementPlan`(`core/plan.py`)を openpyxl・reportlab 非依存に保つ。** これがバックエンド差し替え
  (xlsx / PDF)の境界。

### 各モジュールの役割

| 層 | モジュール | 役割 |
| --- | --- | --- |
| モデル | `core/model.py` | `Layout` メタデータ、`Report` / `Table`、`parse_body`(`body` を表とその前後に分ける)、`Auto` / `Fill`、`render` エントリ |
| ブロック | `core/block.py` | 表の前後に置く `Text` / `KeyValue` / `Spacer` の宣言。`Table` は `core/model.py` |
| ページ | `core/page.py` | `Page` / `Margin`、用紙 `PaperSize`(`A4` 等)、ヘッダ / フッタの差し込みの解釈 |
| 単位 | `core/units.py` | `mm` / `pt` → `Length` 値オブジェクト(内部基準単位は pt 予定) |
| overflow | `core/overflow.py` | `Wrap` / `SplitBlock` / `Shrink` / `Truncate` と、クラス参照→インスタンスの `normalize` |
| solver | `core/solver.py` | `resolve_column_widths` / `resolve_row_heights` / `resolve_page_breaks` / `solve` |
| 静的検証 | `core/check.py` / `cli.py` | 最悪ケースの行を合成して `solve` に通す `check`。CLI は表示と終了コードのみ |
| 事前検査 | `core/profile.py` | 実データを `render` と同じ検証・`solve` に通し、問題を行番号つきで集める `profile`。判定の基準を独自に書かない |
| DB との突き合わせ | `core/database.py` | DB の列の長さの検索結果と `max_length` を比べる `check_db`。DB には接続しない |
| 仕様書 | `core/docs.py` | 宣言 → Markdown。`Layout` に項目を足したら `_ITEMS` にも足す |
| 書式 | `core/style.py` | `HeaderStyle` と、配置・罫線・背景色の指定の検査(出力ライブラリ非依存) |
| セル値 | `core/values.py` | 値 → `CellValue`(plan に載せる JSON 安全な値・種別・`number_format`・幅計測用の表示文字列) |
| 計画 | `core/plan.py` | `PlacementPlan`(`CellPlacement` / `PageBreak`) |
| 計測器 | `fonts.py` | `FontMetricsMeasurer`(fontTools。ファイルを読むので core に置かない) |
| テスト用の部品 | `testing/` | 利用者にも公開する `extreme_rows`(極端な値の行)と、pytest の fixture `plan_snapshot`。pytest を import するのは `pytest_plugin.py` だけ |
| backend | `backends/base.py` | `Backend` プロトコル(`write(plan, path)`。openpyxl 非依存) |
| backend | `backends/openpyxl_backend.py` | `write_xlsx(plan, path)` / `OpenpyxlBackend` |
| backend | `backends/pdf_backend.py` | `PdfBackend(*fonts)`(reportlab は extra なので関数の中で import する) |

### ドメインの中心概念

- **データ制約とレイアウト制約を型の隣に同居させる。** `Annotated[str, Field(max_length=30),
  Layout(header="児童名", width=Auto(), overflow=Wrap())]` のように、Pydantic の `Field`
  (データ制約)と `schemaxl` の `Layout`(レイアウト制約)を 1 つの型注釈に並べる。これが
  「単一の真実」であり、将来の静的検証(`max_length` と列幅の突き合わせ)の土台。
- **行モデルは `Report[RowT]` のジェネリクスから推論する。** `Table(bind=...)` は明示したい
  ときだけ。同じ情報を二度書かせない設計なので、推論経路を壊さないこと。
- **`render` の入力契約**(`core/model.py` の `RowInput`):dict のリスト(キー→フィールド名)
  か、Sequence のリスト(モデルのフィールド宣言順で位置マップ。`duckdb.fetchall()` 由来の
  タプル列がこれ)。どちらも内部で行モデルへ変換し Pydantic 検証を通してからレンダリングする。
- **シートの行は上から「表の前のブロック → ヘッダ → データ → 合計 → 表の後のブロック」。** ヘッダは
  1 行目とは限らない(`PlacementPlan.header_first_row`)。表は 1 帳票に 1 つだけで、列幅は表が決める。
  表の前のブロックは最初のデータ行と同じページに置く。
- **データ 1 行がシートの 1 行とは限らない。** `SplitBlock` の行は、縦の結合やページの境目で複数の行に分かれる。
  シートの行からデータの行を求めるときは、計算せず `solve_rows` の対応を使う。
  縦に結合したセルは先頭の行だけが載っているので、`CellPlacement.row` で引く。
- **overflow は「収まらないとき」の戦略。** `Wrap()`(折り返して行高を伸ばす)/
  `Shrink(min_pt=...)`(フォント縮小、下限あり)。引数なし戦略はクラス参照でも受け付け、
  `overflow.normalize` で必ずインスタンスへ正規化してから solver が参照する。

## スコープの目安

MVP (v0.1) のスコープは README の Roadmap に定義済み(単一 `Table` / `Wrap` + `Shrink` /
A4 縦・自動改ページ / ヘッダ繰り返し / openpyxl)で、実装済み。これを超える機能は
README の「将来構想」に列挙されたものから、設計意図(API スケッチ)と整合する形で足す。
