# Changelog

このプロジェクトの主な変更を記録する。形式は [Keep a Changelog](https://keepachangelog.com/ja/1.1.0/)、
バージョンは [PEP 440](https://peps.python.org/pep-0440/) に従う。

各 PR は `Unreleased` に追記し、リリース時に `v<version>` の見出しへ移す
(タグ `v<version>` と `schemaxl.__version__` が一致しないとリリースワークフローが止まる)。

## [Unreleased]

### Added

- 開発の手順をまとめた `docs/playbook.md`(機能の追加で直す場所の一覧、不具合の調査、印刷の確認、リリース)
- Claude Code 用の `develop` スキルと `change-reviewer` エージェント。変更の依頼を、仕様整理・計画・実装・レビュー・PR の順に
  進める
- PR を出す前の検査をまとめた `scripts/check.sh`
- 公開する名前の import と `__all__` の食い違いを見つけるテスト

## [0.1.0]

最初の公開版。Changed と Fixed は、公開していない開発版 0.1.0.dev0 からの違い。

### Added

- overflow 戦略 `SplitBlock`: `Wrap` と同じように折り返し、1 ページに入らない行だけを次のページに続ける
  (表の前のブロックの下に入らない最初の行は、1 ページに入る高さでも続ける)。Excel の行の高さの上限(409pt)を
  超える行は、縦に結合したセルで書く。使った表では、データ行のセルも `CellPlacement.row_span` が
  2 以上になりうるので、自作の `Backend` は縦の結合に対応する必要がある(#15)
- `schemaxl.check_db`: DB の列の長さ(`information_schema.columns` の検索結果)と、行モデルの `max_length` を突き合わせ、
  DB にある値で `render` が失敗しうる列を見つける。DB には接続しない(#18)
- `schemaxl.testing`: 利用する側の帳票のテスト用の部品。`extreme_rows(行モデル)` が宣言から境界の値の行を作り、
  pytest の fixture `plan_snapshot` が配置計画を保存済みのものと突き合わせる。fixture は `conftest.py` で
  `schemaxl.testing.pytest_plugin` を指定したときだけ有効になる(#18)
- 表の前後のブロック: `Report.body` に `Text` / `KeyValue` / `Spacer` と `Table` を並べると、上から順に積む。
  `KeyValue` の値は `render(..., info={...})` で渡す(#16)
- 合計行: `Layout(total="sum")` と `Table(total_label=...)`(#16)
- `PlacementPlan.header_first_row`: 各ページで繰り返す行の始まり。自作の `Backend` は、1 行目からと決め打ちせず
  この値から `header_rows` 行を繰り返す必要がある(#16)
- `schemaxl.profile`: 実データを書き出す前に調べ、制約違反・書けない値・見切れを、行番号と件数つきでまとめて返す(#18)
- `schemaxl docs`(CLI)と `schemaxl.docs`: 宣言から帳票の仕様書(Markdown)を作る(#19)
- `Page`: 用紙(`A3` / `A4` / `B5` / `Letter`)、辺ごとの余白(`Margin`)、ヘッダ / フッタとページ番号の指定。
  `A4(orientation=..., margin=...)` もそのまま使える(#11)
- `Page(slack=...)`: プリンタやフォントの違いで少し大きく描かれても改ページがずれないよう、本文を控えめに
  割り付ける遊びの指定
- レイアウト警告 `narrow_margin`: 余白が 5mm より狭い、またはヘッダ / フッタの文字が用紙の端から 5mm 以内に
  あると、`render` と `schemaxl check` で知らせる。`render(strict=True)` でも止めないが、
  `schemaxl check --strict` は終了コード 1 になる(`margin` を省いた帳票も対象)
- `PdfBackend`: Excel を通さずに PDF を直接書き出すバックエンド(`pip install "schemaxl[pdf]"`)。渡した
  TrueType フォントを埋め込む(#17)
- `CellPlacement.lines`(折り返しと表示書式を適用した後の、描く文字の行)と `PlacementPlan.line_height`(#17)
- `FontMetricsMeasurer`: フォントファイルの文字幅で測る計測器(`pip install "schemaxl[fonts]"`)(#13)
- `Table(font=...)`: 表全体のフォント名の指定(#13)
- `Table(line_height=...)`: 1 行の高さ(フォントサイズに対する比)の指定
- `schemaxl check`(CLI)と `schemaxl.check`: データなしで、宣言だけから紙に収まらない構成を検出する(#14)
- 書式の宣言: `Layout` の `align` / `valign` / `bold`、`Table` の `header_style`(`HeaderStyle`)と `border`(#10)
- overflow 戦略 `Truncate`: 収まる位置で切り詰めて省略記号を付す(#15)
- `Report.plan`、`Report.render` の `measure` / `backend` / `sheet_name`、`Backend` プロトコル(#12)
- `Layout.number_format`: Excel の表示書式の指定(#9)
- CI でカバレッジを計測し、層ごとの閾値(core 95% / backends 85%)を課す
- CI で sdist / wheel をビルドし `twine check` を通す
- `v*` タグの push で PyPI へ公開するリリースワークフロー(Trusted Publishing)
- Dependabot(pip / GitHub Actions)と、`flake.lock` の週次更新ワークフロー
- PR テンプレートと issue テンプレート(不具合報告 / 機能要望)

### Changed

- 対応する Pydantic の下限を 2.0 から 2.1 に上げた。2.0.0〜2.0.2 は `max_length` を文字数ではなくバイト数で数え、
  `max_length=5` に「山田」を渡しただけで検証エラーになる
- `PlacementPlan.column_widths` を Excel の列幅単位から pt に変えた。plan の長さはすべて pt になり、Excel の単位へは
  openpyxl バックエンドが変換する。書き出される xlsx は変わらない。plan を直接読み書きしているコードと、自作の
  `Backend` は、列幅を pt として扱うように直す必要がある(#17)
- 数値・日付・論理値を文字列ではなくモデルの型のまま書き出す。Excel が保てない値(有効桁が 15 桁を
  超えて下の桁が失われる整数、1900 年より前の日付、Excel の数値の範囲外の数)は文字列で書き、
  `Truncate` でも切り詰めない。NaN・無限大は `ValueError` にする(#9)
- `overflow` を宣言していない `Fill` 列で、文字(ヘッダと `total_label` を含む)が列幅に収まらないときも
  レイアウト警告にする。これまでは見切れたまま黙って書き出していた。`render(strict=True)`(既定)では
  `LayoutError` になるので、列に `Wrap` / `Shrink` / `Truncate` を付けるか、`strict=False` で書き出す
- 書式の無い `Decimal` で、Excel の標準表示だと下の桁が丸められる値(1234567890.12 など)に、桁を残す
  書式を付ける。見た目が変わり、列が少し広がる。`float` は標準表示(有効 11 桁)のまま(#17)
- 既定の計測器が、直前の文字に重なる結合文字(分かれた濁点など)の幅を数えないようにした。`Wrap` の
  折り返しも、その途中では分けない(#17)
- 数値・日付が列幅に収まらないときは、`overflow` を宣言していない列でもレイアウト警告にする(#9)
- dev 依存の ruff / mypy をマイナーバージョンまで固定した(更新は Dependabot の PR 経由)
- 警告・例外の文面にセルの値を載せず、行・列・フィールド名・超過量で示す(ログへの個人情報の漏れを防ぐ)

### Fixed

- 行の高さを Excel の標準の行と同じ比率(11pt の文字で 15pt)にし、日本語の下端が欠けるのを直した。
  1 ページに入る行数は 1 割ほど減る
- 改行を含む文字列で、`Wrap` 列の行の高さが足りず、下の行が警告なしで見切れていたのを直した。改行ごとに行を
  分けて数え、列幅は一番長い行で決める
- Excel の行の高さの上限(409pt)を超える行を `LayoutError` にする。これまでは、ページに収まれば
  そのまま書き出していた
- 列幅の合計が印字可能幅ちょうどの帳票(`Fill` 列がある場合など)で、右端の列が別のページに出るのを直した。
  列幅の換算を印刷時の幅に合わせ、これまでより約 6% 狭い値を書く(#13)
- セルの左右の余白を列幅の計算に入れた。内容に合わせた列で、文字の端が欠けたり予定外に折り返したりするのを
  防ぐ。`Auto` 列は内容のぶんより少し広くなり、`max` を付けた列は折り返し・縮小が少し早く始まる(#13)
- `Wrap` の列が狭すぎて 1 文字も入らないとき、レイアウト警告にする。これまでは警告なしで見切れていた
- `=` で始まる文字列や `#N/A` が Excel の数式・エラー値として書き出されていたのを、文字列として書く。
  外部から受け取ったデータが数式として実行されるのを防ぐ(#29)
- Excel に書けない文字(制御文字など)を含む値・ヘッダ・シート名を、位置と文字の番号を示す `ValueError` に
  する。これまでは例外の文面に値が出るか、開けないファイルができていた
- 書き出したセルからフォント名が消えていたのを直し、Excel の標準フォントのままにする
- シート名の検査で出す例外の文面に、シート名そのものを載せない
- 未対応の `break_inside="auto"` を黙って無視せず `ValueError` にする(#4)
- ヘッダだけでページに収まらない帳票を `LayoutError` にする
- 列幅の合計が印字可能幅とちょうど等しいとき、丸め誤差で `LayoutError` になっていたのを直す
- `Length` の等価比較とハッシュが単位に依存していたのを直し、NaN・無限大を拒否する(#7)

## [0.1.0.dev0]

### Added

- MVP: 単一 `Table` の帳票、overflow 戦略 `Wrap` / `Shrink`、A4 縦・自動改ページ
  (`break_inside="avoid_row"`)、ヘッダ行の各ページ繰り返し、openpyxl バックエンド
