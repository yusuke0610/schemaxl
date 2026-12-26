"""DB の列の長さとの突き合わせ(`schemaxl.check_db`)のテスト。DB にはつながない。"""

from enum import Enum
from typing import Annotated, Any, Literal

import pytest
from examples.allergy_report import AllergyReport, AllergyRow
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field, ValidationError

from schemaxl import Layout, check_db


class Row(BaseModel):
    name: Annotated[str, Field(max_length=30), Layout(header="名前")]


def kinds(model: type[BaseModel], lengths: Any, **options: Any) -> list[tuple[str, str | None]]:
    return [(finding.kind, finding.field_name) for finding in check_db(model, lengths, **options)]


@pytest.mark.parametrize(
    ("stored", "found"),
    [(29, False), (30, False), (31, True), (50, True), (None, True), (-1, True)],
)
def test_a_db_column_longer_than_max_length_is_found(stored: int | None, found: bool) -> None:
    assert kinds(Row, {"name": stored}) == ([("db_longer", "name")] if found else [])
    if stored is not None and stored > 0:
        # DB に入る最長の値を渡したときに、実際に失敗するかどうかと一致する。
        longest = "あ" * stored
        if found:
            with pytest.raises(ValidationError):
                Row(name=longest)
        else:
            Row(name=longest)


def test_the_message_tells_both_lengths() -> None:
    [finding] = check_db(Row, {"name": 50})
    assert "50 文字まで" in finding.message
    assert "max_length=30" in finding.message
    assert finding.describe().startswith("(name): ")
    [unlimited] = check_db(Row, {"name": None})
    assert "上限が無い" in unlimited.message


def test_a_missing_max_length_is_suggested_from_the_db() -> None:
    class Plain(BaseModel):
        name: str
        memo: str

    [finding] = check_db(Plain, {"name": 50, "memo": None})
    assert (finding.kind, finding.field_name) == ("db_undeclared", "name")
    assert "Field(max_length=50)" in finding.message


def test_only_text_fields_are_compared() -> None:
    class Kind(Enum):
        A = "a"

    class Mixed(BaseModel):
        count: int
        kind: Kind
        choice: Literal["あ", "い"]
        tags: list[str]
        code: Annotated[str, Field(max_length=5)] | None
        # 列にならないフィールドも、検証では失敗しうるので対象にする。
        hidden: Annotated[str, Field(max_length=5)] = ""

    assert kinds(
        Mixed, {"count": None, "kind": 9, "choice": 9, "tags": 9, "code": 9, "hidden": 9}
    ) == [
        ("db_longer", "code"),
        ("db_longer", "hidden"),
    ]


def test_the_effective_max_length_is_used() -> None:
    class Limited(BaseModel):
        model_config = ConfigDict(str_max_length=10)
        by_config: str
        by_field: Annotated[str, Field(max_length=20)]
        twice: Annotated[str, Field(max_length=5), Field(max_length=20)]

    class Empty(BaseModel):
        model_config = ConfigDict(str_max_length=10)
        name: Annotated[str, Field(max_length=0)]

    assert kinds(Empty, {"name": 5}) == [("db_longer", "name")]
    assert kinds(Limited, dict.fromkeys(Limited.model_fields, 20)) == [("db_longer", "by_config")]
    for name in Limited.model_fields:
        lengths = {**dict.fromkeys(Limited.model_fields, 1), name: 15}
        values = {field: "a" * length for field, length in lengths.items()}
        if name == "by_config":
            with pytest.raises(ValidationError):
                Limited(**values)
        else:
            Limited(**values)


def test_the_result_of_a_query_can_be_given_as_it_is() -> None:
    rows = [("id", None), ("name", 50)]  # cursor.fetchall()
    assert kinds(Row, rows) == [("db_longer", "name")]
    assert kinds(Row, iter(rows)) == [("db_longer", "name")]


def test_a_column_is_looked_up_by_name_alias_and_mapping() -> None:
    class Named(BaseModel):
        name: Annotated[str, Field(max_length=5, alias="child_name")]
        kana: Annotated[
            str, Field(max_length=5, validation_alias=AliasChoices(AliasPath("a", 0), "KANA"))
        ]

    assert kinds(Named, {"CHILD_NAME": 9, "kana": 5}) == [("db_longer", "name")]
    assert kinds(Named, {"child_name": 5, "KANA": 9}) == [("db_longer", "kana")]
    # 大文字と小文字だけが違う列があれば、綴りの同じものを使う。
    assert kinds(Row, {"NAME": 50, "name": 30}) == []
    assert kinds(Row, {"name": 30, "child": 50}, columns={"name": "child"}) == [
        ("db_longer", "name")
    ]


@pytest.mark.parametrize("by_name", [False, True])
def test_the_column_that_supplies_the_value_is_compared(by_name: bool) -> None:
    class Named(BaseModel):
        model_config = ConfigDict(populate_by_name=by_name)
        name: Annotated[str, Field(max_length=5, validation_alias=AliasChoices("first", "second"))]

    # 候補の列がすべてあるとき、Pydantic が読む列だけを見る。
    lengths = {"name": 5, "second": 5, "first": 5}
    for column in lengths:
        stored = {**lengths, column: 9}
        row = {key: "a" * length for key, length in stored.items()}
        if column == "first":
            assert kinds(Named, stored) == [("db_longer", "name")]
            with pytest.raises(ValidationError):
                Named(**row)
        else:
            assert kinds(Named, stored) == []
            Named(**row)
    assert kinds(Named, {**lengths, "name": 9}, columns={"name": "name"}) == [("db_longer", "name")]


def test_a_disabled_alias_is_not_looked_up() -> None:
    class Named(BaseModel):
        model_config = ConfigDict(validate_by_alias=False, validate_by_name=True)
        name: Annotated[str, Field(max_length=5, alias="child_name")]

    assert kinds(Named, {"name": 5, "child_name": 9}) == []


def test_a_field_without_a_db_column_is_reported_unless_excluded() -> None:
    assert kinds(Row, {"nmae": 30}) == [("db_not_found", "name")]
    assert kinds(Row, {}, columns={"name": None}) == []


def test_wrong_mappings_are_errors() -> None:
    with pytest.raises(ValueError, match="行モデルに無いフィールド.*nmae"):
        check_db(Row, {"name": 30}, columns={"nmae": "name"})
    with pytest.raises(ValueError, match="DB の列 child .*lengths に無い"):
        check_db(Row, {"name": 30}, columns={"name": "child"})
    with pytest.raises(TypeError, match="行モデル"):
        check_db(AllergyReport, {})  # type: ignore[arg-type]


def test_the_same_column_of_several_tables_is_not_mixed_up() -> None:
    both = [("name", 30), ("memo", 10), ("name", 50), ("memo", 20)]
    with pytest.raises(ValueError, match="DB の列 name が複数あり"):
        check_db(Row, both)
    # 長さが同じなら、どちらの表でも結果は変わらない。行モデルに無い列は問わない。
    assert kinds(Row, [("name", 30), ("name", 30), ("memo", 10), ("memo", 20)]) == []
    named = {"children.name": 30, "staff.name": 50}
    assert kinds(Row, named, columns={"name": "staff.name"}) == [("db_longer", "name")]


def test_the_example_report() -> None:
    assert check_db(AllergyRow, {"child_name": 30}) == []
