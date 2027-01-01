# 開発プレイブック

schemaxl を変更するときの手順を、作業の種類ごとにまとめる。設計の規則と各モジュールの役割は
[CLAUDE.md](../CLAUDE.md)、API の意図は [README](../README.md) の「API スケッチ」節にあり、ここでは繰り返さない。

| やりたいこと | 読む節 |
| --- | --- |
| Claude Code に任せる | [AI に任せる](#ai-に任せる) |
| 環境を作る・PR を出す | [1. 共通の流れ](#1-共通の流れ) |
| `Layout` の項目、overflow 戦略、ブロック、backend、警告を足す | [2. 機能を足す](#2-機能を足す) |
| 見切れ・改ページのずれなどを直す | [3. レイアウトの不具合を直す](#3-レイアウトの不具合を直す) |
| スナップショットのテストが落ちた | [4. 配置計画が変わったとき](#4-配置計画が変わったとき) |
| 印刷結果を確かめる | [5. 紙での見え方を確かめる](#5-紙での見え方を確かめる) |
| Dependabot の PR や `flake.lock` を扱う | [6. 依存を更新する](#6-依存を更新する) |
| PyPI に公開する | [7. リリースする](#7-リリースする) |
| CI が落ちた | [8. CI が落ちたとき](#8-ci-が落ちたとき) |

## AI に任せる

Claude Code にふつうに変更を頼むか、`/develop <やりたいこと、または Issue の番号>` と入力すると、次の順に PR まで進む。
手順は [`.claude/skills/develop/SKILL.md`](../.claude/skills/develop/SKILL.md) にある。

| 段階 | すること | 残るもの |
| --- | --- | --- |
| 仕様整理 | 書き方・境界の動き・やらないこと・完了条件を決める | 作業メモ(`.claude/work/`。git の対象外) |
| 計画 | この文書の表を行ごとに「直す / 直さない」に分け、完了条件にテストを対応させる | 作業メモ |
| 実装 | テストを先に書き、PR 前の検査を通す | コミット |
| レビュー | 実装とは別のエージェント(`change-reviewer`)が、動かして不具合を探す。見つかれば直して繰り返す | 作業メモ |
| PR | 仕様・決めたこと・確かめていないことを書く | PR |

途中で聞かれるのは、公開 API の形や既存の出力が変わる判断だけ。マージとリリースは人が行う。途中で止めたいときは
「計画だけ」のように範囲を書く。

## 1. 共通の流れ

### 環境

普段の編集とテストは Nix の devShell(`direnv allow` か `nix develop`)でよい。ただし ruff と mypy の版は
nixpkgs で決まり、`pyproject.toml` の固定(CI が使う版)より古いことがある。そのときは、CI で通るコードでも
devShell の mypy だけが落ちる。**PR 前の検査は、CI と同じ入れ方をした venv で行う。**

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

devShell には `schemaxl` コマンドが入らない。代わりに `python -m schemaxl` を使う。

### 着手する前に

- README の「将来構想」と Issues に、同じ話が無いかを見る。
- 変更がどの層のものかを決める。紙にどう置くかを決めるのは solver、決まったものを写すのが backend。
  backend で位置や大きさを決めたくなったら、その判断を solver に移して `PlacementPlan` に載せる。
- 既存の帳票の出力が変わるかを考える。変わるなら、PR の「後方互換」と CHANGELOG の Changed に書く。

### PR を出す前の検査

CI(`.github/workflows/ci.yml`)の `test` ジョブと同じ内容。1 分ほどで終わる。

```bash
ruff check . && ruff format --check . \
  && mypy && mypy --python-version 3.10 \
  && pytest --cov \
  && coverage report --include='*/schemaxl/core/*' --fail-under=95 \
  && coverage report --include='*/schemaxl/backends/*' --fail-under=85 \
  && schemaxl check examples.allergy_report:AllergyReport
```

`mypy --python-version 3.10` は CI の Python 3.10 のジョブの代わり。新しい Python では通り、3.10 だけで落ちる
ことがある(#33)。最後の `schemaxl check` は `unbounded` の warning を 1 件出すが、error が 0 件なら成功。

`pyproject.toml` の依存を変えたときや、依存ライブラリの新しい機能を使ったときは、下限の版でも流す。

```bash
uv venv --python 3.10 .venv/min
uv pip install --python .venv/min/bin/python --resolution lowest-direct -e ".[dev]"
.venv/min/bin/python -m pytest
```

### PR

- `CHANGELOG.md` の Unreleased に追記する。利用者から見て何が変わるかを書く。
- PR テンプレートの「確認したこと」には、**確かめていないことも書く**(例: 実物の Excel では未確認)。
- 警告・例外・ログの文面に、セルの値を載せていないかを見直す。帳票の値は個人情報でありうる。行・列・フィールド名・
  超過量で示す。

## 2. 機能を足す

直す場所が複数のファイルに分かれていて、**一部を忘れても CI が緑のままになるものが多い。** 表の「忘れると」が
起きないことを、自分でテストに書く。

公開する名前を増やすときは、どの種類でも `src/schemaxl/__init__.py` の import と `__all__` の両方に足す
(片方だけなら ruff が見つける)。README の「API スケッチ」と CHANGELOG も更新する。

### `Layout` に項目を足す

| 場所 | すること | 忘れると |
| --- | --- | --- |
| `core/model.py` の `Layout` | 項目を足し、`__post_init__` で指定を検査する(検査の関数は `core/style.py` か `core/values.py`) | 誤った指定が黙って通る |
| `core/model.py` の `Column` と `columns_of` | 項目を足し、`Layout` から写す | 指定が無視される |
| `core/solver.py` | 値のセルの見た目は `_value_cell`(データ・合計・`KeyValue` に共通)。ヘッダにも効かせるなら `solve_rows` のヘッダを作る部分。幅や高さに影響するなら、その計算にも入れる | 指定が無視される |
| `core/plan.py` と 2 つの backend | [`PlacementPlan` に項目を足す](#placementplan-に項目を足す) | xlsx か PDF の片方だけに効かない |
| `core/model.py` の `key_value_columns` | `KeyValue` の項目で意味を持たないなら、拒否する一覧に足す | `KeyValue` で黙って無視される |
| `core/docs.py` の `_ITEMS` | 見出しと値を足す | 仕様書に載らない |

忘れても、どれも CI では見つからない。テストには少なくとも、誤った指定の拒否、xlsx と PDF それぞれの読み戻し、`docs` の出力、
`KeyValue` に指定したときの動きを入れる。

`Table` の項目なら、`docs.py` は `_ITEMS` ではなく `_summary` に足す。`Table` は生成した後に書き換えられるので、
指定の検査は `solve_rows` の先頭でももう一度行う。

### overflow 戦略を足す

| 場所 | すること | 忘れると |
| --- | --- | --- |
| `core/overflow.py` | `OverflowStrategy` を継承した `frozen` な dataclass と、`fit` の分岐 | `fit` が `TypeError` |
| 継承元 | **複数行になる戦略は `Wrap` を継承する。** solver・`check`・`profile` は `isinstance(..., Wrap)` で複数行かを見分ける | 行の高さが 1 行ぶんになり、**警告なしで見切れる** |
| `core/solver.py` の `_resolve_text` | 数値・日付に適用してよいかを決める(`fixed`)。切り詰めた数値は別の値に見える | 数値が壊れて見える |
| `core/check.py` の `_most_lines` | 行数が最大になる文字列の作り方が `Wrap` と違うなら直す | `check` が最悪ケースを見逃す |
| `core/profile.py` の `tallest` | 行が高くなる原因の列を選ぶ計算を合わせる | `profile` が別の列を原因として挙げる |
| `core/docs.py` の `_overflow` | 説明の文を足す | 仕様書にクラス名がそのまま出る |
| `core/model.py` の `key_value_columns` | `KeyValue` で使えないなら拒否する | 想定していない配置になる |

- `Wrap` を継承する戦略に専用の分岐を書くなら、`isinstance(..., Wrap)` の分岐より前に置く。
- 内容が失われる戦略は `FitResult.truncated` を立てる。solver が `truncated` の警告を積む。
- テストは `tests/test_overflow.py`(`fit` だけ)と `tests/test_solver.py`(行の高さと警告)に分けて書く。

### ブロックを足す

| 場所 | すること | 忘れると |
| --- | --- | --- |
| `core/block.py` | `Block` を継承した宣言と、`__post_init__` の検査 | 誤った指定が黙って通る |
| `core/solver.py` の `_block_rows` | シートの行に割り付ける | `TypeError` |
| `core/solver.py` の `row_count` | **2 行以上を使うなら行数を返す。** `KeyValue` 以外は 1 行と数えている | ヘッダの位置がずれ、別の行に書き込む |
| `core/check.py` の `worst_case` | 値を受け取るブロックなら、最悪ケースの値を作る | `check` が見逃す |
| `core/docs.py` の `_block` | 説明の文を足す | 仕様書にクラス名がそのまま出る |

テストでは、ブロックを表の前に置いて `plan.header_first_row` と各セルの `row` を確かめる。`row_count` の直し忘れは
これで見つかる。

### `PlacementPlan` に項目を足す

`PlacementPlan` / `CellPlacement` / `PageSetup` は、利用者が自作した `Backend` も読む公開の形。

1. 既定値をつけて、**最後に**足す。位置引数で作っているコードと、項目を知らない `Backend` を壊さないため。
   既定値は「これまでどおり」を意味する値にする。
2. 長さは pt で持つ。Excel の単位や reportlab の型を持ち込まない。JSON にできる値だけを使う。
3. `tests/test_testing.py` の `test_the_omitted_defaults_do_not_change` が落ちるので、期待値に足す。スナップショットは
   既定値のままの項目を省くため、既定値の変化はこのテストだけが見張っている。
4. `openpyxl_backend.py` と `pdf_backend.py` の両方に写す。片方で表せないなら、その理由を docstring に書く。
5. 自作の `Backend` も対応しないと正しく出力できない項目なら、`backends/base.py` の docstring と CHANGELOG に書く。

### backend を足す

- `write(plan, path)` だけを実装する(`backends/base.py` の `Backend`)。幅・高さ・改ページ・折り返しを計算し直さない。
- 次の扱いを抜かしやすい。既存の 2 つの backend と見比べる。
  - ヘッダは 1 行目とは限らない(`header_first_row` から `header_rows` 行を、各ページで繰り返す)。
  - データのセルも縦横に結合される(`row_span` / `col_span`)。
  - 自分で折り返しや書式化をしない出力先は、`value` ではなく `lines` を描く。
  - 文字列は文字列のまま書く。`=` で始まる値を数式にしない。
- 出力ライブラリは extra にし、import は関数の中で行う。`pyproject.toml` の extra と `dev`、`flake.nix` に足す。型情報の
  無いライブラリは `[[tool.mypy.overrides]]` にも足す。
- 同じ計画から作ったほかの backend の出力と、ページ数・ページごとの文字を比べる。

### 警告の種別を足す

1. `core/errors.py` に定数を足し、いつ出すかをコメントに書く。
2. `render(strict=True)` で止めるかを決める。**何もしなければ止まる。** 利用者が選んだ結果か、印刷する環境しだいの
   ものだけを `NON_BLOCKING_WARNING_KINDS` に入れる。
3. `schemaxl check` を失敗させるかを決める。**何もしなければ warning で、終了コードは 0。** 失敗させるなら
   `core/check.py` の `ERROR_KINDS` に入れる。
4. README の `strict` と `schemaxl check` の節に書く。

## 3. レイアウトの不具合を直す

1. 問題の起きる最小の行で計画を作り、中身を見る。

   ```python
   from schemaxl.testing._snapshot import dump_plan

   plan = MyReport.plan(rows)
   for warning in plan.warnings:
       print(warning.describe())
   print(dump_plan(plan))  # 1 セル 1 行の JSON
   ```

2. どこから間違っているかで、直す層を決める。

   | 状態 | 直す場所 |
   | --- | --- |
   | 計画の幅・高さ・改ページ・`lines` が違う | `core/solver.py` / `core/overflow.py` |
   | 計画の `value` や `number_format` が違う | `core/values.py` |
   | 見切れるのに `plan.warnings` が空 | `core/solver.py` の `_resolve_text`(overflow の警告を積む場所) |
   | 計画は正しいが、ファイルの中身が違う | その backend |
   | ファイルも正しいが、紙や画面でずれる | `core/units.py` の換算、`line_height`、フォントの違い |

   backend で帳尻を合わせない。片方の出力だけが直り、`check` と `profile` は間違ったままになる。

3. 決めた層で、落ちるテストを先に書く。solver の不具合なら、計画の値だけで確かめる(ファイルに書かない)。
4. `check` と `profile` が、同じ問題を事前に見つけられるかを確かめる。見つけられなければ、そちらも直す。
5. 境界の値で起きた不具合なら、`testing/_extreme.py` の `extreme_rows` がその値を作るかを見て、作らなければ足す。

紙でだけ起きた不具合には、次のような例がある。換算の定数を変えるときは、`core/units.py` のコメントにある根拠を
先に読む。

- 日本語の下端が欠ける → 行の高さの比を、Excel の標準の行(11pt の文字で 15pt)に合わせた(`d5f3fc3`)
- 右端の列が別のページに出る → Excel の列幅の 1 単位は、画面より紙のほうが広い(`cd1f0ea`)

## 4. 配置計画が変わったとき

`tests/test_extreme.py` は、3 つの帳票の計画を `tests/snapshots/test_extreme/` と比べる。

1. 失敗の表示にある差分を読む。**レイアウトを変えるつもりが無かったなら、不具合として直す。** 書き換えない。
2. 意図した変更なら書き換え、差分をもう一度読んでからコミットする。

   ```bash
   pytest tests/test_extreme.py --update-snapshots
   git diff tests/snapshots
   ```

3. PR に、何が変わったかを書く(例: `lines` が増えた、列幅が 2pt 広がった)。

帳票を足すときは `PLANS` に足してから書き換える。消したときは JSON も手で消す(残っていると
`test_every_snapshot_belongs_to_a_test` が落ちる)。

## 5. 紙での見え方を確かめる

行の高さ・列幅・余白・改ページ・ヘッダ / フッタに関わる変更では、計画のページ数と、実際に描いたページ数を比べる。
LibreOffice と poppler(`pdftoppm`)が要る。devShell には入っていない。

```bash
out=$(mktemp -d)
python - "$out" <<'EOF'
import sys
from examples.allergy_report import AllergyReport

rows = [{"child_name": f"山田 太郎{n}", "allergens": ["卵", "乳", "小麦"]} for n in range(120)]
print("計画:", len(AllergyReport.plan(rows).page_breaks) + 1, "ページ")
AllergyReport.render(rows, f"{sys.argv[1]}/report.xlsx")
EOF
soffice --headless --convert-to pdf --outdir "$out" "$out/report.xlsx"
python -c "import sys, pypdf; print('出力:', len(pypdf.PdfReader(sys.argv[1]).pages), 'ページ')" "$out/report.pdf"
pdftoppm -r 80 -png "$out/report.pdf" "$out/page"
```

- ページ数が一致したら、`page-*.png` を開き、文字の欠け・罫線・ヘッダの繰り返しを見る。
- 変更した機能を使う帳票でも行う。example は `Wrap` と `Shrink` しか使っていない。
- PDF backend に関わるなら、`PdfBackend` で直接書いた PDF も見る。
- LibreOffice で合っていても、Excel で合うとは限らない。実物の Excel で見ていなければ、PR にそう書く。

## 6. 依存を更新する

### Dependabot の PR

- **ruff / mypy**: 固定が `==X.Y.*` の形のままかを見る。範囲指定に緩められることがある(#32)。CI が落ちたら、
  Dependabot のブランチに積まず、別の PR で更新と修正をまとめて行い、元の PR は閉じる(#33)。
- **GitHub Actions**: CI が緑なら取り込む。`release.yml` だけで使う Action は CI では動かないので、変更点を読む。

### 下限を上げる

`pyproject.toml` の下限を上げるときは、理由をすぐ上のコメントに書き、CHANGELOG の Changed にも書く。下限の版での
テストは [1. 共通の流れ](#pr-を出す前の検査) を参照。

### `flake.lock`

週 1 回の `update-flake-lock` ワークフローが PR を作る。secret の `FLAKE_UPDATE_TOKEN`(contents と pull-requests の
書き込み権限)が要る。無いと `GITHUB_TOKEN` で動くので、リポジトリの設定によっては
`GitHub Actions is not permitted to create or approve pull requests` で失敗し、PR ができても CI は起動しない。

手で更新するなら次のとおり。

```bash
nix flake update
nix develop --command bash -c 'ruff --version; mypy --version; pytest'
```

更新しても、nixpkgs の ruff / mypy が `pyproject.toml` の固定に追いつくとは限らない。devShell の mypy が落ちたら、
コードを直す前に、venv の mypy でも落ちるかを見る。

## 7. リリースする

**タグを push すると PyPI に公開される。** PyPI では、同じ版のファイルを削除しても上げ直せない。

### 初回だけ

- PyPI で Trusted Publisher を登録する。まだプロジェクトが無いので、pending publisher として登録する
  (リポジトリ `yusuke0610/schemaxl`、ワークフロー `release.yml`、environment `pypi`)。
- GitHub の Settings → Environments に `pypi` を作る。公開の前に承認を挟むなら、ここで Required reviewers を付ける。

### 手順

1. リリース用の PR を作る。
   - `src/schemaxl/__init__.py` の `__version__` を上げる。
   - CHANGELOG の Unreleased の中身を `## [X.Y.Z] - YYYY-MM-DD` へ移し、空の Unreleased を残す。
   - README は PyPI のページにもなる。リンクは相対パスではなく絶対 URL にする。
2. マージした後、main の CI が緑なのを確かめる。
3. 配布物を、リポジトリの外の新しい環境で試す。

   ```bash
   out=$(mktemp -d)
   python -m venv "$out/build" && "$out/build/bin/pip" install build twine
   "$out/build/bin/python" -m build --outdir "$out/dist"
   "$out/build/bin/twine" check --strict "$out"/dist/*
   python -m venv "$out/try" && "$out/try/bin/pip" install "$(ls "$out"/dist/*.whl)[fonts,pdf]"
   cp examples/allergy_report.py "$out" && (cd "$out" && try/bin/python allergy_report.py && ls report.xlsx)
   ```

4. main の最新のコミットにタグを付けて push する。

   ```bash
   git switch main && git pull --ff-only
   git tag vX.Y.Z && git push origin vX.Y.Z
   ```

5. Actions の Release が成功したら、新しい venv で `pip install schemaxl==X.Y.Z` を試す。

### 失敗したとき

| 状態 | すること |
| --- | --- |
| `build` ジョブが落ちた(タグと `__version__` の不一致など) | まだ公開されていない。タグを消し(`git push origin :vX.Y.Z` と `git tag -d vX.Y.Z`)、直してから付け直す |
| `publish` ジョブが認証で落ちた | Trusted Publisher と environment の設定を直し、失敗したジョブだけを再実行する |
| 公開した版に不具合があった | PyPI で yank し、直した次の版を出す |

## 8. CI が落ちたとき

| 落ちた場所 | 手元での再現 | よくある原因 |
| --- | --- | --- |
| Ruff | venv で `ruff check .` / `ruff format --check .` | devShell の ruff が CI と違う版 |
| Mypy(3.10 だけ) | `mypy --python-version 3.10` | 3.11 以降の構文や型 |
| Pytest(スナップショット) | `pytest tests/test_extreme.py` | [4 節](#4-配置計画が変わったとき) |
| Coverage | `pytest --cov` の後、`coverage report --include='*/schemaxl/core/*'` | 足した分岐のテストが無い。閾値は下げない |
| schemaxl check (examples) | `schemaxl check examples.allergy_report:AllergyReport` | 幅や行の高さの計算が変わり、example が紙に収まらない |
| test (minimum dependencies) | [下限の版でのテスト](#pr-を出す前の検査) | 下限の版に無い機能を使った。または下限の版が入らない |
| build & twine check | [7 節の手順 3](#手順) | README か `pyproject.toml` の書き方 |
| nix flake check | `nix develop --command python --version` | `flake.nix` に足したパッケージ名が nixpkgs に無い |
| 週次の実行だけ(コードは変えていない) | venv を作り直して `pytest` | 依存の新しい版。直すまでの間だけ上限を付けるなら、理由をコメントに書く |

テストを skip したり、閾値を下げたりして緑にしない。
