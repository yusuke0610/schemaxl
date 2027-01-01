# schemaxl

**Schema-first declarative Excel reports for Python**

**Pydantic モデルを単一の真実(Single Source of Truth)として、Excel 帳票を宣言的に生成する Python ライブラリ。**

> **ステータス: v0.1(alpha)。** 表と、その前後の表題・項目・注記を、列幅・行高・改ページを解決したうえで xlsx へ書き出せます(スコープは [Roadmap](#roadmap) を参照)。API は今後変わる可能性があります。

---

## なぜ schemaxl か

Excel 帳票開発は、本質的に厄介な作業を人間に押し付けてきました。

- **画面用グリッドを紙のレイアウトエンジンとして誤用する作業。** セル結合・印刷範囲・改ページ・列幅調整を、人間が手続き的に書いている。
- **曖昧な要件をエンジニアが制約に翻訳する作業。** 帳票要件は「見切れないで」のようなざっくりした望ましさでしか降ってこない。データ量を検証して具体的な制約(折り返す/縮小する/改ページする)に落とす作業が、暗黙のうちにエンジニアへ押し付けられている。

schemaxl は、**データ制約(Pydantic)とレイアウト制約(`Layout`)を型の隣に宣言する**ことで、この翻訳作業をライブラリ側に引き取ります。エンジニアは「何を」書くかを宣言し、「どう」紙に収めるかは制約ソルバに任せます。

さらに、行モデルとレイアウト制約が別の場所に書かれている限り、「`max_length=30` の文字列はこの列幅に収まらない」ことは誰も事前に検証できません。schemaxl は両者が型の隣に同居しているため、**レンダリング前の静的検証**(実データすら不要)が可能になります。

## 2 行で帳票にする

DuckDB(や任意のクエリ結果)を、そのまま帳票へ。

```python
import duckdb
from myapp.reports import AllergyReport

# fetchall() はタプルのリストを返す。SELECT の列順を AllergyRow の
# フィールド宣言順に合わせておけば、位置マップでそのまま渡せる。
rows = duckdb.sql("SELECT child_name, allergens FROM allergy_list WHERE grade = 3").fetchall()
AllergyReport.render(rows, "report.xlsx")
```

### `render` の入力契約

`Report.render(rows, path)` が受け取れるのは以下の 2 種類(MVP スコープ):

1. **dict のリスト** — キーがフィールド名にマップされる(基本形)。

   ```python
   AllergyReport.render(
       [{"child_name": "山田 太郎", "allergens": ["卵", "乳"]}],
       "report.xlsx",
   )
   ```

2. **タプル / リストのリスト** — モデルの**フィールド宣言順**で位置マップされる。
   `duckdb.sql(...).fetchall()` の結果(タプルのリスト)はこちらに該当する。

いずれの場合も、渡された行は内部で `AllergyRow` に変換され、Pydantic の
データ制約(`max_length` 等)で検証されてからレンダリングされる。

### 見切れたときの挙動(`strict`)

`Shrink(min_pt=...)` の下限まで縮めても収まらない、といったレイアウト警告は
solver が `PlacementPlan.warnings` に構造化して積む(行・列・フィールド名・超過量)。
solver 自身は送出しない。それをどう扱うかは `render` が決める。

```python
AllergyReport.render(rows, "report.xlsx")                # strict=True(既定)
AllergyReport.render(rows, "report.xlsx", strict=False)  # 警告を通知して書き出す
```

- `strict=True`(既定) … 警告が 1 件でもあれば `LayoutError` を送出し、**ファイルを書き出さない。**
  見切れた帳票が黙って出来上がるのを防ぐ。
- `strict=False` … `SchemaxlWarning` として通知したうえで書き出す。
- `Truncate` による切り詰め(`kind="truncated"`)は、利用者が宣言した結果なので `strict=True` でも
  止めずに `SchemaxlWarning` で通知して書き出す(情報が落ちたことは必ず知らせる)。
- 5mm より狭い余白(`kind="narrow_margin"`)も、欠けるかどうかが印刷する機種しだいなので、
  `strict=True` でも止めずに通知する([プリンタ・複合機の違いに備える](#プリンタ複合機の違いに備える)を参照)。

警告・例外の文面には**セルの値を載せない**(ログに個人情報が残るのを防ぐため)。シート上の行・列、
フィールド名、超過量で原因のセルを特定する。なお、Pydantic の検証エラー(`ValidationError`)は既定で
入力値を含む。隠したい場合は行モデルに `model_config = ConfigDict(hide_input_in_errors=True)` を付ける。

### 配置計画の取得と拡張点

`render` は「`plan` で配置計画を作り、backend へ渡す」だけの薄い配線になっている。
中間表現の `PlacementPlan` は `plan` で直接取り出せる(書き出しはしない、警告も送出しない)。

```python
plan = AllergyReport.plan(rows)                       # PlacementPlan(純データ)
plan.warnings                                         # 見切れ等の警告を検査できる

AllergyReport.render(
    rows,
    Path("out/report.xlsx"),                          # str / os.PathLike
    measure=my_measure,                               # 文字幅計測器 (text, font_pt) -> pt
    backend=MyBackend(),                              # Backend プロトコル(write(plan, path))
    sheet_name="3年生",                                # plan に載り、backend が写す
)
```

- `measure` … 列幅・折り返し・縮小の判定に使う文字幅計測器。未指定なら東アジア文字幅による近似。
  セルの左右の余白は solver が見込むので、計測器は文字の幅だけを返せばよい。
  実際のフォントの幅で測るには `FontMetricsMeasurer` を渡す(次の節)。
- `backend` … `write(plan, path) -> None` を持つ任意のオブジェクト(`schemaxl.Backend`)。
  plan の長さ(列幅・行高・余白・文字サイズ)はすべて pt。
  未指定なら openpyxl で xlsx を書く(`schemaxl.backends.openpyxl_backend.OpenpyxlBackend`)。
  PDF を直接書くには `PdfBackend` を渡す([PDF を書き出す](#pdf-を書き出すpdfbackend)を参照)。
- `sheet_name` … solver が plan に載せ、backend は写すだけ。Excel の制約
  (31 文字以内、`[]:*?/\` を含まない)に反すると openpyxl バックエンドが `ValueError`。

### 実フォントの幅で測る(`FontMetricsMeasurer`)

既定の計測器は「全角 1 文字 = 1.0em、半角 1 文字 = 0.5em」の近似で、`i` と `W` を区別しない。
`W` や `M` が並ぶ列では狭く、`i` や `l` の多い列では広く見積もる。正確に測るにはフォントファイルを渡す
(`pip install "schemaxl[fonts]"` が必要)。

```python
measure = FontMetricsMeasurer("fonts/Calibri.ttf", "fonts/YuGothR.ttc")
AllergyReport.render(rows, "report.xlsx", measure=measure)
```

- 文字ごとに、先に渡したフォントから順に探す。どのフォントにも無い文字は既定の近似で測る。
- 複数の書体が入った `.ttc` は `("fonts/msgothic.ttc", 1)` のように番号で書体を選べる(省くと 0 番)。
- ファイルが無いフォントは `SchemaxlWarning` で知らせて飛ばす。フォントの無い CI でも動くが、
  列幅はフォントのある環境と変わりうる。
- 帳票で使うフォントと同じものを渡す。帳票側のフォントは `Table(font="游ゴシック")` で指定する。

### PDF を書き出す(`PdfBackend`)

同じ帳票の宣言から、Excel を通さずに PDF を直接書き出せる(`pip install "schemaxl[pdf]"` が必要)。
改ページと折り返しは `PlacementPlan` のとおりになり、開く環境によって変わらない。

```python
from schemaxl import PdfBackend

pdf = PdfBackend("fonts/ipaexg.ttf")
AllergyReport.render(rows, "report.pdf", backend=pdf, measure=pdf.measure)
```

- **フォントファイルを 1 つ以上渡す。** 使った文字だけを PDF に埋め込む。複数渡すと、文字ごとに先のものから順に探す。
  `.ttc` は `("fonts/msgothic.ttc", 1)` のように番号で書体を選べる。使えるのは TrueType 形式のフォント(IPAex など)で、
  OpenType の CFF 形式(Noto Sans CJK の `.otf` など)は `ValueError` になる。
- `measure=pdf.measure` を渡すと、列幅と折り返しが描くフォントの幅で決まる。省くと既定の近似で決まるので、
  列幅に入らない文字が出ることがあり、そのときは `strict` によらず `LayoutError` になる(ファイルは書き出さない)。
- `strict=False` で見切れを承知で書き出すと、入らない文字はセルの端で切る(数値・日付は、別の値に見えないよう `#` で埋める)。
- どのフォントにも無い文字があると `ValueError`(ファイルは書き出さない)。
- `Table(font=...)` のフォント名は使わない。太字は、太字用の書体ではなく、同じ文字の輪郭を太らせて描く。
- 数値や日付は `number_format` を適用した文字で描く。書式の無い `float` は、Excel の標準表示と同じく有効 11 桁に丸まる。
  PDF には元の値が残らないので、桁が要る列には `number_format` を指定する。

### レンダリング前の静的検証(`schemaxl check`)

データを一切見ずに、行モデルの宣言だけから「紙に収まらない」構成を検出する。
`max_length` いっぱいまで最も幅の広い文字で埋めた行や、折り返しの行数が最大になる行など、
**最悪ケースになりうる行** をすべて実物の solver に通すので、検証とレンダリングの判定は食い違わない
(独自の `measure` を渡す場合、最も幅の広い文字は代表的な文字の中から選ぶ)。

```bash
schemaxl check myapp.reports:AllergyReport            # error があれば終了コード 1
schemaxl check --strict myapp.reports:AllergyReport   # warning も失敗扱い
schemaxl check --format json myapp.reports:AllergyReport
```

```python
from schemaxl import check
findings = check(AllergyReport)                       # list[LayoutWarning](実行時の警告と同じ型)
```

CLI は既定の近似で文字幅を測る。`render` に `measure=` を渡す帳票では、CLI が合格しても `render` で
収まらないことがあるので、Python から同じ計測器を渡して検証する(`check(AllergyReport, measure=measure)`)。

| kind | 重さ | 内容 |
| --- | --- | --- |
| `layout_error` | error | Auto 列の下限合計が印字可能幅を超える、Fill 列の下限を賄えない、折り返した行がページか Excel の行の高さの上限(409pt)に収まらない |
| `overflow` | error | `Shrink` の `min_pt` まで縮めても `max_length` の文字列が収まらない、`overflow` の無い `Fill` 列に `max_length` の文字列が収まらない等 |
| `truncated` | warning | 最悪ケースで `Truncate` の切り詰めが起きる |
| `narrow_margin` | warning | 余白が 5mm より狭い、またはヘッダ / フッタの文字が用紙の端から 5mm 以内にある(機種によって欠ける) |
| `unbounded` | warning | `max_length` の無い `str` 列・`list` 列など、表示の長さの上限が分からず検証できない列 |
| `no_layout` | warning | `Layout` の付いていないフィールド(列にならない) |

error / warning の線引きは `render(strict=True)` が止めるもの・止めないものと同じ。
終了コードは 0(問題なし)/ 1(error、`--strict` なら warning も)/ 2(対象を import できない等)。
`date` / `datetime` / `bool` / `Literal` / `Enum` の列は、取りうる値から最悪ケースを作る。
`str` の列は、`pattern` などの制約を満たす文字だけで最悪ケースを作る(作れなければ `unbounded`)。
文字列に改行が入ることは想定しない(`Wrap` 列に改行の多い値が来ると、合格した宣言でも行がページに
収まらないことがある)。
数値の列は最悪ケースを作らず、警告も出さない(桁数の上限を宣言する手段がまだ無い)。`Auto` の数値列が
実データで広がり、その分だけ `Fill` 列が狭くなって収まらなくなる場合も検出できない。

### 実データの事前検査(`schemaxl.profile`)

`schemaxl check` は宣言だけを見る。`profile` は実際に渡すデータを見て、`render` が失敗する行と見切れる行を
**最後まで集める**(`render` は最初の 1 件で止まる)。ファイルは書き出さない。

```python
from schemaxl import profile

result = profile(AllergyReport, rows)    # info= / measure= は render と同じ
print(result)
```

```text
[invalid] child_name: max_length=30 を超える(渡された値の最長は 45 文字) — 10,000 件中 200 件(2.0%): 1, 51, 101, 151, 201 件目 ほか
[overflow] allergens: min_pt=8pt でも幅 396.0pt に収まらない(最大 908.0pt 超過) — 10,000 件中 100 件(1.0%): 2, 102, 202, 302, 402 件目 ほか
```

- `result.ok` … 同じデータと計測器での `render(strict=True)` が、値やレイアウトの問題で止まらないなら `True`。
- `result.findings` … 列と問題の種類ごとに 1 件。`rows` は渡したリストの添字(0 始まり)なので、`rows[finding.rows[0]]` で
  該当の行を取り出せる(`print` の表示は 1 件目から数える)。ヘッダや合計行の問題では空になる。

| kind | 内容 | `ok` |
| --- | --- | --- |
| `invalid` | 行モデルの検証エラー(`max_length` を超える、必須の値が無い等)、タプルの要素数の違い | `False` |
| `unwritable` | セルに書けない値(NaN・無限大・制御文字・タイムゾーン付きの日時)、桁の差が大きすぎて計算できない合計 | `False` |
| `layout_error` | レイアウトが解けない(折り返した行がページに収まらない、最初の行が表題の下に入らない等) | `False` |
| `overflow` | 見切れる | `False` |
| `truncated` | `Truncate` による切り詰めが起きる | 影響しない |

- 判定には `render` と同じ検証と solver を使うので、結果は食い違わない。
- 問題のある行は、除いて先へ進む(検証 → セルの値 → レイアウトの順)。見切れの件数は、残った行だけで帳票を作ったときのもの。
- 表示に**セルの値は載せない**。値が文面に混ざりうる検証エラーは、種類の名前だけを載せる。
- `info` は 1 件だけなので集計せず、誤りがあれば `render` と同じ例外になる。

### DB の列の長さとの突き合わせ(`schemaxl.check_db`)

`max_length` が DB の `varchar(n)` より短いと、DB に入っている正しい値で `render` が失敗する。`check_db` は、
この食い違いをデータを見ずに見つける。DB には接続しないので、列名と長さの検索結果を渡す。

```python
from schemaxl import check_db

lengths = connection.execute(
    "SELECT column_name, character_maximum_length FROM information_schema.columns"
    " WHERE table_schema = 'public' AND table_name = 'children'"
).fetchall()                                    # [("child_name", 50), ...]。dict でもよい

for finding in check_db(AllergyRow, lengths):   # Report ではなく行モデルを渡す
    print(finding.kind, finding.describe())
```

```text
db_longer (child_name): DB の列 child_name は 50 文字まで入るが、max_length=30。これを超える値があると render が失敗する
```

| kind | 内容 |
| --- | --- |
| `db_longer` | DB の列に、`max_length` より長い値が入りうる(`text` 型など、上限の無い列も含む) |
| `db_undeclared` | DB の列には上限があるのに、`max_length` を宣言していない |
| `db_not_found` | 同じ名前の DB の列が無く、突き合わせていない |

- 列は別名(alias)、フィールド名の順に探す。名前が違う列は `columns={"child_name": "name"}` で指定する。SQL で組み立てた値など、
  DB の列に対応しないフィールドは `columns={"label": None}` で外す。
- 対象は `str` のフィールドだけ。`list` や `Enum` などは突き合わせない。
- `KeyValue` のモデルも、同じように渡せる。
- 複数の表をまとめて検索すると、同じ名前の列を区別できない。長さが違えば `ValueError` にするので、表ごとに分ける。
- DuckDB は `varchar(50)` と宣言しても長さを保存せず、制限もしない。常に「上限なし」として扱われる。

### 帳票のテスト(`schemaxl.testing`)

利用する側の帳票のテストに使う部品。pytest は `schemaxl` に付いてこないので、別に入れておく。

```python
# conftest.py(テストの一番上のフォルダ)
pytest_plugins = ["schemaxl.testing.pytest_plugin"]
```

```python
from schemaxl import profile
from schemaxl.testing import extreme_rows

# allergens は件数の上限を宣言していないので、現実にありうる値を渡す。
ROWS = extreme_rows(AllergyRow, values={"allergens": [[], ["卵"], ["卵", "乳", "小麦", "えび", "かに"]]})

def test_extreme_values_fit():
    result = profile(AllergyReport, ROWS)
    assert result.ok, str(result)

def test_layout_does_not_change(plan_snapshot):
    plan_snapshot(AllergyReport.plan(ROWS))
```

**`extreme_rows(行モデル)`** は、宣言から境界の値を並べた行を作る。上限いっぱいの文字列(全角・半角・絵文字・空白だけ)、
空文字、区切りの無い長い語、数値の範囲や桁数の端、選択肢のすべて、などが入る。`schemaxl check` が見るのは
「最も幅の広い値」だけなので、それ以外の値での崩れを見つけられる。

- 宣言から作れない列(`pattern`・独自の検証・対応していない型)や、上限を宣言していない列は、使う値を
  `values={"フィールド名": [値, ...]}` で渡す。
- `max_length` の無い `str` は 40 文字まで、要素数の上限の無い `list` は 10 要素強とみなす。
- 改行を含む文字列は、`newlines=True` のときだけ入れる(`Wrap` の列では行が高くなりすぎ、1 ページに入らないことが多い)。

**`plan_snapshot(計画)`** は、配置計画(列幅・行の高さ・改ページ・セルの値と書式)を保存済みのものと突き合わせる。
違いはセル単位の差分で表示する。xlsx は書かないので速く、バイナリを比べることもない。

```bash
pytest --update-snapshots    # 保存する・書き換える。差分が意図どおりかを読んでからコミットする
```

- 保存先はテストの隣の `snapshots/<テストのファイル名>/<テスト名>.json`。1 つのテストで何度も使うときは
  `plan_snapshot(plan, "名前")` と名前を付ける。使わなくなったファイルは自動では消えない。
- 書き換えは 1 つのプロセスで行う(pytest-xdist を使っているなら `-n 0` を付ける)。突き合わせは並列でもよい。
- **セルの値もそのまま保存する。** 実データではなく、`extreme_rows` やテスト用の値を使う。
- schemaxl の版を上げると、レイアウトの改善で差分が出ることがある。

### 帳票仕様書の生成(`schemaxl docs`)

宣言から、レビューや引き継ぎに使える仕様書(Markdown)を作る。コードから作るので、実装と食い違わない。

```bash
schemaxl docs myapp.reports:AllergyReport > spec.md
```

```python
from schemaxl import docs
markdown = docs(AllergyReport)
```

```markdown
- 用紙: A4 縦
- 余白: 15mm
- 1 ページの行数: 最大 49 行(どの行も 1 行に収まる場合)

| # | 列 | フィールド | 型 | データの制約 | 幅 | 収まらないとき | 区切り文字 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 児童名 | `child_name` | str | 最大 30 文字 | 自動(下限 30mm) | 折り返す | — |
| 2 | アレルゲン | `allergens` | list\[str\] | — | 残り幅 | 8pt まで縮小 | `、` |
```

- 題名は `Report` のクラスの docstring の 1 行目(無ければクラス名)。2 行目以降は説明として載せる。
- 列の説明は `Field(description="...")` に書く。表示形式・配置・説明などは、使っている列があるときだけ載る。
- `schemaxl check` の検出結果も「確認事項」として載せる。収まらない構成でも仕様書は出す(終了コード 0)。
- 1 ページの行数は solver の改ページ計算による見積もり。最悪ケースを
  作れない列(上限の分からない列や数値の列)があると、最小の行数は載らない。

## API スケッチ

> 以下は [`examples/allergy_report.py`](https://github.com/yusuke0610/schemaxl/blob/main/examples/allergy_report.py) としてそのまま動作します(`python examples/allergy_report.py` で `report.xlsx` を書き出す)。

```python
from typing import Annotated
from pydantic import BaseModel, Field
from schemaxl import Report, Table, Layout, HeaderStyle, A4, Auto, Fill, Wrap, Shrink, mm

class AllergyRow(BaseModel):
    child_name: Annotated[
        str,
        Field(max_length=30),                                             # データ制約
        Layout(header="児童名", width=Auto(min=mm(30)), overflow=Wrap()),  # レイアウト制約
    ]
    allergens: Annotated[
        list[str],
        Layout(header="アレルゲン", width=Fill, join="、", overflow=Shrink(min_pt=8)),
    ]

class AllergyReport(Report[AllergyRow]):
    page = A4(orientation="portrait", margin=mm(15))
    body = Table(
        break_inside="avoid_row",
        repeat_header=True,
        header_style=HeaderStyle(align="center", bold=True, background="#DDEBF7"),
        border="thin",
    )
```

- `Field(...)` は **データ制約**(Pydantic 本来の役割)。
- `Layout(...)` は **レイアウト制約**。`Annotated` によって型の隣に同居させ、単一の真実に統合する。
- `width` … `Auto(min=..., max=...)`(内容に応じ自動、下限・上限を指定可)/
  `Fill(min=...)`(残り幅を埋める、下限指定可)。引数なしなら `Fill` / `Fill()` どちらでも可
  (内部でインスタンスに正規化)。残り幅が下限に満たない構成は `LayoutError`
  (幅 0 の列を黙って作らない)。
- **Auto 列は overflow を宣言したときだけ幅が頭打ちになる。** 上限は `max`、未指定なら `min`、
  それも無ければ印字可能幅を列数で割った値。上限が無いと Auto 列は内容が 1 行で収まる幅を
  常に確保してしまい、`Wrap` / `Shrink` の出番が来ない。overflow を宣言していない列は
  切り詰める術がないので、`max` を書いても切り詰めず、従来どおり内容幅を確保する。
- **`Fill` 列で文字が収まらないときも警告になる。** `Fill` 列の幅は内容に合わせて広がらない。`overflow` を
  宣言していないと、文字を変えずに 1 行で書き、レイアウト警告にする(隣のセルに値があると、入らない文字は
  Excel に表示されない)。長い文字が入りうる列には `Wrap` などを付ける。
- **ヘッダ行もデータ行と同じ overflow 戦略を通る。** 列幅が頭打ちになったとき、ヘッダだけ
  1 行固定だと無警告で見切れるため。`Wrap` ならヘッダも折り返してヘッダ行の高さが伸び、
  `repeat_header` はその実高を毎ページ差し引く。
- `overflow` … 収まらないときの戦略。`Wrap()`(折り返し)/ `Shrink(min_pt=...)`(フォント縮小、下限 pt 指定)/
  `Truncate(marker="…")`(収まる位置で切り詰めて省略記号を付す。絵文字や結合文字を途中で割らない)。
  `SplitBlock()`(折り返し、1 ページに入らない行だけを次のページに続ける)。
  引数なしの戦略は `Wrap` / `Wrap()` どちらでも可(内部でインスタンスに正規化)。
- **所見や備考のような長文の列には `SplitBlock` を使う。** `Wrap` の行は、1 ページか Excel の行の高さの上限(409pt。
  既定の設定で 27 行)を超えると `LayoutError` になる。`SplitBlock` は、そこまでは `Wrap` と同じで、超える行だけを次のように書く。
  - 1 ページに入る行は、分けない。409pt を超えるなら、シートの複数の行に縦に結合したセルで書く。
  - 1 ページに入らない行は、今のページの残りから書き始め、ページの境目で文章を分けて次のページに続ける
    (残りに 2 行も入らなければ、次のページから書き始める)。表の前のブロックの下に入らない最初の行も、同じように分ける。
  - 続きのページでは、**同じ行の他の列の値をもう一度書く**(どのページだけを見ても、誰の行か分かるように)。このため、
    数値の列を Excel の `SUM` で足すと二重に数える。`Layout(total="sum")` の合計は元のデータから計算するので、影響しない。
  - 結合したセルのある表は、Excel で並べ替えられない。ページをまたぐ文章は、2 つ以上のセルに分かれる。
  - 他の列だけで 1 ページに入らない行は、`LayoutError` のまま。
- **文字列中の改行が効くのは `Wrap` と `SplitBlock` の列だけ。** 改行ごとに行を分けて行高を伸ばし、列幅は一番長い行で決める。
  それ以外の列では、Excel が改行を無視して 1 行で表示する。
- **セル値はモデルの型のまま書き出す。** `int` / `float` / `Decimal` は数値、`date` / `datetime` は日付、
  `bool` は論理値として Excel に入る(SUM・並べ替え・フィルタが効く)。`list` は `join`(既定 `"、"`)で結合した文字列。
- 文字列は常に文字列として書く。`=` で始まる値や `#N/A` も、数式・エラー値にはならない(外部から受け取った
  データが数式として実行されるのを防ぐ)。Excel に書けない文字(垂直タブ等の制御文字)を含む値は、
  位置と文字の番号を示して `ValueError` にする(改行・タブは書ける)。
  空文字列も文字列として書くが、openpyxl で読み戻すと `None`(空セル)と区別できない。
- `number_format` … Excel の表示書式。`Layout(header="金額", number_format="#,##0")` のように指定する。
  **列幅はこの書式で表示した文字列で測る**(`1234567` は `"1,234,567"` の幅)。表示を再現できる書式だけを
  受け付ける: `0` / `0.00` / `#,##0` / `#,##0.00` / `0%` / `0.0%` と、`yyyy-mm-dd` / `yyyy/mm/dd` / `yyyy/m/d` /
  `hh:mm` / `hh:mm:ss` とその日時の組み合わせ。それ以外は宣言時に `ValueError`。日付の既定は `yyyy-mm-dd`。
- 数値・日付は Excel では折り返せない(収まらないと `###` になる)ため、`Wrap` / `SplitBlock` 列でも折り返さず、
  収まらなければレイアウト警告になる(`overflow` を宣言していない列でも同じ)。
- **Excel が値を保てないものは、黙って壊さない。** 整数部の有効桁が 15 桁を超える `int` / `Decimal`(17 桁の ID 等)と
  1900 年より前の日付、Excel の数値の範囲(およそ 1E-308〜1E+308)を外れる数は、表示文字列のまま文字列として書く
  (別の番号に見えないよう、`Truncate` でも切り詰めない)。
  整数部が 15 桁以内なら、小数部が長くても数値のまま書く(合計 15 桁を超えた小数は Excel が丸める)。`NaN` / 無限大は `ValueError`(欠損値は `None` で渡す)。
  書式未指定で整数部が 12 桁以上の `int` / `Decimal` は、指数表記にならないよう `0` 系の書式を付ける。
- **見た目は、列ごとの指定を `Layout`、表全体の指定を `Table` に書く。** 何も書かなければ標準の見た目のまま。
  - `Layout(header="金額", align="right", valign="center", bold=True)` … その列のデータセルの配置と太字。
    `align` は `left` / `center` / `right`(未指定なら Excel の既定で、文字は左、数値・日付は右)、
    `valign` は `top`(既定)/ `center` / `bottom`。
  - `Table(header_style=HeaderStyle(align=..., valign=..., bold=..., background="#RRGGBB"))` … ヘッダ行の書式。
    `align` / `valign` を省いた列は、その列の `Layout` の指定に従う。
  - `Table(border="thin")` … ヘッダと全データ行に引く格子。`hair` / `thin` / `medium`。
  - `Table(font="游ゴシック")` … 表全体のフォント名。未指定なら Excel の標準フォント(Calibri)。
    指定しても列幅の計算は変わらないので、正確に測るには同じフォントを `FontMetricsMeasurer` に渡す。
    開く側の PC にそのフォントが無いと、Excel が別のフォントで表示する。
  - `Table(line_height=1.5)` … 1 行の高さ(フォントサイズに対する比)。未指定なら Excel の標準の行と同じ
    15/11(11pt の文字で 15pt、約 1.36 倍)。行間の広いフォントで折り返すと下の行が欠けるので、
    そのフォントの行の高さに合わせる。Noto Sans JP なら 1.5 にする。
  - 太字にしても列幅の計算は変わらない(計測器は太さを区別しない)。英数字の太字は実際には少し広いので、
    幅の余裕が小さい列では注意する。
- **ページ設定は `Page` に書く。** `A4(orientation=..., margin=...)` は `Page(size=A4, ...)` の短縮形で、
  `A3` / `B5`(JIS)/ `Letter` も同じように使える。
  ```python
  from schemaxl import A4, Margin, Page, mm

  page = Page(
      size=A4,
      orientation="landscape",
      margin=Margin(top=mm(20), right=mm(10), bottom=mm(15), left=mm(10)),  # 4 辺同じなら mm(15)
      footer="{page} / {pages}",
  )
  ```
  - `header` / `footer` … 各ページの上下の余白の中央に印字する 1 行の文字列。`{page}` がページ番号、`{pages}` が
    総ページ数になる(波かっこそのものは `{{` / `}}`)。余白か印字幅に入らなければ `LayoutError`。
    付けると、本文に使える高さが 1 つにつき 1mm 減る(LibreOffice で最後の行が次のページへ出るのを防ぐ)。
  - `slack=mm(3)` … 本文を幅・高さとも 3mm 控えめに割り付ける。xlsx の余白は変わらない
    ([プリンタ・複合機の違いに備える](#プリンタ複合機の違いに備える)を参照)。
- `break_inside="avoid_row"` … 1 行の途中でページを割らない。
- `repeat_header=True` … ヘッダ行を各ページの先頭で繰り返す。
- 長さは `mm(...)` / `pt(...)` で指定する(内部基準単位は pt)。
- **行モデルは `Report[AllergyRow]` のジェネリクスから推論される**ため、`Table(bind=...)` は省略できる(同じ情報を 2 回書かない)。明示したい場合は `Table(bind=AllergyRow)` も可。

### 表題・項目・合計・注記を置く

`body` をリストにすると、`Table` の前後にブロックを上から順に積める。

```python
from datetime import date
from schemaxl import A4, KeyValue, Layout, Report, Spacer, Table, Text, mm

class Info(BaseModel):
    issued: Annotated[date, Layout(header="発行日", number_format="yyyy/m/d")]
    target: Annotated[str, Field(max_length=20), Layout(header="対象")]

class MealRow(BaseModel):
    name: Annotated[str, Field(max_length=30), Layout(header="児童名")]
    meals: Annotated[int, Layout(header="食数", total="sum")]

class MealReport(Report[MealRow]):
    page = A4(margin=mm(15))
    body = [
        Text("給食の一覧", font_pt=16, bold=True, align="center"),
        KeyValue(Info),
        Spacer(mm(5)),
        Table(total_label="合計"),
        Text("計 {count} 名"),
        Text("※ 除去食の詳細は別紙参照"),
    ]

MealReport.render(rows, "report.xlsx", info={"issued": date(2026, 9, 11), "target": "3年生"})
```

- `Table` は 1 つの帳票に 1 つだけ、`KeyValue` は 1 つまで。`body = Table()` と書いてもよい。
  リストの代わりにタプルでもよい。
- 表が用紙より狭いとき、表の幅に入りきらない文字や値だけは、表の右の空いた所まで使う。
- `Text` … 表の幅いっぱいに書く文字。入りきらなければ折り返す。`{count}` はデータの行数になる
  (波かっこそのものは `{{` / `}}`)。
- `KeyValue(Info)` … 項目名と値を 1 行ずつ書く。`Layout.header` が項目名で、1 列目に入る(`Auto` の 1 列目は
  項目名のぶんも広がる)。値は残りの列を結合したセルに書く。値は `info=` で渡し、
  行と同じく dict でも宣言順の並びでもよい。`overflow` を省くと折り返す。`width` と `total`、`SplitBlock` は指定できない。
- `Spacer(mm(5))` … 空き。
- `Layout(total="sum")` … 表の最後に合計行を足し、その列の合計を書く。Excel の数式ではなく計算済みの値で、
  `None` は数えない。`Table(total_label="合計")` は合計行の 1 列目に書く見出し。
- **表の前のブロックは、見出しと最初のデータ行と同じページに置く。** 入りきらなければ `LayoutError`。
  合計行と表の後のブロックは、入りきらなければ次のページへ送る。
- `repeat_header=True` のとき、表の後のブロックだけが載るページにも表の見出しが出る(Excel の印刷タイトルは
  ページごとに切り替えられない)。
- フォント名と行の高さは、`Table(font=..., line_height=...)` の指定がブロックにも効く。
- `schemaxl check` は `KeyValue` の項目も最悪ケースで検証する。合計は件数しだいで桁が増えるので、対象外。

## プリンタ・複合機の違いに備える

xlsx を紙に描くのは、印刷する PC の Excel とプリンタドライバなので、機種による違いは schemaxl からは
分からない。違いがあっても崩れにくいように、次の 2 つを用意している。

```python
page = A4(margin=mm(15), slack=mm(3), footer="{page} / {pages}")
```

- **余白** … 多くの機種は用紙の端の数 mm に印字できない。余白が 5mm より狭い辺があると `SchemaxlWarning` で
  知らせる(`margin` を省いたときの余白は 0)。ヘッダ / フッタの文字は余白の中央に置くので、文字が端から
  5mm 以内に来るときも知らせる(目安として、`header` / `footer` を付ける辺の余白は 14mm 以上にする)。
- **`slack`** … 少し大きく描かれただけで、右端の列や最後の行が次のページへ出るのを防ぐ遊び。余白を
  広げても、印字できる領域ごと狭くなるので遊びにはならない。`Fill` 列のある表は、そのぶん右側が空く。
  既定は 0。3mm なら、余白 15mm の A4 縦で高さ・幅とも約 1% 大きく描かれるところまで吸収する。

次のものは吸収できない。

- ドライバ側の拡大縮小(「用紙に合わせる」等)や、用紙・トレイの設定
- 印刷する PC に無いフォントが別のフォントに置き換わること(文字の幅が変わり、セルの中で見切れうる)

## アーキテクチャ

schemaxl は「制約を解く純粋関数」と「紙に書き出す副作用」を明確に分離します。

```
Pydantic モデル(単一の真実)
  → 制約解決(列幅計算・行高計算・改ページ位置決定) ※純粋関数群
  → 配置計画(どのセルに何を書くかの中間表現 = PlacementPlan)
  → 物理書き出し(openpyxl / PDF バックエンド)
```

| 層 | モジュール | 役割 |
| --- | --- | --- |
| モデル | `core/model.py` | `Layout` メタデータ、`Report` / `Table` 定義 |
| ブロック | `core/block.py` | 表の前後に置く `Text` / `KeyValue` / `Spacer` の宣言 |
| ページ設定 | `core/page.py` | `Page` / `Margin` と用紙(`A4` / `A3` / `B5` / `Letter`) |
| 単位 | `core/units.py` | `mm`, `pt` などの単位型 |
| overflow 戦略 | `core/overflow.py` | `Wrap`, `SplitBlock`, `Shrink` 等の収まらないときの戦略 |
| 制約解決 | `core/solver.py` | 列幅・行高・改ページの解決(**純粋関数**) |
| 静的検証 | `core/check.py` | 最悪ケースの行を solver に通す `check`(**純粋関数**)。CLI は `cli.py` |
| 仕様書 | `core/docs.py` | 宣言から Markdown の仕様書を作る `docs`(**純粋関数**) |
| 書式 | `core/style.py` | `HeaderStyle` と、配置・罫線・背景色の指定の検査 |
| セル値 | `core/values.py` | 値の型の保持と、書式適用後の表示文字列(幅計測の入力) |
| 配置計画 | `core/plan.py` | 配置計画の中間表現 `PlacementPlan` |
| 計測器 | `fonts.py` | フォントファイルの幅で測る `FontMetricsMeasurer`(`schemaxl[fonts]`) |
| バックエンド | `backends/base.py` | `Backend` プロトコル(出力ライブラリ非依存) |
| バックエンド | `backends/openpyxl_backend.py` | `PlacementPlan` → xlsx 書き出し |
| バックエンド | `backends/pdf_backend.py` | `PlacementPlan` → PDF 書き出し(`schemaxl[pdf]`) |

この分離により、ソルバ層はファイル I/O なしで単体テストでき(`tests/test_solver.py`)、バックエンドは差し替え可能になります。

## ディレクトリ構成

```
schemaxl/
├── pyproject.toml
├── README.md
├── LICENSE
├── .gitignore
├── src/
│   └── schemaxl/
│       ├── __init__.py             # 公開 API を re-export (Report, Table, Text, KeyValue, Spacer, Layout, HeaderStyle, FontMetricsMeasurer, PdfBackend, Page, Margin, A4, Auto, Fill, Wrap, SplitBlock, Shrink, mm, pt)
│       ├── fonts.py                # 実フォントの幅で測る FontMetricsMeasurer(optional extra)
│       ├── py.typed                # 型情報を同梱する印(PEP 561)
│       ├── core/
│       │   ├── __init__.py
│       │   ├── model.py            # Layout メタデータ、Report / Table 定義、render
│       │   ├── block.py            # 表の前後に置く Text / KeyValue / Spacer
│       │   ├── page.py             # Page / Margin と用紙(A4 / A3 / B5 / Letter)
│       │   ├── errors.py           # LayoutError 等の例外
│       │   ├── units.py            # mm, pt などの単位型
│       │   ├── overflow.py         # Wrap, Shrink 等の overflow 戦略
│       │   ├── style.py            # HeaderStyle と配置・罫線・背景色の指定
│       │   ├── solver.py           # 制約解決(列幅・行高・改ページ)※純粋関数群
│       │   └── plan.py             # 配置計画の中間表現(PlacementPlan)
│       ├── backends/
│       │   ├── __init__.py
│       │   ├── openpyxl_backend.py # PlacementPlan → xlsx 書き出し
│       │   └── pdf_backend.py      # PlacementPlan → PDF 書き出し(optional extra)
│       └── testing/                # 帳票のテスト用の部品(極端な値の行・配置計画のスナップショット)
├── docs/
│   └── playbook.md                 # 開発の手順
├── scripts/
│   └── check.sh                    # PR を出す前の検査(CI と同じ)
├── tests/
│   ├── __init__.py
│   ├── test_units.py               # 単位変換
│   ├── test_overflow.py            # overflow 戦略
│   ├── test_block.py               # 表の前後のブロックと合計行(I/O なし)
│   ├── test_page.py                # ページ設定(I/O なし)
│   ├── test_solver.py              # 制約解決(I/O なし)
│   ├── test_split_block.py         # 1 ページに入らない行を続ける SplitBlock
│   ├── test_openpyxl_backend.py    # xlsx の書き出しと読み戻し
│   ├── test_pdf_backend.py         # PDF の書き出しと読み戻し
│   └── test_render.py              # Report.render の E2E
└── examples/
    └── allergy_report.py           # README の API スケッチをそのまま動かす example
```

## インストール

```bash
pip install schemaxl
pip install "schemaxl[fonts]"   # 実フォントの幅で測る場合
pip install "schemaxl[pdf]"     # PDF を書き出す場合
```

開発版:

```bash
pip install -e ".[dev]"
```

開発の手順(機能の追加・不具合の調査・依存の更新・リリース)は
[開発プレイブック](https://github.com/yusuke0610/schemaxl/blob/main/docs/playbook.md) にまとめている。

## Roadmap

### MVP (v0.1)

- [x] `Table`(単一テーブルの帳票)
- [x] overflow 戦略: `Wrap`(折り返し)/ `Shrink`(フォント縮小、下限 pt 指定)
- [x] A4 縦・自動改ページ(`break_inside="avoid_row"`)
- [x] ヘッダ行の各ページ繰り返し
- [x] openpyxl バックエンド

### 将来構想

- [x] 制約の静的検証(`schemaxl check`): `max_length` と列幅・overflow 戦略を突き合わせ、破綻しうる組み合わせをレンダリング前に検出(#14)
- [x] 書式の宣言: 配置・太字・背景色・罫線(#10)・フォント名(#13)
- [x] ページ設定: 用紙(A3 / A4 / B5 / Letter)・辺ごとの余白・ヘッダ / フッタとページ番号(#11)
- [x] 実フォントによる文字幅の計測: `FontMetricsMeasurer`(#13)
- [x] 表の前後のブロック(`Text` / `KeyValue` / `Spacer`)と合計行(#16)
- [ ] 1 つの帳票に複数の表を置く・ブロックの入れ子・改ページ位置の指定(`break_before`)
- [x] overflow 戦略の追加: `Truncate`(省略記号で切り詰め)(#15)
- [x] overflow 戦略の追加: `SplitBlock`(1 ページに入らない行を次のページに続ける)(#15)
- [x] データプロファイリング: `schemaxl.profile`(実データの制約違反と見切れを、書き出す前にまとめて検出)(#18)
- [x] DB の `varchar(n)` と `max_length` の突き合わせ: `schemaxl.check_db`(#18)
- [x] 極端ケースデータの自動生成(`max_length` ぴったり等)+ スナップショットテスト支援: `schemaxl.testing`(#18)
- [x] 帳票仕様書(Markdown)の自動生成: `schemaxl docs`(#19)
- [x] PDF バックエンド: `PdfBackend`(#17)

その他の改善・不具合は [Issues](https://github.com/yusuke0610/schemaxl/issues) を参照。

## ライセンス

MIT
