"""レンダリング前の静的検証(`schemaxl check` の本体)。

データを一切見ずに、行モデルの宣言(`Field` のデータ制約 + `Layout` のレイアウト制約)
だけから「紙に収まらない」ことが確定する構成を見つける。

検証ルールを solver とは別に書くことはしない。`max_length` いっぱいまで最も幅の広い
文字で埋めた行など、**最悪ケースになりうる行** を合成し、実物の `solve` に通す。どの候補が
最悪かをここで判断せず、すべて solver に判定させるので、検証と実際のレンダリングの判定が
食い違わない(solver が単一の真実)。

結果は実行時と同じ `LayoutWarning` で返す。`is_error` が真のもの(レイアウトが解けない、
意図せず見切れる)は CI を落とすべき問題で、それ以外は確認を促す警告。この線引きは
`render(strict=True)` が止めるもの・止めないものと同じにしてある。

I/O を持たない純粋関数。CLI(`schemaxl.cli`)はこれを呼んで表示するだけ。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Literal, NamedTuple, get_args, get_origin

from pydantic import TypeAdapter

from schemaxl.core.errors import (
    WARNING_LAYOUT_ERROR,
    WARNING_NARROW_MARGIN,
    WARNING_NO_LAYOUT,
    WARNING_OVERFLOW,
    WARNING_UNBOUNDED,
    LayoutError,
    LayoutWarning,
)
from schemaxl.core.fields import field_annotation, field_info
from schemaxl.core.model import (
    Column,
    Report,
    cell_value,
    columns_of,
    key_value_columns,
    total_value,
)
from schemaxl.core.overflow import DEFAULT_FONT_PT, TextMeasurer, Wrap, default_measure, fit

# 静的検証が CI を落とすべき問題とみなす種別。
ERROR_KINDS = frozenset({WARNING_LAYOUT_ERROR, WARNING_OVERFLOW})

# 最悪ケースの文字の候補。フィールドが受け付けるもののうち、計測器で最も幅の広いものを使う
# (既定の計測器では全角)。後半は pattern で文字種を絞ったフィールドのための狭い文字と、
# 大文字化で 3 文字に増える合字。
_CHAR_CANDIDATES = (
    *("あ", "漢", "ア", "Ｗ", "W", "M", "@", "%", "—", "😀"),
    *("w", "m", "8", "0", "ﬃ"),
)


def is_error(finding: LayoutWarning) -> bool:
    """CI を落とすべき問題か(レイアウトが解けない・意図せず見切れる)。"""
    return finding.kind in ERROR_KINDS


def _max_length(metadata: Iterable[Any]) -> int | None:
    """メタデータ中の有効な `max_length`。無ければ None。

    重複して宣言された場合、Pydantic は最も厳しいものではなく **最後のもの** を使う
    (`Field(max_length=5), Field(max_length=30)` は 30 文字まで受け付ける)。
    """
    effective: int | None = None
    for constraint in metadata:
        # Annotated の内側では FieldInfo のまま残り、制約はその metadata に入っている。
        nested = _max_length(getattr(constraint, "metadata", ()))
        bound = getattr(constraint, "max_length", None)
        if nested is not None:
            effective = nested
        elif isinstance(bound, int):
            effective = bound
    return effective


@dataclass(frozen=True)
class _FreeText:
    """`max_length` のある str 列の最悪ケース: `char` を `bound` 文字並べた文字列。

    `accept` は、行モデルと同じ検証・変換(pattern、大文字化など)を通した後の値を返す。
    受け付けない値なら None。`longest` は `char * bound` を通した後の値。
    """

    char: str
    bound: int
    longest: Any
    accept: Callable[[str], Any]


def _acceptor(model: type[Any], name: str) -> Callable[[str], Any]:
    """フィールドの型注釈に書かれた検証・変換を、値 1 つに適用する関数を返す。"""
    info = field_info(model, name)
    parts = (info.annotation, *info.metadata)
    # Annotated[(a, *b)] と直接書くと、mypy 2.5 が Python 3.10 で使えない構文と誤検知する。
    annotation: Any = Annotated[parts]
    adapter: TypeAdapter[Any] = TypeAdapter(annotation, config=model.model_config)

    def accept(text: str) -> Any:
        try:
            return adapter.validate_python(text)
        except Exception:  # noqa: BLE001
            # 利用者の検証関数は何を送出するか分からない。どの例外でも「使えない値」とみなす。
            return None

    return accept


def _free_text(model: type[Any], column: Column, measure: TextMeasurer) -> _FreeText | None:
    """str 列の最悪ケース。上限が無い、または制約を満たす文字列を作れなければ None。"""
    annotation, metadata = field_annotation(model, column)
    bound = _max_length(metadata) if annotation is str else None
    if bound is None:
        return None
    accept = _acceptor(model, column.field_name)
    accepted = [
        _FreeText(char, bound, longest, accept)
        for char in _CHAR_CANDIDATES
        if (longest := accept(char * bound)) is not None
    ]
    return max(
        accepted,
        key=lambda free: measure(_display(column, free.longest), DEFAULT_FONT_PT),
        default=None,
    )


def _widest_datetime(display: Callable[[datetime], str], measure: TextMeasurer) -> datetime:
    """表示が最も広くなる日時。数字ごとに幅が違う計測器でも、最も広い数字を選ぶ。"""

    def width(value: datetime) -> float:
        return measure(display(value), DEFAULT_FONT_PT)

    # 1900 年より前は文字列として書かれ、折り返せてしまうので候補にしない。
    years = [1911, *(1111 * n for n in range(2, 10)), *(1000 * n for n in range(2, 10))]
    first = datetime.fromisoformat("2001-01-01T00:00:00")
    day = max((first + timedelta(days=n) for n in range(365)), key=width)
    widest = max((day.replace(year=year) for year in years), key=width)
    widest = max((widest.replace(hour=n) for n in range(24)), key=width)
    widest = max((widest.replace(minute=n) for n in range(60)), key=width)
    return max((widest.replace(second=n) for n in range(60)), key=width)


def _worst_case_candidates(
    column: Column, model: type[Any], annotation: Any, measure: TextMeasurer
) -> list[Any]:
    """最悪ケースになりうる値の候補。上限が分からない型は空。"""
    if annotation is str:
        free = _free_text(model, column, measure)
        return [] if free is None else [free.longest]
    if get_origin(annotation) is Literal:
        return list(get_args(annotation))
    if isinstance(annotation, type):
        if issubclass(annotation, Enum):
            return list(annotation)
        if issubclass(annotation, bool):
            return [True, False]
        if annotation in (date, datetime):

            def as_value(moment: datetime) -> date:
                return moment if annotation is datetime else moment.date()

            return [as_value(_widest_datetime(lambda m: _display(column, as_value(m)), measure))]
    return []


def _display(column: Column, value: Any) -> str:
    return cell_value(column, {column.field_name: value}).display


def _most_lines(
    column: Column, free: _FreeText, width_pt: float, measure: TextMeasurer
) -> list[str]:
    """`max_length` いっぱいの文字数で、折り返しの行数が最大になる文字列の候補。

    同じ文字を隙間なく並べても行数は最大にならない。1 行に k 文字入る幅では、k + 1 文字の
    単語は「k 文字の行」と「1 文字の行」に割れ、次の単語は後者の行に入れない。空白を含めて
    k + 2 文字で 2 行を使うので、k >= 3 なら隙間なく並べるより行数が増える。
    先頭に 1 文字の単語か空白を置くと、端数でさらに 1 行増えることがあるので、すべて候補にする。
    """
    if not isinstance(column.overflow, Wrap) or not free.longest:
        return []
    shown = _display(column, free.longest)
    # 大文字化などで文字数が増える場合は、変換前の文字数に直して数える。
    growth = max(1, len(shown) // free.bound)
    per_line = len(fit(shown, width_pt, column.overflow, measure=measure).lines[0]) // growth
    word = free.char * (per_line + 1) + " "
    repeated = word * (free.bound // len(word) + 1)
    solid = free.char * free.bound
    texts = (repeated, f"{free.char} {repeated}", f" {repeated}", f" {solid}")
    return [text[: free.bound] for text in texts]


def _unbounded_reason(annotation: Any, metadata: list[Any]) -> str | None:
    """最悪ケースを作れない理由。数値は対象外と明記しているので警告しない(None)。"""
    if annotation is None:
        return "Pydantic のモデルではない行モデルの列は、収まるかを静的に検証できない"
    if annotation is str and _max_length(metadata) is not None:
        return "pattern 等の制約を満たす最長の文字列を作れず、収まるかを静的に検証できない"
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


def _worst_case_values(
    column: Column, model: type[Any], measure: TextMeasurer
) -> tuple[list[Any], LayoutWarning | None]:
    """列の最悪ケースになりうる値の候補と、検証できない場合の警告を返す。

    - `str` で `max_length` あり → フィールドが受け付ける最も幅の広い文字 × max_length
    - `date` / `datetime` → 表示が最も広くなる日時
    - `bool` / `Literal` / `Enum` → 取りうる値すべて。表示が狭い値のほうが問題になることも
      ある(`Truncate` 列の数値は切り詰められない)ので、ここでは絞り込まない
    - 数値 → 対象外(値なしで solver に通す)
    - それ以外(`max_length` の無い `str`、`list` 等)→ 検証できない(unbounded 警告)

    いずれも Optional を含む。
    """
    annotation, metadata = field_annotation(model, column)
    try:
        candidates = _worst_case_candidates(column, model, annotation, measure)
        if getattr(model, "model_config", {}).get("use_enum_values"):
            candidates = [c.value if isinstance(c, Enum) else c for c in candidates]
        for candidate in candidates:
            _display(column, candidate)
        if column.total is not None:  # 数値でない列の合計は求められない
            total_value(column, [{column.field_name: candidate} for candidate in candidates])
    except ValueError as error:
        # 日付列に数値書式を付けた等。その値が来れば必ず render が失敗する宣言。
        return [], _column_finding(column, WARNING_LAYOUT_ERROR, str(error))
    if candidates:
        return candidates, None

    reason = _unbounded_reason(annotation, metadata)
    if reason is None:
        return [], None
    return [], _column_finding(column, WARNING_UNBOUNDED, f"{column.field_name}: {reason}")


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
    最悪ケースは「max_length いっぱいまで、その計測器で最も幅の広い文字で埋めた行」など
    (日付や Literal は取りうる値から選ぶ)。検出結果は行モデルの宣言順
    (ページの余白 → Layout なし → 列ごとの上限なし → solver の判定)に並ぶ。

    独自の `measure` を渡す場合、「最も幅の広い文字」は代表的な全角・半角・絵文字の中から
    選ぶ。それらより広く測る文字があると、その文字だけで埋めた値までは保証しない。
    型注釈の制約(`pattern` 等)や変換は考慮するが、`@field_validator` は考慮しない。
    """
    return worst_case(report, measure=measure).findings


