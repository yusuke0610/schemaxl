"""レンダリング前の静的検証(`schemaxl check` の本体)。

データを一切見ずに、行モデルの宣言(`Field` のデータ制約 + `Layout` のレイアウト制約)
だけから「紙に収まらない」ことが確定する構成を見つける。

検証ルールを solver とは別に書くことはしない。`max_length` いっぱいまで最も幅の広い
文字で埋めた **最悪ケースの 1 行** を合成し、実物の `solve` に通す。こうすると検証と
実際のレンダリングの判定が構造的に食い違わない(solver が単一の真実)。

結果は実行時と同じ `LayoutWarning` で返す。`is_error` が真のもの(レイアウトが解けない、
意図せず見切れる)は CI を落とすべき問題で、それ以外は確認を促す警告。この線引きは
`render(strict=True)` が止めるもの・止めないものと同じにしてある。

I/O を持たない純粋関数。CLI(`schemaxl.cli`)はこれを呼んで表示するだけ。
"""

from __future__ import annotations

import types
import typing
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal, get_args, get_origin

from schemaxl.core.errors import (
    WARNING_LAYOUT_ERROR,
    WARNING_NO_LAYOUT,
    WARNING_OVERFLOW,
    WARNING_UNBOUNDED,
    LayoutError,
    LayoutWarning,
)
from schemaxl.core.model import Column, Report, cell_value, columns_of
from schemaxl.core.overflow import DEFAULT_FONT_PT, TextMeasurer, default_measure

# 静的検証が CI を落とすべき問題とみなす種別。
ERROR_KINDS = frozenset({WARNING_LAYOUT_ERROR, WARNING_OVERFLOW})

# 最悪ケースの文字の候補。計測器ごとに最も幅の広いものを使う(既定の計測器では全角)。
_WIDE_CHAR_CANDIDATES = ("あ", "漢", "Ｗ", "W", "M", "@", "%")


def is_error(finding: LayoutWarning) -> bool:
    """CI を落とすべき問題か(レイアウトが解けない・意図せず見切れる)。"""
    return finding.kind in ERROR_KINDS


def _widest_char(measure: TextMeasurer) -> str:
    return max(_WIDE_CHAR_CANDIDATES, key=lambda ch: measure(ch, DEFAULT_FONT_PT))


def _unwrap(annotation: Any) -> tuple[Any, list[Any]]:
    """`Optional` と `Annotated` を外し、(中身の型, 途中の Annotated のメタデータ)を返す。

    `Optional[Annotated[str, Field(max_length=5)]]` のように、制約が Optional の内側に
    書かれていても見落とさない。
    """
    metadata: list[Any] = []
    while True:
        origin = get_origin(annotation)
        if origin is typing.Annotated:
            annotation, *extra = get_args(annotation)
            metadata.extend(extra)
            continue
        if origin in (typing.Union, types.UnionType):
            args = [arg for arg in get_args(annotation) if arg is not type(None)]
            if len(args) == 1:
                annotation = args[0]
                continue
        return annotation, metadata


def _field_info(model: type[Any], name: str) -> Any:
    fields: dict[str, Any] = getattr(model, "model_fields", {})
    return fields.get(name)


def _max_length(metadata: Iterable[Any]) -> int | None:
    """メタデータ中の `max_length` のうち最も厳しいもの。無ければ None。"""
    bounds: list[int] = []
    for constraint in metadata:
        bound = getattr(constraint, "max_length", None)
        if isinstance(bound, int):
            bounds.append(bound)
        # Annotated の内側では FieldInfo のまま残り、制約はその metadata に入っている。
        nested = _max_length(getattr(constraint, "metadata", ()))
        if nested is not None:
            bounds.append(nested)
    return min(bounds, default=None)


# 書式ごとに桁数が最大になる日時("yyyy/m/d" は月・日が 2 桁のとき最も長い)。
_WIDEST_DATETIME = datetime(2000, 12, 31, 23, 59, 59)  # noqa: DTZ001


def _worst_case_candidates(annotation: Any, metadata: list[Any], wide_char: str) -> list[Any]:
    """最悪ケースになりうる値の候補。上限が分からない型は空。"""
    if annotation is str:
        bound = _max_length(metadata)
        return [] if bound is None else [wide_char * bound]
    if get_origin(annotation) is Literal:
        return list(get_args(annotation))
    if isinstance(annotation, type):
        if issubclass(annotation, Enum):
            return list(annotation)
        if issubclass(annotation, bool):
            return [True, False]
        if annotation is datetime:
            return [_WIDEST_DATETIME]
        if annotation is date:
            return [_WIDEST_DATETIME.date()]
    return []


