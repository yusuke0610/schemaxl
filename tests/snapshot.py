"""`PlacementPlan` を、差分の読めるテキストにして保存済みのものと突き合わせる(テスト用)。"""

from __future__ import annotations

import json
from dataclasses import MISSING, fields, is_dataclass
from difflib import unified_diff
from pathlib import Path
from typing import Any

from schemaxl import PlacementPlan


def _plain(value: Any) -> Any:
    """JSON にできる値。データクラスは、既定値のままの項目を省く。

    省くのは、項目を増やしただけですべてのスナップショットが変わるのを防ぐため。既定値が
    変わったことはここでは分からないので、`test_the_omitted_defaults_do_not_change` で固定する。
    """
    if is_dataclass(value):
        shown = {}
        for field in fields(value):
            item = getattr(value, field.name)
            if field.default is MISSING or item != field.default:
                # セルの値は入力そのものなので丸めない。丸めるのは計算した寸法だけ。
                shown[field.name] = item if field.name == "value" else _plain(item)
        return shown
    if isinstance(value, float):
        return round(value, 4)  # 環境による計算誤差を差分にしない
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def dump_plan(plan: PlacementPlan) -> str:
    """計画を JSON にする。差分がセル単位で読めるよう、1 セルを 1 行に書く。"""

    def one_line(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    lines = []
    for name, value in _plain(plan).items():
        if isinstance(value, list) and value:
            items = ",\n".join(f"    {one_line(item)}" for item in value)
            shown = f"[\n{items}\n  ]"
        elif isinstance(value, dict) and value:
            items = ",\n".join(f"    {one_line(key)}: {one_line(value[key])}" for key in value)
            shown = f"{{\n{items}\n  }}"
        else:
            shown = one_line(value)
        lines.append(f"  {one_line(name)}: {shown}")
    return "{\n" + ",\n".join(lines) + "\n}\n"


def assert_matches(path: Path, plan: PlacementPlan, *, update: bool) -> None:
    """計画が `path` の内容と同じか確かめる。`update` なら、確かめずに書き換える。"""
    actual = dump_plan(plan)
    if update:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8", newline="\n")
        return
    how = "意図した変更なら pytest --update-snapshots で書き換え、差分をコミットする"
    if not path.exists():
        raise AssertionError(f"スナップショット {path.name} が無い。{how}")
    expected = path.read_text(encoding="utf-8")
    if actual != expected:
        diff = "\n".join(
            unified_diff(
                expected.splitlines(), actual.splitlines(), "保存済み", "今回", n=1, lineterm=""
            )
        )
        raise AssertionError(f"配置計画が {path.name} と違う。{how}\n{diff}")