class WorstCase(NamedTuple):
    """`check` の結果と、その元になった最悪ケース。"""

    findings: list[LayoutWarning]
    # 最悪ケースでのヘッダの高さと、いちばん高いデータ行の高さ(pt)。解けなければ None。
    heights: tuple[float, float] | None
    # すべての列の最悪ケースを作れたか。警告を出さない数値の列も、作れない列に数える。
    complete: bool


def worst_case(report: type[Report[Any]], *, measure: TextMeasurer | None = None) -> WorstCase:
    """最悪ケースの行を作り、solver に通す。"""
    # solver は model に依存するので、循環 import 回避で遅延 import する。
    from schemaxl.core.solver import (
        BlockWidths,
        key_value_labels,
        narrow_margin_warnings,
        resolve_column_widths,
        resolve_key_value_heights,
        resolve_row_heights,
        solve,
        usable_width_pt,
    )

    measure = measure if measure is not None else default_measure
    body = report._bound_body()
    model = report._row_model()
    columns = columns_of(model)
    candidates, column_findings = _candidates(model, columns, measure)
    # レイアウトが解けない場合も知らせるため、solve の結果からではなく先に調べる。
    findings = narrow_margin_warnings(report.page) + column_findings
    block = body.key_value
    items = key_value_columns(block) if block is not None else []
    item_candidates: dict[str, list[Any]] = {}
    if block is not None:
        item_candidates, item_findings = _candidates(block.bind, items, measure)
        findings += item_findings
    # 合計はデータの件数しだいで桁が増えるので、合計のある列も最悪ケースが分からない。
    complete = all([*candidates.values(), *item_candidates.values()]) and not any(
        column.total for column in columns
    )

    try:
        # 折り返しの行数が最大になる文字列は列幅しだいなので、先に列幅を決めてから作る。
        widths = resolve_column_widths(
            body.table,
            _rows(candidates),
            report.page,
            measure=measure,
            labels=key_value_labels(body),
        )
        for column in columns:
            if column.total is not None:  # 数値の列。数値でなければ、検出済み
                continue
            width_pt = usable_width_pt(widths[column.index])
            candidates[column.field_name] += _wrapped_texts(model, column, width_pt, measure)
        rows = _rows(candidates)
        row_heights = resolve_row_heights(body.table, rows, widths, measure=measure)
        if body.before:
            # 表の前のブロックと同じページに入るかは、最初のデータ行の高さで決まる。
            rows.insert(0, rows.pop(max(row_heights, key=row_heights.__getitem__)))

        records = _rows(item_candidates)
        plans = [solve(report.page, body, rows, info=records[0], measure=measure)]
        if block is not None and items:
            block_widths = BlockWidths.of(widths, report.page)
            # 折り返すほど長い値は、使える幅をすべて使う。
            value_width_pt = usable_width_pt(*block_widths.span(1, math.inf))
            for item in items:
                texts = _wrapped_texts(block.bind, item, value_width_pt, measure)
                item_candidates[item.field_name] += texts
            # `KeyValue` に書けるのは 1 件だけなので、候補を 1 件ずつ解いて警告を集め、
            # 最後に、最も高くなる値を項目ごとに選んだ 1 件を解く。
            records = _rows(item_candidates)
            heights = [
                resolve_key_value_heights(block, record, block_widths, body.table, measure=measure)
                for record in records
            ]
            tallest = {}
            for n, item in enumerate(items):
                of_item = [record[n] for record in heights]
                highest = of_item.index(max(of_item))
                tallest[item.field_name] = records[highest][item.field_name]
            plans += [
                solve(report.page, body, rows, info=record, measure=measure)
                for record in (*records[1:], tallest)
            ]
    except LayoutError as error:
        # 合成した行の番号はデータの行番号と紛らわしいので、文面に出さない。
        reason = str(error).replace(f"行 {error.row} の", "折り返した行の", 1)
        findings.append(
            LayoutWarning(
                message=f"最悪ケースでレイアウトが解けない: {reason}",
                kind=WARNING_LAYOUT_ERROR,
                overage_pt=error.overage_pt,
            )
        )
        return WorstCase(findings, None, complete)

    header_row = plans[0].header_first_row
    warnings = [
        warning
        for plan in plans
        for warning in plan.warnings
        if warning.kind != WARNING_NARROW_MARGIN
    ]
    return WorstCase(
        findings + _summarize(warnings, header_row),
        (plans[0].row_heights[header_row], max(row_heights.values())),
        complete,
    )


