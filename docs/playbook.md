# 開発プレイブック

コードや CI を見ただけでは分からない手順をまとめる。開発コマンドと設計の規則は [CLAUDE.md](../CLAUDE.md)、API の意図は
[README](../README.md) の「API スケッチ」節にある。

Claude Code に変更を頼むと(`/develop <やりたいこと、または Issue の番号>` でもよい)、この文書を使って PR まで進む。
マージとリリースは人が行う。

## 機能を足す

直す場所が複数のファイルに分かれていて、**一部を忘れても CI が緑のままになるものが多い。** 表の「忘れると」が
起きないことを、自分でテストに書く。

公開する名前を増やすときは、どの種類でも `src/schemaxl/__init__.py` の import と `__all__` の両方に足す。import だけなら
ruff が見つけるが、**`__all__` だけだと CI は通り、`from schemaxl import *` が壊れる。** README の「API スケッチ」と
CHANGELOG も更新する。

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
| `core/overflow.py` | `OverflowStrategy` を継承した `frozen` な dataclass と、`fit` の分岐 | `fit` が `TypeError`。`Wrap` を継承していれば、黙って `Wrap` と同じ結果になる |
| 継承元 | **複数行になる戦略は `Wrap` を継承する。** solver・`check`・`profile` は `isinstance(..., Wrap)` で複数行かを見分ける | 行の高さが 1 行ぶんになり、**警告なしで見切れる** |
| `core/solver.py` の `_resolve_text` | 数値・日付に適用してよいかを決める(`fixed`)。切り詰めた数値は別の値に見える | 数値が壊れて見える |
| 同上(複数行で切り詰める戦略) | `truncated` のとき値を 1 行目だけにしている(`result.lines[0]`)ので、表示する行をすべて値にする | xlsx で 2 行目以降が消える。**警告と行の高さは正しく、PDF にも出るので気づきにくい** |
| `core/check.py` の `_most_lines` | 行数が最大になる文字列の作り方が `Wrap` と違うなら直す | `check` が最悪ケースを見逃す |
| `core/profile.py` の `tallest` | 行が高くなる原因の列を選ぶ計算を合わせる | `profile` が別の列を原因として挙げる |
| `core/docs.py` の `_overflow` | 説明の文を足す | 仕様書にクラス名がそのまま出る。`Wrap` を継承していれば「折り返す」とだけ出る |
| `core/model.py` の `key_value_columns` | `KeyValue` で使えないなら拒否する | 想定していない配置になる |

- `Wrap` を継承する戦略に専用の分岐を書くなら、`isinstance(..., Wrap)` の分岐より前に置く。
- 内容が失われる戦略は `FitResult.truncated` を立てる。solver が `truncated` の警告を積む。
- テストは `tests/test_overflow.py`(`fit` だけ)と `tests/test_solver.py`(行の高さ・警告・セルの `value` と `lines`)に
  分けて書く。xlsx は `value` を、PDF は `lines` を書くので、両方を確かめる。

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
   既定値のままの項目を省くため、今ある項目の既定値が変わっても、このテストでしか気づけないことがある。
   `default_factory` を使う項目(`list` / `dict`)は省かれず、代わりに `tests/snapshots/` のテストが落ちる。利用者が
   `plan_snapshot` で保存したスナップショットも同じように落ちるので、`None` などの値を既定にできるならそうする。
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
   ものだけを `NON_BLOCKING_WARNING_KINDS` に入れる。入れた種別は `core/profile.py` の `Profile.ok` でも許すか、
   `narrow_margin` のように `profile` では集めない。忘れると、`render` は止まらないのに `profile` は問題ありと答える。
3. `schemaxl check` を失敗させるかを決める。**何もしなければ warning で、終了コードは 0。** 失敗させるなら
   `core/check.py` の `ERROR_KINDS` に入れる。`render` も出す種別なら、2 と揃える(README で、線引きは
   `render(strict=True)` と同じだと約束している)。
4. README の `strict`・`schemaxl check`・`schemaxl.profile` の節に書く(`profile` が集めない種別なら、最後の節は不要)。

## レイアウトの不具合を直す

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

## 紙での見え方を確かめる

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

## リリースする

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
3. 配布物を、リポジトリの外の新しい環境で試す。`-I` は、devShell が設定する `PYTHONPATH` を無視するため(付けないと、
   入れた wheel ではなく手元の `src` を読む)。

   ```bash
   out=$(mktemp -d)
   python -m venv "$out/build" && "$out/build/bin/pip" install build twine
   "$out/build/bin/python" -m build --outdir "$out/dist"
   "$out/build/bin/twine" check --strict "$out"/dist/*
   python -m venv "$out/try" && "$out/try/bin/pip" install "$(ls "$out"/dist/*.whl)[fonts,pdf]"
   cp examples/allergy_report.py "$out" && (cd "$out" && try/bin/python -I allergy_report.py && ls report.xlsx)
   ```

4. main の最新のコミットにタグを付けて push する。

   ```bash
   git switch main && git pull --ff-only
   git tag vX.Y.Z && git push origin vX.Y.Z
   ```

5. Actions の Release が成功したら、新しい venv で `pip install schemaxl==X.Y.Z` を試す(手順 3 と同じく `python -I` で動かす)。

### 失敗したとき

| 状態 | すること |
| --- | --- |
| `build` ジョブが落ちた(タグと `__version__` の不一致など) | まだ公開されていない。タグを消し(`git push origin :vX.Y.Z` と `git tag -d vX.Y.Z`)、直してから付け直す |
| `publish` ジョブが認証で落ちた | Trusted Publisher と environment の設定を直し、失敗したジョブだけを再実行する |
| 公開した版に不具合があった | PyPI で yank し、直した次の版を出す |
