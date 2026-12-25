"""`schemaxl.testing`(極端な値の行と、配置計画のスナップショット)のテスト。"""

import json
import subprocess
import sys
from dataclasses import MISSING, asdict, fields, replace
from datetime import time
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import pytest
from examples.allergy_report import AllergyReport, AllergyRow
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field, create_model

from schemaxl import Layout, PlacementPlan, profile
from schemaxl.core.errors import LayoutWarning
from schemaxl.core.plan import CellPlacement, PageSetup
from schemaxl.testing import PlanSnapshot, extreme_rows
from schemaxl.testing._extreme import extreme_values
from schemaxl.testing._snapshot import assert_matches, dump_plan
from tests.test_extreme import MealRow, TypesReport, TypesRow


def test_extreme_values_respect_the_field() -> None:
    class Row(BaseModel):
        code: Annotated[str, Field(max_length=4, pattern="^[A-Z]+$")]
        name: Annotated[str, Field(max_length=3)]
        note: str | None
        count: Annotated[int, Field(ge=0)]

    assert extreme_values(Row, "code") == ["WWWW"]
    names = extreme_values(Row, "name")
    assert {"あああ", "WWW", "", "   ", "あ\nあ"} <= set(names)
    assert max(map(len, names)) == 3
    assert None in extreme_values(Row, "note")
    assert min(extreme_values(Row, "count")) == 0
    rows = extreme_rows(Row)
    assert not any("\n" in row["name"] for row in rows)
    assert {row["name"] for row in rows} == {name for name in names if "\n" not in name}
    # リストの中の改行も除く。
    allergens = [row["allergens"] for row in extreme_rows(AllergyRow)]
    assert max(map(len, allergens)) > 1
    assert not any("\n" in item for items in allergens for item in items)


def test_numbers_include_the_bounds_of_the_field() -> None:
    class Row(BaseModel):
        count: Annotated[int, Field(ge=10, le=20)]
        rate: Annotated[float, Field(gt=0, lt=100)]
        fee: Annotated[Decimal, Field(max_digits=5, decimal_places=2)]
        lot: Annotated[int, Field(multiple_of=12, gt=0)]
        endless: Annotated[float, Field(le=float("inf"))]

    assert set(extreme_values(Row, "count")) == {10, 11, 19, 20}
    assert {1.0, 99.0, 0.1} <= set(extreme_values(Row, "rate"))
    assert {Decimal("999.99"), Decimal("-999.99")} <= set(extreme_values(Row, "fee"))
    assert {12, 12000} <= set(extreme_values(Row, "lot"))
    assert 0 in extreme_values(Row, "endless")


def test_numbers_satisfy_the_constraints_together() -> None:
    class Row(BaseModel):
        week: Annotated[int, Field(ge=100, le=110, multiple_of=7)]
        rate: Annotated[float, Field(gt=0, lt=0.05)]
        fee: Annotated[Decimal, Field(gt=0, lt=Decimal("0.002"), decimal_places=3)]
        coarse: Annotated[
            Decimal, Field(gt=Decimal("0.129"), lt=Decimal("0.146"), decimal_places=2)
        ]
        tenth: Annotated[float, Field(gt=0.5, lt=0.8, multiple_of=0.1)]
        wide: Annotated[Decimal, Field(ge=Decimal("-1e20"), le=Decimal("1e20"), multiple_of=3)]
        long: Annotated[Decimal, Field(max_digits=28, decimal_places=2)]

    assert extreme_values(Row, "week") == [105]
    assert all(0 < value < 0.05 for value in extreme_values(Row, "rate"))
    assert min(extreme_values(Row, "rate")) < 0.001
    assert extreme_values(Row, "fee") == [Decimal("0.001")]
    assert extreme_values(Row, "coarse") == [Decimal("0.13"), Decimal("0.14")]
    assert extreme_values(Row, "tenth") == [0.6, 0.7]
    assert max(extreme_values(Row, "wide")) == Decimal(10**20 - 1)
    assert Decimal("9" * 26 + ".99") in extreme_values(Row, "long")


def test_a_list_is_made_of_the_items_it_accepts() -> None:
    class Row(BaseModel):
        counts: Annotated[list[Annotated[int, Field(ge=0)]], Field(max_length=3)]
        # 使える要素が無くても、空のリストは使える。
        codes: list[Annotated[str, Field(pattern="^[a-z]{2}-[0-9]$")]]

    assert extreme_values(Row, "counts") == [[], [0], [0, 1, 999]]
    assert extreme_values(Row, "codes") == [[]]


