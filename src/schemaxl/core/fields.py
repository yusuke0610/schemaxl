"""行モデルのフィールドの型注釈を読む。静的検証(`check`)と仕様書(`docs`)が共有する。"""

from __future__ import annotations

import types
import typing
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
    info = field_info(model, column.field_name)
    annotation, metadata = unwrap(getattr(info, "annotation", None))
    return annotation, [*metadata, *getattr(info, "metadata", ())]
