"""Layout メタデータ、Report / Table 定義、ページ / 幅の指定。

- Layout:  Annotated 内で型の隣に置くレイアウト制約メタデータ。
- Auto / Fill: 列幅の指定。
- Report:  帳票の宣言基底クラス(ジェネリック)。
- Table:   表の定義。

制約解決や書き出しの実処理はここでは行わない(solver / backend が担当)。
`Report.render` は入力の検証と solver → backend への配線のみを受け持つ。
"""

from __future__ import annotations

import warnings
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    TypeVar,
    get_args,
    get_origin,
    get_type_hints,
)

from schemaxl.core.block import Block, KeyValue
from schemaxl.core.errors import (
    NON_BLOCKING_WARNING_KINDS,
    LayoutError,
    LayoutWarning,
    SchemaxlWarning,
)
from schemaxl.core.overflow import (
    OverflowStrategy,
    SplitBlock,
    TextMeasurer,
    Wrap,
    default_measure,
    normalize,
)
from schemaxl.core.page import Page
from schemaxl.core.style import (
    DEFAULT_LINE_HEIGHT,
    BorderStyle,
    HeaderStyle,
    HorizontalAlign,
    Total,
    VerticalAlign,
    check_align,
    check_bold,
    check_line_height,
    check_table_style,
    check_total,
)
from schemaxl.core.units import Length
from schemaxl.core.values import (
    CellValue,
    check_number_format,
    check_text,
    to_cell_value,
    total_of,
)

if TYPE_CHECKING:
    from schemaxl.backends.base import Backend, StrPath
    from schemaxl.core.plan import PlacementPlan

RowT = TypeVar("RowT")

# render が受け付ける 1 行の入力(MVP スコープ)。
# - dict:      キーがフィールド名にマップされる
# - Sequence:  モデルのフィールド宣言順で位置マップされる(タプル / リスト)
RowInput = dict[str, Any] | Sequence[Any]

# list 値を 1 セルへ結合するときの既定の区切り文字(`Layout.join` 未指定時)。
DEFAULT_JOIN = "、"


# --- 列幅の指定 -----------------------------------------------------------


class Width:
    """列幅指定の基底。"""


@dataclass(frozen=True)
class Auto(Width):
    """内容に応じて自動決定する。min / max で下限・上限を指定できる。

    `max` を指定すると内容幅がそこで頭打ちになり、はみ出した分は overflow 戦略
    (`Wrap` / `Shrink`)が引き取る。`max` 未指定でも overflow が宣言されていれば
    solver が既定の上限を課す。上限が無いと Auto 列は常に内容が 1 行で収まる幅を
    確保してしまい、戦略の出番が原理的に来ないため。
    """

    min: Length | None = None
    max: Length | None = None

    def __post_init__(self) -> None:
        if self.min is not None and self.max is not None and self.max < self.min:
            raise ValueError(
                f"Auto の max({self.max.to_pt():.1f}pt) が "
                f"min({self.min.to_pt():.1f}pt) を下回っている"
            )


@dataclass(frozen=True)
class Fill(Width):
    """行の残り幅を埋める。min で下限を指定できる。

    下限を割り込む構成は solver が `LayoutError` にする。幅 0 の列を黙って作ると、
    折り返しが 1 文字ずつに退化した帳票が出てしまうため。
    """

    min: Length | None = None


def normalize_width(width: Width | type[Width]) -> Width:
    """列幅指定を常にインスタンスへ正規化する。

    `width=Fill`(クラス参照)も `width=Fill()` も受け付ける。overflow 戦略の
    `overflow.normalize` と同じ扱いに揃えてある。
    """
    if isinstance(width, Width):
        return width
    if isinstance(width, type) and issubclass(width, Width):
        return width()  # 引数なしで構築できる指定のみ成功。
    raise TypeError(f"列幅指定ではない: {width!r}")


