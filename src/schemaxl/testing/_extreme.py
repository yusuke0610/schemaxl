"""行モデルの宣言から、境界の値だけを集めた行を作る。

`schemaxl check` が作るのは「最も幅の広い値」だけ。ここでは空文字・区切りの無い長い語など、手で書くと
漏れやすい値を集める。`check` の実装は使わない。同じ実装で作ると、`check` の見落としを見つけられないため。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from itertools import cycle, islice
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import AliasChoices, BaseModel, TypeAdapter, ValidationError

from schemaxl.core.model import columns_of

# max_length の無い文字列に使う長さ。
_DEFAULT_LENGTH = 40

_NUMBERS = (0, 1, -1, 999, -1234567, 123456789012)
_DECIMALS = ("0.1", "-0.05", "1234567.891", "99999999999.99")
_MOMENTS = ("1900-03-01T00:00:00", "2026-12-28T23:59:59", "9999-12-31T00:00:00")


def _texts(length: int) -> list[str]:
    """`length` 文字以内の文字列。"""
    texts = [
        "あ" * length,  # 全角だけ
        "W" * length,  # 半角だけ。区切りが無いので語の途中で折れる
        "i" * length,
        "😀" * length,
        "あ " * length,  # 1 文字ごとの空白
        "漢字かな交じり文 " * length,
        "word " * length,
        "WWWWWWWWWW " * length,
        "あ" * (length - 1) + " ",  # 末尾の空白
        " " * length,
        "あ\n" * length,  # 改行だらけ
        "\n" * length,
        "あ",
        "",
    ]
    return list(dict.fromkeys(text[:length] for text in texts))


def _constraint(metadata: tuple[Any, ...], name: str) -> Any:
    """`Field` の制約 `name` の有効な値。重複していれば、Pydantic と同じく最後のものを使う。"""
    bounds = [
        bound
        for item in metadata
        for part in (item, *getattr(item, "metadata", ()))
        if (bound := getattr(part, name, None)) is not None
    ]
    return bounds[-1] if bounds else None


def _numbers(metadata: tuple[Any, ...]) -> list[Any]:
    """数値の境界。範囲や桁数の宣言があれば、その端の値も含める(範囲の外は後で除く)。"""
    numbers: list[Any] = []
    for name in ("ge", "gt", "le", "lt"):
        bound = _constraint(metadata, name)
        if bound is not None and math.isfinite(bound):
            numbers += [bound, bound - 1, bound + 1]
    step = _constraint(metadata, "multiple_of")
    if step is not None:
        numbers += [step, -step, step * 1000]
    digits = _constraint(metadata, "max_digits")
    if digits is not None:
        largest = Decimal((0, (9,) * digits, -(_constraint(metadata, "decimal_places") or 0)))
        numbers += [largest, -largest]
    return numbers


def _has_newline(value: Any) -> bool:
    if isinstance(value, list):
        return any(map(_has_newline, value))
    return isinstance(value, str) and "\n" in value


def _values(annotation: Any, metadata: tuple[Any, ...]) -> list[Any]:
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is Annotated:
        return _values(args[0], (*args[1:], *metadata))
    if origin in (Union, UnionType):
        return [value for arg in args for value in _values(arg, metadata)]
    if origin is Literal:
        return list(args)
    if origin is list:
        limit = _constraint(metadata, "max_length")
        items = _values(args[0], ())
        # 改行を除いて使うときも長いリストが残るよう、改行を含まないリストを別に作る。
        flat = [item for item in items if not _has_newline(item)]
        longest = [flat] if len(flat) == len(items) else [flat, items]
        if limit is not None:
            longest = [list(islice(cycle(of_items), limit)) for of_items in longest]
        return [[], items[:1], *longest]
    if annotation is type(None):
        return [None]
    if not isinstance(annotation, type):
        raise TypeError(f"極端な値を作れない型: {annotation!r}")
    if issubclass(annotation, Enum):
        return list(annotation)
    if annotation is bool:
        return [True, False]
    if annotation is str:
        return _texts(_constraint(metadata, "max_length") or _DEFAULT_LENGTH)
    if annotation is int:
        return [*_NUMBERS, *(int(n) for n in _numbers(metadata) if n == int(n))]
    if annotation is float:
        return [*map(float, _NUMBERS), *map(float, _DECIMALS), *map(float, _numbers(metadata))]
    if annotation is Decimal:
        bounds = [Decimal(str(number)) for number in _numbers(metadata)]
        return [*map(Decimal, _NUMBERS), *map(Decimal, _DECIMALS), *bounds]
    if annotation in (date, datetime):
        moments = [datetime.fromisoformat(text) for text in _MOMENTS]
        return moments if annotation is datetime else [moment.date() for moment in moments]
    raise TypeError(f"極端な値を作れない型: {annotation!r}")


def extreme_values(model: type[BaseModel], field: str) -> list[Any]:
    """`field` が受け付ける極端な値。型注釈に書かれた制約を満たさない値は除く。"""
    info = model.model_fields[field]
    # Annotated には注釈が 1 つ以上要るので、意味の無いものを 1 つ足す。
    parts = (info.annotation, object(), *info.metadata)
    annotated: Any = Annotated[parts]
    adapter: TypeAdapter[Any] = TypeAdapter(annotated, config=model.model_config)
    accepted: list[Any] = []
    for value in _values(info.annotation, tuple(info.metadata)):
        try:
            adapter.validate_python(value)
        except ValidationError:
            continue
        if not any(value == known and type(value) is type(known) for known in accepted):
            accepted.append(value)
    return accepted


def _key(model: type[BaseModel], field: str) -> str:
    """`render` に渡す dict のキー。別名(alias)のあるフィールドは、別名で渡さないと受け付けない。"""
    alias = model.model_fields[field].validation_alias
    config: Mapping[str, Any] = model.model_config
    by_name = config.get("populate_by_name") or config.get("validate_by_name")
    if alias is None or by_name or config.get("validate_by_alias") is False:
        return field
    for choice in alias.choices if isinstance(alias, AliasChoices) else [alias]:
        if isinstance(choice, str):
            return choice
    raise TypeError(f"{field}: 別名が AliasPath だけのフィールドには対応していない")


def extreme_rows(
    model: type[BaseModel],
    *,
    values: Mapping[str, Iterable[Any]] | None = None,
    newlines: bool = False,
) -> list[Any]:
    """`model` の各列の極端な値を並べた行(`render` / `plan` / `profile` にそのまま渡せる)。

    値の少ない列は繰り返すので、行数は値のいちばん多い列で決まる。同じ宣言からは同じ行を作る。

    - `values`: フィールド名 → 使う値。宣言から作れない列(対応していない型、`pattern`、
      `@field_validator` など)や、上限を宣言していない列の現実的な値を指定する。
    - `newlines`: 改行だらけの文字列も含めるか。既定では含めない。`Wrap` の列では行が高くなりすぎて、
      レイアウトが解けないことが多い(`schemaxl check` も改行を想定しない)。

    `max_length` の無い `str` は 40 文字まで、要素数の上限の無い `list` は 10 要素強とみなす。
    """
    given = {field: list(of_field) for field, of_field in (values or {}).items()}
    unknown = given.keys() - model.model_fields.keys()
    if unknown:
        raise ValueError(f"values に、行モデルに無いフィールドがある: {sorted(unknown)}")
    laid_out = {column.field_name for column in columns_of(model)}

    columns: dict[str, Sequence[Any]] = {}
    for field, info in model.model_fields.items():
        if field in given:
            columns[field] = given[field]
        else:
            try:
                made = extreme_values(model, field)
            except TypeError as error:
                if field not in laid_out and not info.is_required():
                    continue  # 帳票に出ない列は、既定値に任せる
                raise TypeError(f"{field}: {error}(values= で値を渡す)") from error
            columns[field] = [value for value in made if newlines or not _has_newline(value)]
        if not columns[field]:
            raise ValueError(f"{field}: 制約を満たす極端な値を作れない(values= で値を渡す)")
    count = max(map(len, columns.values()), default=0)
    return [
        {_key(model, field): of_field[n % len(of_field)] for field, of_field in columns.items()}
        for n in range(count)
    ]
