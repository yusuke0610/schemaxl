"""行モデルのフィールドの型注釈を読む。`check` / `check_db` と仕様書(`docs`)が共有する。"""

from __future__ import annotations

import types
import typing
from collections.abc import Iterable
from typing import Any, get_args, get_origin

from schemaxl.core.model import Column


def unwrap(annotation: Any) -> tuple[Any, list[Any]]:
    """`Optional` と `Annotated` を外し、(中身の型, 途中の Annotated のメタデータ)を返す。

    `Optional[Annotated[str, Field(max_length=5)]]` のように、制約が Optional の内側に
    書かれていても見落とさない。
    """
    metadata: list[Any] = []
    while True:
        origin = get_origin(annotation)
        if origin is typing.Annotated:
            annotation, *extra = get_args(annotation)
            metadata[:0] = extra  # 内側ほど先に置く(後ろにあるものが優先される)
            continue
        if origin in (typing.Union, types.UnionType):
            args = [arg for arg in get_args(annotation) if arg is not type(None)]
            if len(args) == 1:
                annotation = args[0]
                continue
        return annotation, metadata


def field_info(model: type[Any], name: str) -> Any:
    fields: dict[str, Any] = getattr(model, "model_fields", {})
    return fields.get(name)


def field_annotation(model: type[Any], column: Column) -> tuple[Any, list[Any]]:
    """列の(Optional / Annotated を外した型, 内側から外側の順のメタデータ)。"""
    return annotation_of(model, column.field_name)


def annotation_of(model: type[Any], name: str) -> tuple[Any, list[Any]]:
    """`field_annotation` の、列にならないフィールドにも使える版。"""
    info = field_info(model, name)
    annotation, metadata = unwrap(getattr(info, "annotation", None))
    return annotation, [*metadata, *getattr(info, "metadata", ())]


def max_length(metadata: Iterable[Any]) -> int | None:
    """メタデータ中の有効な `max_length`。無ければ None。

    重複して宣言された場合、Pydantic は最も厳しいものではなく **最後のもの** を使う
    (`Field(max_length=5), Field(max_length=30)` は 30 文字まで受け付ける)。
    """
    effective: int | None = None
    for constraint in metadata:
        # Annotated の内側では FieldInfo のまま残り、制約はその metadata に入っている。
        nested = max_length(getattr(constraint, "metadata", ()))
        bound = getattr(constraint, "max_length", None)
        if nested is not None:
            effective = nested
        elif isinstance(bound, int):
            effective = bound
    return effective