# --- レイアウト制約メタデータ ---------------------------------------------


@dataclass(frozen=True)
class Layout:
    """Annotated 内でフィールドに付与するレイアウト制約。

    例::

        child_name: Annotated[str, Field(...), Layout(header="児童名", width=Auto())]
    """

    header: str
    # 引数なしの指定はクラス参照でも可(normalize_width で正規化)。
    width: Width | type[Width] | None = None
    # 引数なし戦略はクラス参照でも可(overflow.normalize で正規化)。
    overflow: OverflowStrategy | type[OverflowStrategy] | None = None
    join: str | None = None  # list 値を 1 セルへ結合する際の区切り文字
    # Excel の表示書式("#,##0" / "yyyy/mm/dd" 等)。幅はこの書式で表示した文字列で測る。
    number_format: str | None = None
    # データセルの見た目。align 未指定なら Excel の既定(文字は左、数値・日付は右)。
    align: HorizontalAlign | None = None
    valign: VerticalAlign | None = None
    bold: bool = False
    # "sum" なら、表の最後に合計行を足してこの列の合計を書く。
    total: Total | None = None

    def __post_init__(self) -> None:
        # 表示を再現できない書式は幅を見積もれないので、宣言の時点で拒否する。
        if self.number_format is not None:
            check_number_format(self.number_format)
        check_text(self.header, "header")
        if self.join is not None:
            check_text(self.join, "join")
        check_align(self.align, self.valign)
        check_bold(self.bold)
        check_total(self.total)


# --- ボディ定義 -----------------------------------------------------------


@dataclass
class Table(Block):
    """表の定義。

    各フィールドの Layout から列を構成する。行モデルは通常 `Report[RowT]` の
    ジェネリクスから推論されるため、`bind` は省略可能。明示したい場合のみ
    Pydantic モデルを渡す。
    """

    bind: type[Any] | None = None
    # "auto"(行の途中での改ページ)は未対応。Excel の 1 行は紙をまたげないため、
    # 1 データ行を複数シート行へ分割する行モデルが要る(Block 階層 #16 と併せて設計する)。
    break_inside: Literal["avoid_row"] = "avoid_row"
    repeat_header: bool = True
    # ヘッダ行の書式。未指定なら標準の見た目(太字・背景色なし)。
    header_style: HeaderStyle | None = None
    # 表全体(ヘッダと全データ行)に引く格子の線種。未指定なら罫線なし。
    border: BorderStyle | None = None
    # 表全体のフォント名("游ゴシック" 等)。未指定なら Excel の標準フォント。
    font: str | None = None
    # 1 行の高さ(フォントサイズに対する比)。標準の行が高いフォントでは大きくする。
    line_height: float = DEFAULT_LINE_HEIGHT
    # 合計行(`Layout(total="sum")`)の 1 列目に書く見出し。
    total_label: str | None = None

    def __post_init__(self) -> None:
        if self.total_label is not None:
            check_text(self.total_label, "total_label")
        check_table_style(self.header_style, self.border, self.font)
        check_line_height(self.line_height)
        # 型を狭めても mypy を通さない利用者には届かない。黙って無視せず生成時に拒否する。
        if self.break_inside != "avoid_row":
            raise ValueError(
                f"未対応の break_inside: {self.break_inside!r}(現在は 'avoid_row' のみ)"
            )


@dataclass(frozen=True)
class Body:
    """`Report.body` を、表とその前後のブロックに分けたもの。"""

    before: tuple[Block, ...]
    table: Table
    after: tuple[Block, ...]

    @property
    def blocks(self) -> tuple[Block, ...]:
        return (*self.before, self.table, *self.after)

    @property
    def key_value(self) -> KeyValue | None:
        return next((block for block in self.blocks if isinstance(block, KeyValue)), None)