@pytest.mark.parametrize("limit", [1, 3, 50])
def test_a_list_has_as_many_items_as_allowed(limit: int) -> None:
    class Row(BaseModel):
        tags: Annotated[list[Annotated[str, Field(max_length=5)]], Field(max_length=limit)]

    for newlines in (False, True):
        lengths = {len(row["tags"]) for row in extreme_rows(Row, newlines=newlines)}
        assert lengths == {0, 1, limit}


def test_the_same_model_gives_the_same_rows() -> None:
    assert extreme_rows(MealRow) == extreme_rows(MealRow)
    assert extreme_rows(MealRow) != extreme_rows(MealRow, newlines=True)


def test_given_values_replace_the_made_ones() -> None:
    class Row(BaseModel):
        code: Annotated[str, Field(pattern="^[a-z]{2}-[0-9]{3}$"), Layout(header="番号")]
        at: Annotated[time, Layout(header="時刻")]
        name: Annotated[str, Field(max_length=3), Layout(header="名前")]

    with pytest.raises(ValueError, match="code: .*values="):
        extreme_rows(Row)
    codes = ["ab-123", "zz-999"]
    with pytest.raises(TypeError, match="at: .*values="):
        extreme_rows(Row, values={"code": codes})
    with pytest.raises(ValueError, match=r"行モデルに無い.*\['nmae'\]"):
        extreme_rows(Row, values={"nmae": ["あ"]})
    with pytest.raises(ValueError, match="name: "):
        extreme_rows(Row, values={"code": codes, "at": [time(9)], "name": []})
    rows = extreme_rows(Row, values={"code": codes, "at": iter([time(9)])})
    assert [row["code"] for row in rows[:3]] == ["ab-123", "zz-999", "ab-123"]
    assert {row["at"] for row in rows} == {time(9)}
    # 渡した値は、改行を含んでいてもそのまま使う。
    text = {"code": codes, "at": [time(9)], "name": ["あ\n"]}
    assert extreme_rows(Row, values=text)[0]["name"] == "あ\n"


def test_a_field_that_is_not_printed_can_be_left_to_its_default() -> None:
    class Row(BaseModel):
        name: Annotated[str, Field(max_length=3), Layout(header="名前")]
        extra: dict[str, int] = {}

    class Needed(Row):
        required: dict[str, int]

    assert all(row.keys() == {"name"} for row in extreme_rows(Row))
    with pytest.raises(TypeError, match="required: "):
        extreme_rows(Needed)


def test_the_rows_use_the_alias_that_the_model_accepts() -> None:
    class Row(BaseModel):
        name: Annotated[str, Field(max_length=3, alias="氏名"), Layout(header="名前")]
        kana: Annotated[
            str,
            Field(max_length=3, validation_alias=AliasChoices(AliasPath("a", 0), "カナ")),
            Layout(header="カナ"),
        ]

    class ByName(Row):
        model_config = ConfigDict(populate_by_name=True)

    class OnlyPath(BaseModel):
        name: Annotated[str, Field(validation_alias=AliasPath("a", 0)), Layout(header="名前")]

    for model, keys in ((Row, {"氏名", "カナ"}), (ByName, {"name", "kana"})):
        rows = extreme_rows(model)
        assert rows[0].keys() == keys
        assert len(rows) > 1
        for row in rows:
            model(**row)
    with pytest.raises(TypeError, match="name: .*AliasPath"):
        extreme_rows(OnlyPath)


def test_overlapping_aliases_do_not_mix_up_the_fields() -> None:
    def chosen(**aliases: AliasChoices | str) -> set[str]:
        types = {"count": int, "name": Annotated[str, Field(max_length=3)]}
        fields: Any = {
            field: (types[field], Field(validation_alias=alias)) for field, alias in aliases.items()
        }
        model = create_model("Row", **fields)
        rows = extreme_rows(model)
        for row in rows:
            read = model(**row)
            assert set(row.values()) == set(read.model_dump().values())
        return set(rows[0])

    shared = AliasChoices("shared", "name")
    assert chosen(count=AliasChoices("shared", "count"), name=shared) == {"count", "name"}
    assert chosen(count="shared2", name=shared) == {"shared2", "shared"}
    with pytest.raises(TypeError, match="別名が重なっていて"):
        chosen(count="shared", name=shared)
    with pytest.raises(TypeError, match="別名が重なっていて"):
        chosen(count="shared", name="shared")


