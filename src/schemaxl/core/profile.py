"""実データの事前検査(`schemaxl.profile`)。

`check` は宣言だけを見る。こちらは実際に渡すデータを見て、`render` が失敗する行・見切れる行を
**最後まで** 集める(`render` は最初の 1 件で止まる)。

判定の基準をここに書くことはしない。行モデルの検証は Pydantic、セルに書ける値かは `cell_value`、
紙に収まるかは `solve` に任せ、`render` が使うものと同じにする。そのため `Profile.ok` が真なら、
同じデータと同じ計測器での `render(strict=True)` もレイアウトや値の問題では止まらない。

問題のある行は次の段へ渡せないので、除いて先へ進む(検証 → セルの値 → レイアウトの順)。
見切れの件数は、残った行だけで帳票を作ったときのもの。

I/O を持たない純粋関数。文面にセルの値は載せない(ログに個人情報が残るのを防ぐ)。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import AliasChoices, AliasPath, ValidationError

from schemaxl.core.errors import (
    WARNING_INVALID,
    WARNING_LAYOUT_ERROR,
    WARNING_NARROW_MARGIN,
    WARNING_TRUNCATED,
    WARNING_UNWRITABLE,
    LayoutError,
)
from schemaxl.core.model import (
    Auto,
    Body,
    Column,
    Report,
    RowInput,
    RowShapeError,
    _coerce_info,
    _coerce_row,
    _field_names,
    cell_value,
    columns_of,
)
from schemaxl.core.overflow import SplitBlock, TextMeasurer, Wrap, default_measure, fit
from schemaxl.core.page import Page
from schemaxl.core.plan import PlacementPlan
from schemaxl.core.values import CellValueError

# `describe` に載せる行番号の数。
_SHOWN_ROWS = 5

# 長さの上限を超えたことを表す Pydantic のエラーと、長さの単位。
_TOO_LONG = {"string_too_long": "文字", "bytes_too_long": "バイト", "too_long": "件"}

# Pydantic のエラーの ctx のうち、宣言した制約だけから決まるもの。ほかの項目(`error` など)が
# あるエラーは、文面に渡された値が混ざりうるので、種類の名前だけを載せる。
_DECLARED_CONTEXT = frozenset(
    {"gt", "ge", "lt", "le", "multiple_of", "min_length", "field_type", "actual_length"}
    | {"pattern", "expected", "max_digits", "decimal_places", "whole_digits"}
)


@dataclass(frozen=True)
class ProfileFinding:
    """データに見つかった問題 1 種類。同じ列の同じ問題は 1 件にまとめる。

    - kind:       `invalid`(行モデルの検証エラー)/ `unwritable`(セルに書けない値)/
                  `layout_error`(レイアウトが解けない)/ `overflow`(見切れる)/
                  `truncated`(`Truncate` による切り詰め)。
    - field_name: 原因のフィールド名。1 つの列に決まらなければ None。
    - rows:       該当する行。渡したリストの添字(0 始まり)なので `data[finding.rows[0]]` と使える。
                  ヘッダや合計行など、データの行でないところの問題では空。
    - overage_pt: 最も大きくはみ出したところの超過量(pt)。
    """

    message: str
    kind: str
    field_name: str | None = None
    rows: tuple[int, ...] = ()
    overage_pt: float | None = None

    def describe(self, total: int) -> str:
        """件数と割合・場所を添えた 1 行の説明。`total` は全体の件数。行は 1 件目から数える。"""
        name = f"{self.field_name}: " if self.field_name is not None else ""
        overage = f"(最大 {self.overage_pt:.1f}pt 超過)" if self.overage_pt is not None else ""
        text = f"[{self.kind}] {name}{self.message}{overage}"
        if not self.rows:
            return text
        shown = ", ".join(str(row + 1) for row in self.rows[:_SHOWN_ROWS])
        more = " ほか" if len(self.rows) > _SHOWN_ROWS else ""
        percent = 100 * len(self.rows) / total
        share = f"{percent:.1f}%" if percent >= 0.1 else "0.1% 未満"
        return f"{text} — {total:,} 件中 {len(self.rows):,} 件({share}): {shown} 件目{more}"


@dataclass(frozen=True)
class Profile:
    """`profile` の結果。`print(result)` で一覧を表示できる。"""

    total: int
    findings: tuple[ProfileFinding, ...]

    @property
    def ok(self) -> bool:
        """`render(strict=True)` を止める問題が無いか。`Truncate` の切り詰めは宣言どおりなので可。"""
        return all(finding.kind == WARNING_TRUNCATED for finding in self.findings)

    def __str__(self) -> str:
        if not self.findings:
            return f"{self.total:,} 件に問題は見つからなかった"
        return "\n".join(finding.describe(self.total) for finding in self.findings)


@dataclass
class _Group:
    """1 件の `ProfileFinding` にまとめる途中の集計。"""

    message: str
    rows: dict[int, None] = field(default_factory=dict)  # 重複を除き、順序を保つ
    overage_pt: float | None = None


class _Groups:
    """(種別, 列, 問題)ごとの集計。文面は、超過量が最も大きいところのものを残す。"""

    def __init__(self) -> None:
        self._groups: dict[tuple[str, str | None, object], _Group] = {}

    def add(
        self,
        kind: str,
        field_name: str | None,
        problem: object,
        message: str,
        row: int | None = None,
        overage_pt: float | None = None,
    ) -> None:
        group = self._groups.setdefault((kind, field_name, problem), _Group(message))
        if row is not None:
            group.rows[row] = None
        if overage_pt is not None and overage_pt > (group.overage_pt or 0.0):
            group.message, group.overage_pt = message, overage_pt

    def findings(self, field_names: Iterable[str]) -> list[ProfileFinding]:
        """列の宣言順に並べる。列に決まらないものは最後。"""
        order = {name: n for n, name in enumerate(field_names)}
        found = [
            ProfileFinding(group.message, kind, name, tuple(sorted(group.rows)), group.overage_pt)
            for (kind, name, _), group in self._groups.items()
        ]
        return sorted(found, key=lambda f: order.get(f.field_name or "", len(order)))


def profile(
    report: type[Report[Any]],
    rows: list[RowInput],
    *,
    info: RowInput | None = None,
    measure: TextMeasurer | None = None,
) -> Profile:
    """`rows` を `report` に流したときの問題を、書き出さずに集める。

    引数は `render` と同じ。`info` は 1 件だけなので集計せず、誤りがあれば `render` と同じ例外にする。
    `total` を数値でない列に付けたなど、データによらない宣言の誤りも例外のまま。
    合計が計算できない・レイアウトが行によらず解けない場合は、見切れまでは調べない。
    """
    body = report._bound_body()
    model = report._row_model()
    columns = columns_of(model)
    record = _coerce_info(body.key_value, info)

    valid, findings = _validate(model, rows)
    writable, unwritable = _check_cells(columns, valid)
    findings += unwritable
    measure = measure if measure is not None else default_measure
    findings += _check_layout(report.page, body, columns, writable, record, measure)
    return Profile(len(rows), tuple(findings))


def _validate(
    model: type[Any], rows: list[RowInput]
) -> tuple[dict[int, Any], list[ProfileFinding]]:
    """行モデルの検証。通った行(添字 → 変換後の行)と、検証エラーを列・制約ごとにまとめたもの。"""
    places = _places(model)
    valid: dict[int, Any] = {}
    groups = _Groups()
    longest: dict[tuple[str | None, str], int] = {}
    errors: list[tuple[int, str | None, str, str | None]] = []
    for n, row in enumerate(rows):
        try:
            valid[n] = _coerce_row(model, row)
        except RowShapeError as error:
            errors.append((n, None, str(error), None))
        except ValidationError as error:
            for details in error.errors():
                name, inner = _locate(places, details["loc"])
                problem = _describe_error(details, inner)
                errors.append((n, name, problem, _TOO_LONG.get(details["type"])))
                length = _length(details)
                if length is not None:
                    longest[name, problem] = max(length, longest.get((name, problem), 0))
    for n, name, problem, unit in errors:
        length = longest.get((name, problem))
        measured = f"(渡された値の最長は {length:,} {unit})" if length is not None else ""
        groups.add(WARNING_INVALID, name, problem, problem + measured, n)
    return valid, groups.findings(_field_names(model))


def _places(model: type[Any]) -> list[tuple[tuple[Any, ...], str]]:
    """Pydantic が返すエラーの場所と、フィールド名の対応。場所はフィールド名か別名(alias)になる。"""
    places: list[tuple[tuple[Any, ...], str]] = []
    fields: dict[str, Any] = getattr(model, "model_fields", {})
    for name, info in fields.items():
        alias = info.validation_alias
        for choice in alias.choices if isinstance(alias, AliasChoices) else [alias]:
            if isinstance(choice, AliasPath):
                places.append((tuple(choice.path), name))
            elif choice is not None:
                places.append(((choice,), name))
    places += [((name,), name) for name in _field_names(model)]
    # `a` と `a.b` が別のフィールドを指すこともあるので、長く一致するほうを選ぶ。
    return sorted(places, key=lambda place: -len(place[0]))


def _locate(
    places: list[tuple[tuple[Any, ...], str]], loc: tuple[Any, ...]
) -> tuple[str | None, tuple[Any, ...]]:
    """エラーの場所を(フィールド名, フィールドの中での位置)に分ける。

    どのフィールドでもない場所(宣言に無いキーなど)は、データ由来の文字列なので名前にしない。
    """
    for path, name in places:
        if loc[: len(path)] == path:
            return name, loc[len(path) :]
    return None, ()


def _length(details: Mapping[str, Any]) -> int | None:
    """長さの上限を超えた値の長さ。前後の空白を除くなどの変換をする前の、渡されたままの長さ。"""
    if details["type"] not in _TOO_LONG:
        return None
    value = details["input"]
    if isinstance(value, (str, bytes, list, tuple, set, frozenset, dict)):
        return len(value)
    return None  # 数値を文字列に変換した等。渡された値の長さは数えられない


def _describe_error(details: Mapping[str, Any], inner: tuple[Any, ...]) -> str:
    """検証エラー 1 件の説明。渡された値は含めない。`inner` はフィールドの中での位置。"""
    kind: str = details["type"]
    context: dict[str, Any] = details.get("ctx", {})
    of_item = "要素が " if any(isinstance(part, int) for part in inner) else ""
    if kind in _TOO_LONG:
        return f"{of_item}max_length={context['max_length']} を超える"
    if kind == "missing":
        return "値が渡されていない"
    if kind in ("value_error", "assertion_error"):
        return f"{of_item}行モデルの検証関数が受け付けない({kind})"
    # url が付くのは Pydantic 自身のエラーだけ。独自のエラーは文面に何が入るか分からない。
    if "url" in details and context.keys() <= _DECLARED_CONTEXT:
        return f"{of_item}{kind}: {details['msg']}"
    return f"{of_item}{kind}"


def _check_cells(
    columns: list[Column], rows: dict[int, Any]
) -> tuple[dict[int, Any], list[ProfileFinding]]:
    """セルに書けない値(NaN・制御文字など)のある行を分ける。"""
    writable: dict[int, Any] = {}
    groups = _Groups()
    for n, row in rows.items():
        failed = False
        for column in columns:
            try:
                cell_value(column, row)
            except ValueError as error:
                failed = True
                # 値の `__str__` などが送出したものは、文面に何が入るか分からない。
                message = (
                    str(error).removeprefix(f"{column.field_name}: ")
                    if isinstance(error, CellValueError)
                    else "値をセルに書く形へ変換できない"
                )
                groups.add(WARNING_UNWRITABLE, column.field_name, None, message, n)
        if not failed:
            writable[n] = row
    return writable, groups.findings(column.field_name for column in columns)


def _check_layout(
    page: Page,
    body: Body,
    columns: list[Column],
    rows: dict[int, Any],
    info: Any,
    measure: TextMeasurer,
) -> list[ProfileFinding]:
    """レイアウトを解き、解けない原因の行と、見切れる行を集める。"""
    # solver は model に依存するので、循環 import 回避で遅延 import する。
    from schemaxl.core.solver import solve_rows

    field_names = [column.field_name for column in columns]
    findings: list[ProfileFinding] = []
    while True:
        indexes = list(rows)
        try:
            plan, data_rows = solve_rows(
                page, body, list(rows.values()), info=info, measure=measure
            )
        except CellValueError as error:
            # データのセルは調べてあるので、合計が計算できない場合。どの行のせいとも言えない。
            field_name, _, message = str(error).partition(": ")
            return [*findings, ProfileFinding(message, WARNING_UNWRITABLE, field_name)]
        except LayoutError as error:
            misfits = _misfits(page, body, columns, rows, measure, error)
            if misfits:
                findings += misfits
                excluded = {n for finding in misfits for n in finding.rows}
                rows = {n: row for n, row in rows.items() if n not in excluded}
                continue
            # 列幅の合計、ヘッダや表の前後のブロックなど、どの行のせいとも言えないもの。
            message = f"レイアウトが解けない: {error}"
            if error.row is not None:
                message = "表の前のブロックとヘッダの下に、1 行も置けない"
            finding = ProfileFinding(message, WARNING_LAYOUT_ERROR, overage_pt=error.overage_pt)
            return [*findings, finding]
        sources = {sheet_row: indexes[n] for sheet_row, n in data_rows.items()}
        return findings + _summarize(plan, sources, field_names)


def _summarize(
    plan: PlacementPlan, sources: Mapping[int, int], field_names: list[str]
) -> list[ProfileFinding]:
    """plan の警告を、列と種別ごとにまとめる。`sources` は、シートの行 → 元のデータの行番号。"""
    groups = _Groups()
    for warning in plan.warnings:
        if warning.kind == WARNING_NARROW_MARGIN:  # データによらない。`check` が知らせる
            continue
        above = warning.row is None or warning.row <= plan.header_first_row
        row = sources.get(warning.row) if warning.row is not None else None
        if row is not None:
            message = warning.message
        elif above:
            message = f"ヘッダまたは表の前のブロックで: {warning.message}"
        else:
            message = f"合計行または表の後のブロックで: {warning.message}"
        problem = None if row is not None else above
        groups.add(warning.kind, warning.field_name, problem, message, row, warning.overage_pt)
    return groups.findings(field_names)


def _misfits(
    page: Page,
    body: Body,
    columns: list[Column],
    rows: dict[int, Any],
    measure: TextMeasurer,
    cause: LayoutError,
) -> list[ProfileFinding]:
    """レイアウトが解けない原因になっている行。`cause` は `solve` が送出したもの。

    幅で解けない行があれば、高さは調べない(除いた後の列幅で、呼び出し側がもう一度調べる)。
    """
    from schemaxl.core.solver import (
        RowSize,
        key_value_labels,
        resolve_auto_width,
        resolve_column_widths,
        resolve_header_height,
        resolve_row_parts,
        resolve_row_sizes,
        usable_width_pt,
    )

    table = body.table
    labels = key_value_labels(body)
    field_names = [column.field_name for column in columns]
    groups = _Groups()

    def widths_of(some: list[Any]) -> dict[int, float]:
        return resolve_column_widths(table, some, page, measure=measure, labels=labels)

    def auto_width(column: Column, some: list[Any]) -> float:
        return resolve_auto_width(
            table, column, some, page, column_count=len(columns), measure=measure, labels=labels
        )

    try:
        widths = widths_of(list(rows.values()))
    except LayoutError:
        try:
            widths_of([])
        except LayoutError:  # データが無くても解けない。行のせいではない
            return []
        # データが無いときの幅。ここからいちばん広がる列を原因とみなす。
        narrowest = {c.index: auto_width(c, []) for c in columns if isinstance(c.width, Auto)}
        for n, row in rows.items():
            try:
                widths_of([row])
            except LayoutError as error:
                grown = {i: auto_width(columns[i], [row]) - pt for i, pt in narrowest.items()}
                groups.add(
                    WARNING_LAYOUT_ERROR,
                    field_names[max(grown, key=grown.__getitem__)],
                    "width",
                    "この行だけで、列幅の合計が用紙の幅を超える",
                    n,
                    error.overage_pt,
                )
        return groups.findings(field_names)

    def sizes_of(some: list[Any]) -> list[RowSize]:
        return resolve_row_sizes(table, some, widths, measure=measure)

    def tallest(row: Any) -> str:
        """いちばん高いセルの列。`SplitBlock` の列は、書き始めるのに要る 2 行までしか数えない。"""

        def line_count(column: Column) -> int:
            cell = cell_value(column, row)
            if not isinstance(column.overflow, Wrap) or not cell.wrappable:
                return 1
            width_pt = usable_width_pt(widths[column.index])
            count = len(fit(cell.display, width_pt, column.overflow, measure=measure).lines)
            return min(count, 2) if isinstance(column.overflow, SplitBlock) else count

        return max(columns, key=line_count).field_name

    header_pt = resolve_header_height(table, widths, measure=measure)
    sizes = sizes_of(list(rows.values()))
    for (n, row), size in zip(rows.items(), sizes):
        try:
            resolve_row_parts(table, {0: size}, page, header_height_pt=header_pt)
        except LayoutError as error:
            if error.row is None:  # ヘッダだけで収まらない。行のせいではない
                break
            groups.add(
                WARNING_LAYOUT_ERROR,
                tallest(row),
                "height",
                "折り返した行の高さが、1 ページか Excel の行の高さの上限(409pt)に収まらない",
                n,
                error.overage_pt,
            )
    found = groups.findings(field_names)
    if found or cause.row is None or cause.overage_pt is None:
        return found

    # どの行も 1 ページには入るので、最初の行が、表の前のブロックの下の残りに入らない場合。
    # その行を除くと次の行が最初になるので、入る行が出てくるまでをまとめて原因とする。
    room_pt = sizes[cause.row].minimum_pt - cause.overage_pt
    if sizes_of([{}])[0].minimum_pt > room_pt:  # 空の行も入らない。行のせいではない
        return []
    for (n, row), size in zip(rows.items(), sizes):
        if size.minimum_pt <= room_pt:
            break
        groups.add(
            WARNING_LAYOUT_ERROR,
            tallest(row),
            "first",
            "最初の行として、表の前のブロックとヘッダの下に収まらない",
            n,
            size.minimum_pt - room_pt,
        )
    return groups.findings(field_names)