def parse_body(body: Any) -> Body:
    """`Report.body`(`Table` か、ブロックの並び)を検査して `Body` にする。"""
    if isinstance(body, Table):
        return Body((), body, ())
    if not isinstance(body, (list, tuple)):
        raise TypeError("body は Table か、ブロックのリストとして宣言する")
    for block in body:
        if not isinstance(block, Block):
            raise TypeError(f"body に並べられるのは Table や Text などのブロックだけ: {block!r}")
    tables = [n for n, block in enumerate(body) if isinstance(block, Table)]
    if len(tables) != 1:
        raise ValueError(f"body には Table を 1 つだけ置く({len(tables)} 個あった)")
    if sum(isinstance(block, KeyValue) for block in body) > 1:
        raise ValueError("body に置ける KeyValue は 1 つまで")
    n = tables[0]
    return Body(tuple(body[:n]), body[n], tuple(body[n + 1 :]))


# --- 列(モデルから抽出した solver 向けの中間表現)-----------------------


@dataclass(frozen=True)
class Column:
    """モデルの 1 フィールドから抽出した列定義。

    Annotated 内の `Layout` を読み取り、solver が参照しやすい形へ正規化したもの。
    width / overflow はここでインスタンスへ正規化済み(`Fill` / `Fill()` の差を吸収)。
    """

    index: int
    field_name: str
    header: str
    width: Width
    overflow: OverflowStrategy | None
    join: str | None
    number_format: str | None = None
    align: HorizontalAlign | None = None
    valign: VerticalAlign | None = None
    bold: bool = False
    total: Total | None = None


def columns_of(model: type[Any]) -> list[Column]:
    """Pydantic モデル(等)のフィールド宣言順に `Column` を抽出する。

    各フィールドの `Annotated[..., Layout(...)]` から列を構成する。Layout が
    付いていないフィールドは列にしない。width 省略時は `Auto()`。width / overflow は
    それぞれ `normalize_width` / `overflow.normalize` でインスタンスへ正規化する。
    """
    hints = get_type_hints(model, include_extras=True)
    columns: list[Column] = []
    index = 0
    for name, hint in hints.items():
        if not hasattr(hint, "__metadata__"):
            continue
        layout = next((m for m in get_args(hint)[1:] if isinstance(m, Layout)), None)
        if layout is None:
            continue
        overflow = normalize(layout.overflow) if layout.overflow is not None else None
        width = normalize_width(layout.width) if layout.width is not None else Auto()
        columns.append(
            Column(
                index=index,
                field_name=name,
                header=layout.header,
                width=width,
                overflow=overflow,
                join=layout.join,
                number_format=layout.number_format,
                align=layout.align,
                valign=layout.valign,
                bold=layout.bold,
                total=layout.total,
            )
        )
        index += 1
    return columns


def key_value_columns(block: KeyValue) -> list[Column]:
    """`KeyValue` の項目を、値を書く列(シートの 2 列目)の定義として取り出す。

    値の幅は表の列で決まるので、文字は折り返すのを既定にし、数値・日付も左に寄せる。
    """
    columns = columns_of(block.bind)
    for column in columns:
        for name, declared in (
            ("width", column.width != Auto()),
            ("total", column.total),
            ("SplitBlock", isinstance(column.overflow, SplitBlock)),
        ):
            if declared:
                raise ValueError(f"{column.field_name}: KeyValue の項目に {name} は指定できない")
    return [
        replace(
            column,
            index=1,
            overflow=column.overflow if column.overflow is not None else Wrap(),
            align=column.align if column.align is not None else "left",
        )
        for column in columns
    ]


def cell_value(column: Column, row: Any) -> CellValue:
    """1 セルの値(plan に載せる値と、幅計測に使う表示文字列)を得る。

    dict / モデルインスタンスの両方に対応。型は保ったまま(`int` を `"12"` にしない)、
    list 値は `Layout.join`(未指定なら `DEFAULT_JOIN`)で 1 セルへ結合する。
    """
    return _to_cell(column, _raw_value(column, row))