def test_the_rows_can_be_given_to_the_report_as_they_are() -> None:
    assert AllergyReport.plan(extreme_rows(AllergyRow)).cells
    assert not [
        finding
        for finding in profile(AllergyReport, extreme_rows(AllergyRow)).findings
        if finding.kind == "invalid"
    ]


# --- 配置計画のスナップショット -------------------------------------------------------


def test_a_changed_plan_is_shown_as_a_diff_of_cells(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    plan = TypesReport.plan(extreme_rows(TypesRow))
    with pytest.raises(AssertionError, match=r"plan\.json が無い"):
        assert_matches(path, plan, update=False)
    assert_matches(path, plan, update=True)
    assert_matches(path, plan, update=False)

    widths = {**plan.column_widths, 1: plan.column_widths[1] + 3}
    cells = [replace(plan.cells[0], value="変更"), *plan.cells[1:]]
    with pytest.raises(AssertionError) as raised:
        assert_matches(path, replace(plan, cells=cells, column_widths=widths), update=False)
    changed = [line for line in str(raised.value).splitlines() if line[:2] in ("- ", "+ ")]
    assert len(changed) == 4  # 変えたセルと列幅の、前と後だけ
    assert "--update-snapshots" in str(raised.value)


def test_cell_values_are_compared_without_rounding(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    cell = CellPlacement(row=1, col=1, value=1.00001, font_pt=11.0, value_kind="number")
    assert_matches(path, PlacementPlan(cells=[cell]), update=True)
    with pytest.raises(AssertionError, match=r"1\.00002"):
        assert_matches(path, PlacementPlan(cells=[replace(cell, value=1.00002)]), update=False)


def test_the_omitted_defaults_do_not_change() -> None:
    # スナップショットは既定値のままの項目を省くので、既定値の変更はここで気づく。
    types = (PlacementPlan, CellPlacement, PageSetup, LayoutWarning)
    defaults = [
        {field.name: field.default for field in fields(kind) if field.default is not MISSING}
        for kind in types
    ]
    assert defaults == [
        {
            "header_rows": 0,
            "page": None,
            "print_area": None,
            "sheet_name": None,
            "header_first_row": 1,
            "line_height": 15 / 11,
        },
        {
            "row_span": 1,
            "col_span": 1,
            "value": None,
            "value_kind": "text",
            "number_format": None,
            "font_pt": None,
            "wrap": False,
            "bold": False,
            "align": None,
            "valign": "top",
            "background": None,
            "border": None,
            "font_name": None,
            "lines": None,
        },
        {"header_margin_pt": 0.0, "footer_margin_pt": 0.0, "header": None, "footer": None},
        {"field_name": None, "row": None, "col": None, "overage_pt": None},
    ]


def test_the_dump_is_json_that_keeps_every_cell() -> None:
    plan = TypesReport.plan(extreme_rows(TypesRow))
    dumped = json.loads(dump_plan(plan))
    assert len(dumped["cells"]) == len(plan.cells)
    first = asdict(plan.cells[0])
    assert dumped["cells"][0].items() <= first.items()


# --- pytest プラグイン ----------------------------------------------------------------

PROJECT = """
    from typing import Annotated
    from pydantic import BaseModel, Field
    from schemaxl import A4, Layout, Report, Table, mm

    class Row(BaseModel):
        name: Annotated[str, Field(max_length=5), Layout(header="名前")]

    class RowReport(Report[Row]):
        page = A4(margin=mm(15))
        body = Table()
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    """`schemaxl.testing` を使う、利用者のプロジェクト。"""
    pytester.makeconftest('pytest_plugins = ["schemaxl.testing.pytest_plugin"]')
    pytester.makepyfile(report=PROJECT)
    pytester.syspathinsert()
    return pytester


def test_a_snapshot_is_written_next_to_the_test_and_compared(project: pytest.Pytester) -> None:
    source = """
        import pytest
        from report import RowReport

        def test_plan(plan_snapshot):
            plan_snapshot(RowReport.plan([{"name": "NAME"}]))

        class TestReport:
            @pytest.mark.parametrize("name", ["あ", "a/b"])
            def test_plan(self, plan_snapshot, name):
                plan_snapshot(RowReport.plan([{"name": name}]))
                plan_snapshot(RowReport.plan([]), "empty " + name)
    """
    project.makepyfile(test_user=source.replace("NAME", "前"))
    missing = project.runpytest_subprocess()
    missing.assert_outcomes(failed=3)
    missing.stdout.fnmatch_lines(["*test_plan.json が無い*--update-snapshots*"])
    assert not (project.path / "snapshots").exists()

    project.runpytest_subprocess("--update-snapshots").assert_outcomes(passed=3)
    written = {path.name for path in (project.path / "snapshots" / "test_user").iterdir()}
    assert len(written) == 5
    assert {"test_plan.json", "empty_a_b.json", "TestReport.test_plan_a_b.json"} <= written
    project.runpytest_subprocess().assert_outcomes(passed=3)

    project.makepyfile(test_user=source.replace("NAME", "後"))
    changed = project.runpytest_subprocess()
    changed.assert_outcomes(passed=2, failed=1)
    changed.stdout.fnmatch_lines(["*配置計画が test_plan.json と違う*", '*-*"前"*', '*+*"後"*'])


def test_two_snapshots_cannot_share_a_file(project: pytest.Pytester) -> None:
    project.makepyfile(
        test_user="""
        import pytest
        from report import RowReport

        def test_twice(plan_snapshot):
            plan_snapshot(RowReport.plan([]))
            plan_snapshot(RowReport.plan([{"name": "a"}]))

        @pytest.mark.parametrize("name", ["same", "Same"])
        def test_shared(plan_snapshot, name):
            plan_snapshot(RowReport.plan([]), name)
        """
    )
    result = project.runpytest_subprocess("--update-snapshots")
    result.assert_outcomes(passed=1, failed=2)
    result.stdout.fnmatch_lines(["*test_twice.json は test_user.py::test_twice で使用済み*"])


def test_long_names_are_shortened_but_kept_apart(tmp_path: Path) -> None:
    def snapshot(update: bool) -> PlanSnapshot:
        return PlanSnapshot(
            directory=tmp_path, default_name="test_plan", update=update, test="t", owners={}
        )

    names = ["あ" * 300, "あ" * 299 + "い", "a" * 300, "short"]
    plans = [PlacementPlan(sheet_name=name) for name in names]
    for update in (True, False):
        compare = snapshot(update)
        for name, plan in zip(names, plans, strict=True):
            compare(plan, name)
    files = [path.name for path in tmp_path.iterdir()]
    assert len(files) == 4
    assert max(len(name.encode()) for name in files) <= 255
    assert "short.json" in files


def test_a_failed_comparison_can_be_repeated(tmp_path: Path) -> None:
    compare = PlanSnapshot(
        directory=tmp_path, default_name="test_plan", update=False, test="t", owners={}
    )
    for _ in range(2):
        with pytest.raises(AssertionError, match="が無い"):
            compare(PlacementPlan())


def test_snapshots_are_not_updated_in_parallel(project: pytest.Pytester) -> None:
    # pytest-xdist の代わりに、同じ名前のオプションだけを足す。
    project.makepyfile(
        fake_xdist="""
        def pytest_addoption(parser):
            parser.addoption("--numprocesses", type=int)
        """
    )
    project.makepyfile("def test_nothing(): pass")
    options = ("-p", "no:xdist", "-p", "fake_xdist", "--update-snapshots")
    refused = project.runpytest_subprocess(*options, "--numprocesses=2")
    refused.stderr.fnmatch_lines(["*pytest-xdist の並列実行では使えない*"])
    project.runpytest_subprocess(*options, "--numprocesses=0").assert_outcomes(passed=1)
    project.runpytest_subprocess(*options[:-1], "--numprocesses=2").assert_outcomes(passed=1)


def test_nothing_is_added_to_pytest_unless_asked(pytester: pytest.Pytester) -> None:
    pytester.makepyfile("def test_plan(plan_snapshot): pass")
    pytester.runpytest_subprocess().assert_outcomes(errors=1)
    assert "--update-snapshots" not in pytester.runpytest_subprocess("--help").stdout.str()


def test_the_module_does_not_need_pytest() -> None:
    code = "import sys; sys.modules['pytest'] = None; import schemaxl.testing"
    subprocess.run([sys.executable, "-c", code], check=True)
