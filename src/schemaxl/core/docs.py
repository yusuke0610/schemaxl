"""帳票の宣言から、仕様書(Markdown)を作る(`schemaxl docs` の本体)。

仕様書はコードから作るので、実装と食い違わない。列の表は `_ITEMS` の並びから組み立てる。
`Layout` に項目を足したら、ここに 1 行足せば仕様書にも載る。

I/O を持たない純粋関数。CLI(`schemaxl.cli`)はこれを呼んで表示するだけ。
"""

from __future__ import annotations

import inspect
import re
import types
import typing
from collections.abc import Callable, Collection, Iterable, MutableSequence, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal, get_args, get_origin

from pydantic.fields import FieldInfo

from schemaxl.core.block import Block, KeyValue, Spacer, Text
from schemaxl.core.check import WorstCase, is_error, worst_case
from schemaxl.core.errors import LayoutError, LayoutWarning
from schemaxl.core.fields import field_info, unwrap
from schemaxl.core.model import (
    DEFAULT_JOIN,
    Auto,
    Body,
    Column,
    Fill,
    Layout,
    Report,
    Table,
    columns_of,
    key_value_columns,
)
from schemaxl.core.overflow import (
    DEFAULT_FONT_PT,
    Shrink,
    SplitBlock,
    TextMeasurer,
    Truncate,
    Wrap,
    default_measure,
)
from schemaxl.core.page import Page
from schemaxl.core.style import DEFAULT_LINE_HEIGHT
from schemaxl.core.units import Length

# 指定が無いことを示す。
_NONE = "—"

_ORIENTATIONS = {"portrait": "縦", "landscape": "横"}
_ALIGNS = {"left": "左", "center": "中央", "right": "右"}
_VALIGNS = {"top": "上", "center": "中央", "bottom": "下"}
_BORDERS = {"hair": "極細線", "thin": "細線", "medium": "中線"}


# --- Markdown -------------------------------------------------------------


def _text(value: str) -> str:
    """文字列を、表の中でもそのまま表示される Markdown にする。"""
    escaped = re.sub(r"([\\`*_\[\]<>|~#&])", r"\\\1", value)
    return re.sub(r"\r\n|\r|\n", "<br>", escaped)


def _code(value: str, *, in_table: bool = True) -> str:
    """文字列をコードとして表示する Markdown にする。"""
    # 中にあるバッククォートの並びより長い囲みを使う。
    fence = "`" * (max((len(run) for run in re.findall(r"`+", value)), default=0) + 1)
    # 両端の空白は 1 つずつ削られる(空白だけの場合は削られない)。バッククォートは囲みとくっつく。
    trimmed = value.startswith(" ") and value.endswith(" ") and value.strip(" ") != ""
    pad = " " if trimmed or value.startswith("`") or value.endswith("`") else ""
    shown = value.replace("\n", "\\n").replace("\r", "\\r")
    if in_table:  # コードの中の "|" も区切りとして読まれる
        shown = shown.replace("|", "\\|")
    return f"{fence}{pad}{shown}{pad}{fence}"