def _candidates(
    model: type[Any], columns: list[Column], measure: TextMeasurer
) -> tuple[dict[str, list[Any]], list[LayoutWarning]]:
    """列ごとの最悪ケースの候補と、検証できない列などの検出結果を返す。"""
    findings = _missing_layouts(model, columns)
    candidates: dict[str, list[Any]] = {}
    for column in columns:
        candidates[column.field_name], finding = _worst_case_values(column, model, measure)
        if finding is not None:
            findings.append(finding)
    return candidates, findings


def _wrapped_texts(
    model: type[Any], column: Column, width_pt: float, measure: TextMeasurer
) -> list[Any]:
    """折り返しの行数が最大になる文字列の候補(行モデルの検証・変換を通した後の値)。"""
    # 自由に文字を選べる str 列だけ。Literal / Enum は取りうる値が決まっている。
    free = _free_text(model, column, measure)
    if free is None:
        return []
    accepted = map(free.accept, _most_lines(column, free, width_pt, measure))
    return [value for value in accepted if value is not None]


def _rows(candidates: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """列ごとの候補を行に並べる。列幅も行高も最大値で決まるので、組み合わせは問わない。"""
    count = max((len(values) for values in candidates.values()), default=0)
    return [
        {name: values[n] if n < len(values) else None for name, values in candidates.items()}
        for n in range(max(count, 1))
    ]


def _summarize(warnings: list[LayoutWarning], header_row: int) -> list[LayoutWarning]:
    """候補ごとの警告を、列と種別ごとに超過量が最大の 1 件へまとめる。

    合成した行はデータではないので行番号は落とす(ヘッダ行までの行番号は変わらないので残す)。
    """
    worst: dict[tuple[str, str | None, int | None, int | None], LayoutWarning] = {}
    for warning in warnings:
        row = warning.row if warning.row is not None and warning.row <= header_row else None
        key = (warning.kind, warning.field_name, warning.col, row)
        known = worst.get(key)
        if known is None or (warning.overage_pt or 0.0) > (known.overage_pt or 0.0):
            worst[key] = replace(warning, message=f"最悪ケースで: {warning.message}", row=row)
    return list(worst.values())