def total_value(column: Column, rows: Sequence[Any]) -> CellValue:
    """合計行の 1 セルの値。書式はその列のデータと同じ。"""
    return _to_cell(column, total_of([_raw_value(column, row) for row in rows], column.field_name))


def _raw_value(column: Column, row: Any) -> Any:
    if isinstance(row, dict):
        return row.get(column.field_name)
    return getattr(row, column.field_name, None)


def _to_cell(column: Column, raw: Any) -> CellValue:
    return to_cell_value(
        raw,
        join=column.join if column.join is not None else DEFAULT_JOIN,
        number_format=column.number_format,
        field_name=column.field_name,
    )


def _field_names(model: type[Any]) -> list[str]:
    """行モデルのフィールド名を宣言順で返す(Sequence 入力の位置マップに使う)。

    Pydantic モデルは `model_fields`(ClassVar 等の非フィールド注釈を含まない)を
    正とし、それ以外は型注釈の宣言順にフォールバックする。
    """
    fields: dict[str, Any] | None = getattr(model, "model_fields", None)
    if fields is not None:
        return list(fields)
    return list(get_type_hints(model))


class RowShapeError(ValueError):
    """Sequence 行の要素数が、行モデルのフィールド数と違う。"""


def _coerce_row(model: type[Any], row: RowInput) -> Any:
    """RowInput 1 件を行モデルへ変換する(Pydantic のデータ制約検証を通す)。"""
    if isinstance(row, dict):
        return model(**row)
    names = _field_names(model)
    if len(row) != len(names):
        raise RowShapeError(
            f"Sequence 行の要素数 {len(row)} が行モデルのフィールド数 {len(names)} と一致しない"
        )
    return model(**dict(zip(names, row)))


def _coerce_info(block: KeyValue | None, info: RowInput | None) -> Any:
    """`info` を `KeyValue` のモデルへ変換する。渡し忘れも、使われない値も黙って見逃さない。"""
    if block is None:
        if info is not None:
            raise ValueError("body に KeyValue が無いので、info は使われない")
        return None
    if info is None:
        raise ValueError("body に KeyValue があるので、info に値を渡す")
    return _coerce_row(block.bind, info)


def _report_warnings(layout_warnings: list[LayoutWarning], *, strict: bool) -> None:
    """solver が積んだ警告を strict に応じて扱う。

    solver は警告を送出せず `PlacementPlan.warnings` に積むだけなので、それを
    「落とす」のか「知らせて続行する」のかを決めるのがここ。

    - strict=True:  見切れ等が 1 件でもあれば `LayoutError`。見切れた帳票を黙って書き出さない。
    - strict=False: `SchemaxlWarning` として通知し、書き出しは続行する。

    `NON_BLOCKING_WARNING_KINDS` は strict でも止めずに常に通知だけする。`Truncate` による
    切り詰めは利用者が宣言した結果で、止めると `Truncate` が事実上使えない。狭い余白は、
    欠けるかどうかが印刷する機種しだいで、ここでは判断できない。
    """
    blocking = [w for w in layout_warnings if w.kind not in NON_BLOCKING_WARNING_KINDS]
    if strict and blocking:
        first = blocking[0]
        raise LayoutError(
            f"レイアウト警告 {len(blocking)} 件。最初の 1 件 — {first.describe()}"
            " — 警告を許容して書き出すなら strict=False",
            overage_pt=first.overage_pt,
        )
    for layout_warning in layout_warnings:
        warnings.warn(layout_warning.describe(), SchemaxlWarning, stacklevel=3)


# --- 帳票の宣言基底 -------------------------------------------------------