def _table(headers: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    lines = [headers, ["---"] * len(headers), *rows]
    return [f"| {' | '.join(line)} |" for line in lines]


# --- 列の項目 -------------------------------------------------------------


@dataclass(frozen=True)
class _Field:
    """1 列ぶんの宣言。型注釈と、その途中の制約を読み取ったもの。"""

    column: Column
    annotation: Any
    metadata: list[Any]
    info: FieldInfo


def _read_field(model: type[Any], column: Column) -> _Field:
    info = field_info(model, column.field_name)
    if info is None:  # Pydantic のモデルではない行モデル(dataclass など)
        hint = typing.get_type_hints(model, include_extras=True)[column.field_name]
        info = FieldInfo.from_annotation(hint)
    annotation, metadata = unwrap(info.annotation)
    return _Field(column, annotation, [*metadata, *info.metadata], info)


def _length(length: Length) -> str:
    return f"{length.value:g}{length.unit}"


def _type(annotation: Any) -> str:
    """型の表示名。いちばん外側の `Optional` は外す(空欄可かどうかは制約の側に書く)。"""
    annotation, _ = unwrap(annotation)
    if annotation is Ellipsis:
        return "..."
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is Literal:
        return " / ".join(str(arg.value if isinstance(arg, Enum) else arg) for arg in args)
    if origin in (typing.Union, types.UnionType):
        return " | ".join(_type(arg) for arg in args if arg is not type(None))
    if origin is not None:
        name = getattr(origin, "__name__", str(origin))
        return f"{name}[{', '.join(map(_element_type, args))}]"
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return " / ".join(str(member.value) for member in annotation)
    return getattr(annotation, "__name__", str(annotation))


def _element_type(annotation: Any) -> str:
    """`list[...]` などの中の型の表示名。`None` を許すことも、ここにしか書けないので残す。"""
    if annotation is type(None):
        return "None"
    return f"{_type(annotation)} | None" if _accepts_none(annotation) else _type(annotation)


def _is_collection(annotation: Any) -> bool:
    """件数を数える型か(`max_length` が文字数ではなく件数になる)。"""
    kind = get_origin(annotation) or annotation
    return (
        isinstance(kind, type)
        and issubclass(kind, Collection)
        and not issubclass(kind, (str, bytes))
    )


def _branches(annotation: Any) -> list[Any]:
    """`A | B` の選択肢(None を除く)。`A | B` でなければ空。"""
    if get_origin(annotation) not in (typing.Union, types.UnionType):
        return []
    return [arg for arg in get_args(annotation) if arg is not type(None)]


def _is_joined(annotation: Any) -> bool:
    """区切り文字で結合してセルに書く値を取りうるか(`to_cell_value` が結合するのは list と tuple)。"""
    annotation, _ = unwrap(annotation)
    kind = get_origin(annotation) or annotation
    if kind in (Sequence, MutableSequence):  # Pydantic は list か tuple のまま受け取る
        return True
    if isinstance(kind, type) and issubclass(kind, (list, tuple)):
        return True
    return any(map(_is_joined, _branches(annotation)))


def _accepts_none(annotation: Any) -> bool:
    if get_origin(annotation) is typing.Annotated:
        return _accepts_none(get_args(annotation)[0])
    if get_origin(annotation) in (typing.Union, types.UnionType):
        return any(_accepts_none(arg) for arg in get_args(annotation))
    return annotation is type(None)


# 制約を表す属性名 → 表示。Pydantic は同じ制約をいくつかの型で持つので、型ではなく属性で読む。
_CONSTRAINTS: dict[str, Callable[[Any, str], str]] = {
    "min_length": lambda value, unit: f"最小 {value} {unit}",
    "max_length": lambda value, unit: f"最大 {value} {unit}",
    "gt": lambda value, _: f"{value} より大きい",
    "ge": lambda value, _: f"{value} 以上",
    "lt": lambda value, _: f"{value} 未満",
    "le": lambda value, _: f"{value} 以下",
    "multiple_of": lambda value, _: f"{value} の倍数",
    "max_digits": lambda value, _: f"最大 {value} 桁",
    "decimal_places": lambda value, _: f"小数 {value} 桁まで",
    "pattern": lambda value, _: f"形式 {_code(getattr(value, 'pattern', value))}",
}


def _constraints(annotation: Any, metadata: Iterable[Any]) -> list[str]:
    """データ制約の説明。表示の仕方を知らない制約は、黙って落とさず型の名前を載せる。"""
    unit = "件" if _is_collection(annotation) else "文字"
    known: dict[str, str] = {}
    unknown: list[str] = []

    def read(items: Iterable[Any]) -> None:
        for item in items:
            if isinstance(item, Layout):
                continue
            nested = getattr(item, "metadata", None)
            if nested is not None:  # Optional の内側に書かれた Field(...)
                read(nested)
                continue
            # 同じ制約が重なったら、Pydantic と同じく後のものが有効。
            found = {
                name: show(getattr(item, name), unit)
                for name, show in _CONSTRAINTS.items()
                if getattr(item, name, None) is not None
            }
            known.update(found)
            if not found:
                unknown.append(_code(type(item).__name__))

    read(metadata)
    shown = [*(known[name] for name in _CONSTRAINTS if name in known), *unknown]
    # 中の型に付いた制約は、何に対するものかを添える。
    if _is_collection(annotation):
        for arg in get_args(annotation):
            shown += [f"要素は{text}" for text in _constraints(*unwrap(arg))]
    for arg in _branches(annotation):
        shown += [f"{_text(_type(arg))} は{text}" for text in _constraints(*unwrap(arg))]
    return shown


def _constraint_text(item: _Field) -> str:
    shown = _constraints(item.annotation, item.metadata)
    if _accepts_none(item.info.annotation):
        shown.append("空欄可")
    return "、".join(shown) or _NONE


def _width(item: _Field) -> str:
    width = item.column.width
    if isinstance(width, Auto):
        limits = [
            f"{name} {_length(limit)}"
            for name, limit in (("下限", width.min), ("上限", width.max))
            if limit is not None
        ]
        return f"自動({'、'.join(limits)})" if limits else "自動"
    if isinstance(width, Fill):
        return f"残り幅(下限 {_length(width.min)})" if width.min is not None else "残り幅"
    return _code(type(width).__name__)


def _overflow(item: _Field) -> str:
    strategy = item.column.overflow
    if strategy is None:
        return _NONE
    if isinstance(strategy, SplitBlock):
        return "折り返す(1 ページに入らなければ、次のページに続ける)"
    if isinstance(strategy, Wrap):
        return "折り返す"
    if isinstance(strategy, Shrink):
        return f"{strategy.min_pt:g}pt まで縮小"
    if isinstance(strategy, Truncate):
        return f"切り詰めて {_code(strategy.marker)} を付ける" if strategy.marker else "切り詰める"
    return _code(type(strategy).__name__)


def _align(item: _Field) -> str:
    column = item.column
    shown = [
        f"{axis}: {names[value]}"
        for axis, names, value in (
            ("横", _ALIGNS, column.align),
            ("縦", _VALIGNS, column.valign),
        )
        if value is not None
    ]
    return "、".join(shown) or _NONE


def _join(item: _Field) -> str:
    if not _is_joined(item.annotation):
        return _NONE
    join = item.column.join if item.column.join is not None else DEFAULT_JOIN
    return _code(join) if join else "なし"


# (見出し, 値, 必ず載せるか)。必ずでない項目は、どれかの列に指定があるときだけ載せる。
_ITEMS: tuple[tuple[str, Callable[[_Field], str], bool], ...] = (
    ("#", lambda item: str(item.column.index + 1), True),
    ("列", lambda item: _text(item.column.header), True),
    ("フィールド", lambda item: _code(item.column.field_name), True),
    ("型", lambda item: _text(_type(item.annotation)), True),
    ("データの制約", _constraint_text, True),
    ("幅", _width, True),
    ("収まらないとき", _overflow, True),
    ("区切り文字", _join, False),
    (
        "表示形式",
        lambda item: _code(item.column.number_format) if item.column.number_format else _NONE,
        False,
    ),
    ("配置", _align, False),
    ("合計行", lambda item: "合計" if item.column.total else _NONE, False),
    ("太字", lambda item: "○" if item.column.bold else _NONE, False),
    ("説明", lambda item: _text(item.info.description or "") or _NONE, False),
)


# `KeyValue` の項目。値の幅は表の列で決まり、すべて 2 列目から始まるので、番号と幅は載せない。
_KEY_VALUE_ITEMS = tuple(
    ("項目" if title == "列" else title, value, always)
    for title, value, always in _ITEMS
    if title not in ("#", "幅")
)


def _column_table(
    model: type[Any],
    columns: list[Column],
    shown_items: tuple[tuple[str, Callable[[_Field], str], bool], ...] = _ITEMS,
) -> list[str]:
    fields = [_read_field(model, column) for column in columns]
    shown: list[tuple[str, list[str]]] = []
    for title, value, always in shown_items:
        values = [value(item) for item in fields]
        if always or any(text != _NONE for text in values):
            shown.append((title, values))
    return _table([title for title, _ in shown], zip(*(values for _, values in shown)))


# --- 用紙と表 -------------------------------------------------------------


def _margin(page: Page) -> str:
    margins = page.margins()
    sides = (margins.top, margins.right, margins.bottom, margins.left)
    if len(set(sides)) == 1:
        return _length(margins.top)
    return "、".join(f"{name} {_length(side)}" for name, side in zip("上右下左", sides))


def _rows_per_page(
    page: Page, body: Body, worst: WorstCase, measure: TextMeasurer | None
) -> str | None:
    """1 ページに入る行数の見積もり。見出しの高さも改ページも solver に計算させる。

    表の前にブロックがあれば 1 ページ目は少なくなるので、2 ページ目以降の行数を見積もる。
    """
    from schemaxl.core.solver import (
        RowSize,
        key_value_labels,
        resolve_column_widths,
        resolve_header_height,
        resolve_row_parts,
    )

    measure = measure if measure is not None else default_measure

    table = body.table

    def count(size: RowSize, header_pt: float, limit: int) -> int:
        """大きさ `size` の行が 1 ページ目に入る数。`limit` 行を超える分は数えない。

        1 行が 1 ページに入らず、次のページに続くなら 0。
        """
        if body.before and not table.repeat_header:
            header_pt = 0.0  # 見出しは 1 ページ目にしか無い
        # 0 行目から始めて最初に改ページする行の番号が、1 ページ目に入る行数。
        sizes = dict.fromkeys(range(limit + 1), size)
        parts = resolve_row_parts(table, sizes, page, header_height_pt=header_pt)
        return next((part.index for part in parts if part.new_page), limit)

    row_pt = DEFAULT_FONT_PT * table.line_height
    try:
        # 行が無ければ Auto の列が見出しぶんの幅で済むので、見出しは最も低くなる。
        widths = resolve_column_widths(
            table, [], page, measure=measure, labels=key_value_labels(body)
        )
        header_pt = resolve_header_height(table, widths, measure=measure)
        most = count(RowSize(row_pt), header_pt, int(page.printable_size_pt()[1] / row_pt) + 1)
    except LayoutError:
        return None
    shown = f"最大 {most} 行(どの行も 1 行に収まる場合)"
    # 最悪ケースの分からない列があると、最も少ない場合は見積もれない。
    if worst.heights is not None and worst.complete:
        header_pt, highest = worst.heights
        fewest = count(highest, header_pt, most)
        if fewest == 0:
            shown += "。1 ページに入らない行は、次のページに続ける"
        elif fewest < most:
            shown += f"、最小 {fewest} 行(どの行も最も高くなる場合)"
    return shown


def _header_style(table: Table) -> str | None:
    style = table.header_style
    if style is None:
        return None
    shown = [
        f"横: {_ALIGNS[style.align]}" if style.align else "",
        f"縦: {_VALIGNS[style.valign]}" if style.valign else "",
        "太字" if style.bold else "",
        f"背景色 {_code(style.background)}" if style.background else "",
    ]
    return "、".join(text for text in shown if text) or None


def _block(block: Block) -> str:
    """ブロック 1 つの説明。"""
    if isinstance(block, Text):
        styles = [
            f"{block.font_pt:g}pt" if block.font_pt != DEFAULT_FONT_PT else "",
            "太字" if block.bold else "",
            f"横: {_ALIGNS[block.align]}" if block.align else "",
        ]
        style = "、".join(text for text in styles if text)
        return f"文字: {_code(block.text, in_table=False)}" + (f"({style})" if style else "")
    if isinstance(block, Spacer):
        return f"空き: {_length(block.height)}"
    if isinstance(block, KeyValue):
        return "項目(項目名と値を 1 行ずつ)"
    if isinstance(block, Table):
        return "表"
    return _code(type(block).__name__)


def _summary(page: Page, body: Body, rows_per_page: str | None) -> list[str]:
    table = body.table
    items = (
        ("用紙", f"{_text(page.size.name)} {_ORIENTATIONS[page.orientation]}"),
        ("余白", _margin(page)),
        ("遊び", f"幅・高さとも {_length(page.slack)}" if page.slack.value else None),
        ("ヘッダ", _code(page.header, in_table=False) if page.header else None),
        ("フッタ", _code(page.footer, in_table=False) if page.footer else None),
        ("見出し行", "各ページで繰り返す" if table.repeat_header else "最初のページだけ"),
        ("見出し行の書式", _header_style(table)),
        ("罫線", _BORDERS[table.border] if table.border else None),
        ("フォント", _text(table.font) if table.font else None),
        (
            "行の高さ",
            f"文字の大きさの {table.line_height:g} 倍"
            if table.line_height != DEFAULT_LINE_HEIGHT
            else None,
        ),
        ("合計行の見出し", _text(table.total_label) if table.total_label else None),
        ("1 ページの行数" + ("(2 ページ目以降)" if body.before else ""), rows_per_page),
    )
    return [f"- {name}: {value}" for name, value in items if value is not None]


def _finding(finding: LayoutWarning) -> str:
    severity = "**要修正**" if is_error(finding) else "確認"
    place = f"列 {finding.col}: " if finding.col is not None else ""
    return f"- {severity}: {place}{_text(finding.message)}"


def docs(report: type[Report[Any]], *, measure: TextMeasurer | None = None) -> str:
    """`report` の宣言から、帳票の仕様書を Markdown で作る。

    題名はクラスの docstring の 1 行目(無ければクラス名)。`check` の検出結果も
    「確認事項」として載せる。`measure` は `check` / `render` と同じ文字幅計測器。
    """
    model = report._row_model()
    body = report._bound_body()
    worst = worst_case(report, measure=measure)
    title, *rest = inspect.cleandoc(report.__doc__ or report.__name__).split("\n", 1)
    sections = [
        [f"# {_text(title)}"],
        ["\n".join(rest).strip()],
        _summary(report.page, body, _rows_per_page(report.page, body, worst, measure)),
    ]
    if len(body.blocks) > 1:
        order = [f"{n}. {_block(block)}" for n, block in enumerate(body.blocks, start=1)]
        sections += [["## 構成(上から順)"], order]
    if body.key_value is not None:
        items = key_value_columns(body.key_value)
        sections += [
            ["## 項目"],
            _column_table(body.key_value.bind, items, _KEY_VALUE_ITEMS),
        ]
    sections += [["## 列"], _column_table(model, columns_of(model))]
    if worst.findings:
        sections += [["## 確認事項"], [_finding(finding) for finding in worst.findings]]
    blocks = ("\n".join(section) for section in sections)
    return "\n\n".join(block for block in blocks if block) + "\n"
