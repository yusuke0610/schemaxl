"""DB の列の長さと、行モデルの `max_length` の突き合わせ(`schemaxl.check_db`)。

`check` は「`max_length` までの値なら紙に収まるか」を見る。その `max_length` が DB の `varchar(n)` より
短いと、DB に入っている正しい値で `render` が失敗する。ここでは両者の食い違いを、データを見ずに見つける。

DB には接続しない。`information_schema.columns` などを検索した結果を渡してもらうので、DB の種類や
ドライバに依存せず、I/O を持たない純粋関数のままでいられる。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from pydantic import AliasChoices, BaseModel

from schemaxl.core.errors import (
    WARNING_DB_LONGER,
    WARNING_DB_NOT_FOUND,
    WARNING_DB_UNDECLARED,
    LayoutWarning,
)
from schemaxl.core.fields import annotation_of, max_length


class _Lengths:
    """DB の列名 → 長さの上限(文字数)。上限が無ければ None。"""

    def __init__(
        self, lengths: Mapping[str, int | None] | Iterable[tuple[str, int | None]]
    ) -> None:
        pairs = lengths.items() if isinstance(lengths, Mapping) else lengths
        self._exact: dict[str, set[int | None]] = {}
        self._folded: dict[str, set[int | None]] = {}
        for name, length in pairs:
            # SQL Server は varchar(max) を -1 で返す。
            bound = None if length is None or length < 0 else int(length)
            self._exact.setdefault(name, set()).add(bound)
            self._folded.setdefault(name.casefold(), set()).add(bound)

    def __contains__(self, name: str) -> bool:
        return name.casefold() in self._folded

    def __getitem__(self, name: str) -> int | None:
        # 列名を大文字で返す DB もあるので、同じ綴りが無ければ大文字と小文字を区別せずに探す。
        found = self._exact.get(name) or self._folded[name.casefold()]
        if len(found) > 1:
            raise ValueError(
                f"DB の列 {name} が複数あり、長さが違う。検索する表やスキーマを 1 つに絞るか、"
                "列名に表の名前を付けて columns= で対応を指定する"
            )
        return next(iter(found))


def _names(model: type[BaseModel], field: str) -> list[str]:
    """DB の列名の候補。`render` に渡す dict のキーになる別名を、フィールド名より先に探す。

    両方の名前の列があるときに、Pydantic が値を読むほう(別名)の長さと比べるため。
    """
    alias = model.model_fields[field].validation_alias
    if model.model_config.get("validate_by_alias") is False:
        alias = None
    choices = alias.choices if isinstance(alias, AliasChoices) else [alias]
    return [*(choice for choice in choices if isinstance(choice, str)), field]


def check_db(
    model: type[BaseModel],
    lengths: Mapping[str, int | None] | Iterable[tuple[str, int | None]],
    *,
    columns: Mapping[str, str | None] | None = None,
) -> list[LayoutWarning]:
    """`model` の `str` のフィールドについて、DB の列の長さとの食い違いを宣言順に返す。

    - `model`: 行モデル(`KeyValue` のモデルでもよい)。
    - `lengths`: DB の列名と長さの上限(文字数。無ければ None)の組、またはその dict。
      `SELECT column_name, character_maximum_length FROM information_schema.columns` の結果を渡せる。
    - `columns`: フィールド名 → DB の列名。名前が違う列だけ指定する。DB の列に対応しない
      フィールド(SQL で組み立てた値など)は None にすると、突き合わせない。

    `max_length` のほうが長いのは、収まらない値が来ないので報告しない。`list` や `Enum` など、
    `str` でないフィールドは対象外。
    """
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise TypeError(f"Report ではなく、行モデル(BaseModel のサブクラス)を渡す: {model!r}")
    known = _Lengths(lengths)
    columns = columns if columns is not None else {}
    for field, name in columns.items():
        if field not in model.model_fields:
            raise ValueError(f"columns に、行モデルに無いフィールドがある: {field}")
        if name is not None and name not in known:
            raise ValueError(f"columns で {field} に指定した DB の列 {name} が、lengths に無い")

    findings = []
    for field in model.model_fields:
        annotation, metadata = annotation_of(model, field)
        if annotation is not str or (field in columns and columns[field] is None):
            continue
        given = columns.get(field)
        names = [given] if given is not None else _names(model, field)
        name = next((name for name in names if name in known), None)
        if name is None:
            kind = WARNING_DB_NOT_FOUND
            message = "同じ名前の DB の列が無く、突き合わせていない(columns= で対応を指定する)"
        else:
            # `Field` に無ければ、モデル全体の設定が使われる。
            declared = max_length(metadata)
            if declared is None:
                declared = model.model_config.get("str_max_length")
            difference = _difference(name, known[name], declared)
            if difference is None:
                continue
            kind, message = difference
        findings.append(LayoutWarning(message=message, kind=kind, field_name=field))
    return findings


def _difference(name: str, stored: int | None, declared: int | None) -> tuple[str, str] | None:
    """DB の長さ `stored` と `max_length` の食い違い(種別, 説明)。問題なければ None。"""
    if declared is None:
        if stored is None:  # どちらにも上限が無いことは、`check` が unbounded で知らせる
            return None
        return WARNING_DB_UNDECLARED, (
            f"max_length が無い。DB の列 {name} は {stored} 文字までなので、"
            f"Field(max_length={stored}) を付けると schemaxl check で検証できる"
        )
    if stored is not None and stored <= declared:
        return None
    limit = "には長さの上限が無い" if stored is None else f"は {stored} 文字まで入る"
    return WARNING_DB_LONGER, (
        f"DB の列 {name} {limit}が、max_length={declared}。これを超える値があると render が失敗する"
    )