def _unbounded_reason(annotation: Any) -> str | None:
    """最悪ケースを作れない理由。数値は対象外と明記しているので警告しない(None)。"""
    if annotation is str:
        return (
            "max_length が無い str 列は上限が無く、収まるかを静的に検証できない"
            "(Field(max_length=...) を付けると検証できる)"
        )
    if annotation in (list, tuple) or get_origin(annotation) in (list, tuple):
        return "list 列は結合後の長さに上限が無く、収まるかを静的に検証できない"
    if isinstance(annotation, type) and issubclass(annotation, (int, float, Decimal)):
        return None
    name = getattr(annotation, "__name__", None) or repr(annotation)
    return f"{name} 型の列は表示の長さの上限が分からず、収まるかを静的に検証できない"


def _worst_case_value(
    column: Column, model: type[Any], wide_char: str, measure: TextMeasurer
) -> tuple[Any, LayoutWarning | None]:
    """列の最悪ケースの値と、検証できない場合の警告を返す。

    - `str` で `max_length` あり → 最も幅の広い文字 × max_length
    - `date` / `datetime` / `bool` / `Literal` / `Enum` → 取りうる値のうち表示が最も広いもの
    - 数値 → 対象外(値なしで solver に通す)
    - それ以外(`max_length` の無い `str`、`list` 等)→ 検証できない(unbounded 警告)

    いずれも Optional を含む。
    """
    field_info = _field_info(model, column.field_name)
    annotation, metadata = _unwrap(getattr(field_info, "annotation", None))
    metadata.extend(getattr(field_info, "metadata", ()))

    candidates = _worst_case_candidates(annotation, metadata, wide_char)
    if candidates:
        try:
            return max(
                candidates,
                key=lambda value: measure(
                    cell_value(column, {column.field_name: value}).display, DEFAULT_FONT_PT
                ),
            ), None
        except ValueError as error:
            # 日付列に数値書式を付けた等。どんなデータでも render が失敗する宣言。
            return None, _column_finding(column, WARNING_LAYOUT_ERROR, str(error))

    reason = _unbounded_reason(annotation)
    if reason is None:
        return None, None
    return None, _column_finding(column, WARNING_UNBOUNDED, f"{column.field_name}: {reason}")


def _column_finding(column: Column, kind: str, message: str) -> LayoutWarning:
    return LayoutWarning(
        message=message, kind=kind, field_name=column.field_name, col=column.index + 1
    )


def _missing_layouts(model: type[Any], columns: list[Column]) -> list[LayoutWarning]:
    fields: dict[str, Any] = getattr(model, "model_fields", {})
    laid_out = {column.field_name for column in columns}
    return [
        LayoutWarning(
            message=f"{name}: Layout が付いていないため列にならない(意図的か確認)",
            kind=WARNING_NO_LAYOUT,
            field_name=name,
        )
        for name in fields
        if name not in laid_out
    ]


def check(report: type[Report[Any]], *, measure: TextMeasurer | None = None) -> list[LayoutWarning]:
    """`report` の宣言だけから、紙に収まらない構成を検出する。

    `measure` は `render` と同じ文字幅計測器(未指定なら `default_measure`)。
    最悪ケースは「max_length いっぱいまで、その計測器で最も幅の広い文字で埋めた行」
    (日付や Literal は取りうる値のうち表示が最も広いもの)。
    検出結果は行モデルの宣言順(Layout なし → 列ごとの上限なし → solver の判定)に並ぶ。
    """
    # solver は model に依存するので、循環 import 回避で遅延 import する。
    from schemaxl.core.solver import solve

    measure = measure if measure is not None else default_measure
    model = report._row_model()
    table = report.body if report.body.bind is not None else replace(report.body, bind=model)
    columns = columns_of(model)

    findings = _missing_layouts(model, columns)
    wide_char = _widest_char(measure)
    worst_row: dict[str, Any] = {}
    for column in columns:
        value, finding = _worst_case_value(column, model, wide_char, measure)
        if finding is not None:
            findings.append(finding)
        worst_row[column.field_name] = value

    try:
        plan = solve(report.page, table, [worst_row], measure=measure)
    except LayoutError as error:
        findings.append(
            LayoutWarning(
                message=f"最悪ケースでレイアウトが解けない: {error}",
                kind=WARNING_LAYOUT_ERROR,
                overage_pt=error.overage_pt,
            )
        )
        return findings

    # 最悪ケースの行はデータではないので、行番号は意味を持たない(ヘッダ行は残す)。
    for warning in plan.warnings:
        findings.append(
            replace(
                warning,
                message=f"最悪ケースで: {warning.message}",
                row=warning.row if warning.row == 1 else None,
            )
        )
    return findings