class Report(Generic[RowT]):
    """帳票の宣言基底クラス。

    サブクラスで page(ページ設定。A4(...) 等)と body をクラス属性として宣言する::

        class AllergyReport(Report[AllergyRow]):
            page = A4(orientation="portrait", margin=mm(15))
            body = Table(bind=AllergyRow)

    body には `Table` か、`Table` 1 つと `Text` / `KeyValue` / `Spacer` を上から順に並べたリストを
    書く。
    """

    page: Page
    body: Table | Sequence[Block]

    @classmethod
    def _bound_body(cls) -> Body:
        """body を表とその前後に分け、行モデルを表へ結び付ける。"""
        body = parse_body(cls.body)
        return replace(body, table=replace(body.table, bind=cls._row_model()))

    @classmethod
    def _row_model(cls) -> type[Any]:
        """行モデルを解決する。`Table.bind` 優先、なければ `Report[RowT]` から推論。"""
        table = parse_body(cls.body).table
        if table.bind is not None:
            return table.bind
        for klass in cls.__mro__:
            for base in getattr(klass, "__orig_bases__", ()):
                if get_origin(base) is Report:
                    arg = get_args(base)[0]
                    if isinstance(arg, type):
                        return arg
        raise LayoutError("Table に行モデルがバインドされていない(bind / Report ジェネリクス)")

    @classmethod
    def plan(
        cls,
        rows: list[RowInput],
        *,
        info: RowInput | None = None,
        measure: TextMeasurer | None = None,
        sheet_name: str | None = None,
    ) -> PlacementPlan:
        """rows を検証して制約を解き、配置計画(`PlacementPlan`)を返す。書き出しはしない。

        rows は dict のリスト(キー → フィールド名)またはタプル / リストの
        リスト(フィールド宣言順で位置マップ)を受け付ける。各行は内部で
        行モデルへ変換され、Pydantic のデータ制約で検証される。

        `info` は `KeyValue` に書く値。1 行ぶんと同じ形で渡し、同じように検証される。
        `KeyValue` を置いた帳票では必須。

        `measure` は文字幅の計測器(`(text, font_pt) -> pt`)。未指定なら
        `default_measure`(東アジア文字幅による近似)。レイアウト警告は送出せず
        `plan.warnings` に載せたまま返す(扱いを決めるのは `render` の `strict`)。
        """
        # solver は本モジュールへ依存するため、循環 import 回避で遅延 import する。
        from schemaxl.core.solver import solve

        body = cls._bound_body()
        row_model = cls._row_model()
        return solve(
            cls.page,
            body,
            [_coerce_row(row_model, row) for row in rows],
            info=_coerce_info(body.key_value, info),
            measure=measure if measure is not None else default_measure,
            sheet_name=sheet_name,
        )

    @classmethod
    def render(
        cls,
        rows: list[RowInput],
        path: StrPath,
        *,
        info: RowInput | None = None,
        measure: TextMeasurer | None = None,
        backend: Backend | None = None,
        sheet_name: str | None = None,
        strict: bool = True,
    ) -> None:
        """rows を帳票化して path に書き出す。`plan` を作って backend へ渡すだけの配線。

        - `info` / `measure` / `sheet_name` は `plan` と同じ。
        - `backend` は書き出し先の実装(`Backend`)。未指定なら openpyxl で xlsx を書く。
        - `strict=True`(既定)は、`Shrink` の下限でも収まらない等のレイアウト警告が
          1 件でもあれば `LayoutError` を送出し、ファイルを書き出さない。見切れた帳票を
          黙って出さないための既定。警告を承知で書き出したい場合は `strict=False`
          (`SchemaxlWarning` として通知したうえで続行する)。

        パイプライン: モデル → solver(制約解決)→ PlacementPlan → backend(書き出し)。
        """
        plan = cls.plan(rows, info=info, measure=measure, sheet_name=sheet_name)
        _report_warnings(plan.warnings, strict=strict)
        if backend is None:
            from schemaxl.backends.openpyxl_backend import OpenpyxlBackend

            backend = OpenpyxlBackend()
        backend.write(plan, path)
