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

from pydantic import ValidationError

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
    _coerce_info,
    _coerce_row,
    cell_value,
    columns_of,
)
from schemaxl.core.overflow import DEFAULT_FONT_PT, TextMeasurer, Wrap, default_measure, fit
from schemaxl.core.page import Page
from schemaxl.core.plan import PlacementPlan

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
    fields: dict[str, Any] = getattr(model, "model_fields", {})
    # Pydantic はエラーの場所を別名(alias)で返す。
    names = {
        alias: name
        for name, info in fields.items()
        if isinstance(alias := info.validation_alias, str)
    }
    valid: dict[int, Any] = {}
    groups = _Groups()
    longest: dict[tuple[str | None, str], int] = {}
    errors: list[tuple[int, str | None, str, str | None]] = []
    for n, row in enumerate(rows):
        try:
            valid[n] = _coerce_row(model, row)
        except ValidationError as error:
            for details in error.errors():
                place = details["loc"]
                name = names.get(str(place[0]), str(place[0])) if place else None
                problem = _describe_error(details)
                errors.append((n, name, problem, _TOO_LONG.get(details["type"])))
                length = _length(details)
                if length is not None:
                    longest[name, problem] = max(length, longest.get((name, problem), 0))
    for n, name, problem, unit in errors:
        length = longest.get((name, problem))
        measured = f"(渡された値の最長は {length:,} {unit})" if length is not None else ""
        groups.add(WARNING_INVALID, name, problem, problem + measured, n)
    return valid, groups.findings(fields)


def _length(details: Mapping[str, Any]) -> int | None:
    """長さの上限を超えた値の長さ。前後の空白を除くなどの変換をする前の、渡されたままの長さ。"""
    if details["type"] not in _TOO_LONG:
        return None
    value = details["input"]
    if isinstance(value, (str, bytes, list, tuple, set, frozenset, dict)):
        return len(value)
    return None  # 数値を文字列に変換した等。渡された値の長さは数えられない


def _describe_error(details: Mapping[str, Any]) -> str:
    """検証エラー 1 件の説明。渡された値は含めない。"""
    kind: str = details["type"]
    context: dict[str, Any] = details.get("ctx", {})
    of_item = "要素が " if any(isinstance(part, int) for part in details["loc"][1:]) else ""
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
                message = str(error).removeprefix(f"{column.field_name}: ")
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
    from schemaxl.core.solver import solve

    field_names = [column.field_name for column in columns]
    findings: list[ProfileFinding] = []
    while True:
        indexes = list(rows)
        try:
            plan = solve(page, body, list(rows.values()), info=info, measure=measure)
        except LayoutError as error:
            misfits = _misfits(page, body, columns, rows, measure)
            if misfits:
                findings += misfits
                excluded = {n for finding in misfits for n in finding.rows}
                rows = {n: row for n, row in rows.items() if n not in excluded}
                continue
            # 1 行だけを取り出すと収まる。列幅の合計、ヘッダや表の前後のブロックなどが原因。
            message = f"レイアウトが解けない: {error}"
            at: tuple[int, ...] = ()
            if error.row is not None:
                message = message.replace(f"行 {error.row} の", "行の", 1)
                at = (indexes[error.row],)
            return [
                *findings,
                ProfileFinding(message, WARNING_LAYOUT_ERROR, None, at, error.overage_pt),
            ]
        return findings + _summarize(plan, indexes, field_names)


def _summarize(
    plan: PlacementPlan, indexes: list[int], field_names: list[str]
) -> list[ProfileFinding]:
    """plan の警告を、列と種別ごとにまとめる。"""
    first_data_row = plan.header_first_row + 1
    groups = _Groups()
    for warning in plan.warnings:
        if warning.kind == WARNING_NARROW_MARGIN:  # データによらない。`check` が知らせる
            continue
        n = warning.row - first_data_row if warning.row is not None else -1
        if 0 <= n < len(indexes):
            row, message = indexes[n], warning.message
        elif n < 0:
            row, message = None, f"ヘッダまたは表の前のブロックで: {warning.message}"
        else:
            row, message = None, f"合計行または表の後のブロックで: {warning.message}"
        problem = None if row is not None else n < 0
        groups.add(warning.kind, warning.field_name, problem, message, row, warning.overage_pt)
    return groups.findings(field_names)


def _misfits(
    page: Page,
    body: Body,
    columns: list[Column],
    rows: dict[int, Any],
    measure: TextMeasurer,
) -> list[ProfileFinding]:
    """それだけでレイアウトが解けなくなる行。幅で解けない行があれば、高さは調べない。"""
    from schemaxl.core.solver import (
        key_value_labels,
        resolve_column_widths,
        resolve_header_height,
        resolve_page_breaks,
        resolve_row_heights,
        usable_width_pt,
    )

    table = body.table
    labels = key_value_labels(body)
    groups = _Groups()

    def text(column: Column, row: Any) -> str:
        return cell_value(column, row).display

    def widths_of(some: list[Any]) -> dict[int, float]:
        return resolve_column_widths(table, some, page, measure=measure, labels=labels)

    try:
        widths = widths_of(list(rows.values()))
    except LayoutError:
        try:
            widths_of([])
        except LayoutError:  # データが無くても解けない。行のせいではない
            return []
        # overflow の無い Auto 列は、内容の幅だけ広がる。
        growing = [c for c in columns if isinstance(c.width, Auto) and c.overflow is None]
        for n, row in rows.items():
            try:
                widths_of([row])
            except LayoutError as error:
                widest = max(
                    growing, key=lambda c: measure(text(c, row), DEFAULT_FONT_PT), default=None
                )
                groups.add(
                    WARNING_LAYOUT_ERROR,
                    widest.field_name if widest is not None else None,
                    "width",
                    "この行だけで、列幅の合計が用紙の幅を超える",
                    n,
                    error.overage_pt,
                )
        return groups.findings(column.field_name for column in columns)

    header_pt = resolve_header_height(table, widths, measure=measure)
    heights = resolve_row_heights(table, list(rows.values()), widths, measure=measure)
    wrapped = [c for c in columns if isinstance(c.overflow, Wrap)]

    def line_count(column: Column, row: Any) -> int:
        width_pt = usable_width_pt(widths[column.index])
        return len(fit(text(column, row), width_pt, Wrap(), measure=measure).lines)

    for (n, row), height in zip(rows.items(), heights.values()):
        try:
            resolve_page_breaks(table, {0: height}, page, header_height_pt=header_pt)
        except LayoutError as error:
            if error.row is None:  # ヘッダだけで収まらない。行のせいではない
                break
            tallest = max(wrapped, key=lambda c: line_count(c, row), default=None)
            groups.add(
                WARNING_LAYOUT_ERROR,
                tallest.field_name if tallest is not None else None,
                "height",
                "折り返した行の高さが、1 ページか Excel の行の高さの上限(409pt)に収まらない",
                n,
                error.overage_pt,
            )
    return groups.findings(column.field_name for column in columns)
