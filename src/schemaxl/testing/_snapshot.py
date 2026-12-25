"""`PlacementPlan` を、差分の読めるテキストにして保存済みのものと突き合わせる。"""

from __future__ import annotations

import json
import re
from dataclasses import MISSING, fields, is_dataclass
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
from typing import Any

from schemaxl.core.plan import PlacementPlan

# ファイル名の上限は多くの環境で 255 バイト。拡張子とハッシュの分も空けておく。
_MAX_STEM_BYTES = 200


def _plain(value: Any) -> Any:
    """JSON にできる値。データクラスは、既定値のままの項目を省く。

    省くのは、項目を増やしただけですべてのスナップショットが変わるのを防ぐため。既定値が
    変わったことはここでは分からないので、schemaxl 側のテストで固定する。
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
    __tracebackhide__ = True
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


def _file_stem(name: str) -> str:
    """`name` をファイル名に使える形にする。長すぎるときは縮め、元の名前のハッシュで区別する。"""
    stem = re.sub(r"[^\w.-]+", "_", name).strip("_")
    encoded = stem.encode()
    if len(encoded) <= _MAX_STEM_BYTES:
        return stem
    digest = sha256(name.encode()).hexdigest()[:12]
    return f"{encoded[:_MAX_STEM_BYTES].decode(errors='ignore')}-{digest}"


class PlanSnapshot:
    """`plan_snapshot` fixture の本体。`plan_snapshot(plan)` と呼ぶ。

    1 つのテストで何度も使うときは、2 つ目の引数で名前を付けて分ける。
    """

    def __init__(
        self,
        *,
        directory: Path,
        default_name: str,
        update: bool,
        test: str,
        owners: dict[str, str],
    ) -> None:
        self._directory = directory
        self._default_name = default_name
        self._update = update
        self._test = test
        self._owners = owners
        self._used: set[str] = set()

    def __call__(self, plan: PlacementPlan, name: str | None = None) -> None:
        __tracebackhide__ = True  # 失敗の表示を、呼び出したテストの行で止める
        path = self._directory / f"{_file_stem(self._default_name if name is None else name)}.json"
        # 同じファイルを 2 か所で使うと、書き換えのときに片方が黙って消える。大文字と小文字を
        # 区別しないファイルシステムもあるので、そろえて比べる。
        key = str(path).casefold()
        owner = self._owners.setdefault(key, self._test)
        if key in self._used or owner != self._test:
            raise ValueError(
                f"スナップショット {path.name} は {owner} で使用済み。"
                'plan_snapshot(plan, "名前") のように、別の名前を付ける'
            )
        assert_matches(path, plan, update=self._update)
        self._used.add(key)
