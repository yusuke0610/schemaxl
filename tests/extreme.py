"""行モデルの宣言から、境界の値だけを集めた行を作る(テスト用)。

`schemaxl check` が作るのは「最も幅の広い値」だけ。ここでは空文字・改行だらけ・区切りの
無い長い語など、手で書くと漏れやすい値を集める。`check` の実装は使わない。同じ実装で作ると、
`check` の見落としを見つけられないため。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, TypeAdapter, ValidationError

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


def _max_length(metadata: tuple[Any, ...]) -> int | None:
    """有効な `max_length`。重複していれば、Pydantic と同じく最後のものを使う。"""
    bounds = [
        bound
        for item in metadata
        for part in (item, *getattr(item, "metadata", ()))
        if (bound := getattr(part, "max_length", None)) is not None
    ]
    return bounds[-1] if bounds else None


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
        items = _values(args[0], ())
        flat = [item for item in items if not _has_newline(item)]
        # 改行を除いて使うときも、長いリストが残るようにする。
        return [[], items[:1], flat, *([items] if len(items) > len(flat) else [])]
    if annotation is type(None):
        return [None]
    if not isinstance(annotation, type):
        raise TypeError(f"極端な値を作れない型: {annotation!r}")
    if issubclass(annotation, Enum):
        return list(annotation)
    if annotation is bool:
        return [True, False]
    if annotation is str:
        return _texts(_max_length(metadata) or _DEFAULT_LENGTH)
    if annotation is int:
        return list(_NUMBERS)
    if annotation is float:
        return [*map(float, _NUMBERS), *map(float, _DECIMALS)]
    if annotation is Decimal:
        return [*map(Decimal, _NUMBERS), *map(Decimal, _DECIMALS)]
    if annotation in (date, datetime):
        moments = [datetime.fromisoformat(text) for text in _MOMENTS]
        return moments if annotation is datetime else [moment.date() for moment in moments]
    raise TypeError(f"極端な値を作れない型: {annotation!r}")


def extreme_values(model: type[BaseModel], field: str) -> list[Any]:
    """`field` が受け付ける極端な値。行モデルの検証を通らない値は除く。"""
    info = model.model_fields[field]
    parts = (info.annotation, "Annotated には注釈が 1 つ以上要る", *info.metadata)
    adapter: TypeAdapter[Any] = TypeAdapter(Annotated[parts], config=model.model_config)
    accepted = []
    for value in _values(info.annotation, tuple(info.metadata)):
        try:
            adapter.validate_python(value)
        except ValidationError:
            continue
        accepted.append(value)
    return accepted


def extreme_rows(model: type[BaseModel], *, newlines: bool = True) -> list[dict[str, Any]]:
    """各列の極端な値を並べた行。値の少ない列は繰り返す。

    `newlines=False` なら改行を含む値を除く(`schemaxl check` は改行を想定しないため)。
    """
    values = {
        field: [
            value for value in extreme_values(model, field) if newlines or not _has_newline(value)
        ]
        for field in model.model_fields
    }
    for field, of_field in values.items():
        if not of_field:
            raise ValueError(f"{field}: 制約を満たす極端な値を作れない")
    count = max(map(len, values.values()))
    return [
        {field: of_field[n % len(of_field)] for field, of_field in values.items()}
        for n in range(count)
    ]
