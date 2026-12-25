"""帳票のテストを書くための部品。

- `extreme_rows`: 行モデルの宣言から、境界の値(上限いっぱいの文字列・空文字・区切りの無い長い語など)を
  並べた行を作る。
- `plan_snapshot`: 配置計画を保存済みのものと突き合わせる pytest の fixture。`conftest.py` に
  `pytest_plugins = ["schemaxl.testing.pytest_plugin"]` と書いたときだけ有効になる。

このモジュールは pytest を import しない(`extreme_rows` は pytest なしでも使える)。
"""

from schemaxl.testing._extreme import extreme_rows
from schemaxl.testing._snapshot import PlanSnapshot

__all__ = ["PlanSnapshot", "extreme_rows"]
