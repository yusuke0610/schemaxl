"""公開する名前のテスト。

`__all__` と import の片方だけを直しても、ruff と mypy は通ることがある。`__all__` にだけ足すと
`from schemaxl import *` が壊れ、`import X as X` や定義だけを足すと `*` で import できない。
"""

from types import ModuleType

import pytest

import schemaxl
import schemaxl.testing


@pytest.mark.parametrize("module", [schemaxl, schemaxl.testing], ids=lambda module: module.__name__)
def test_all_lists_exactly_the_public_names(module: ModuleType) -> None:
    # サブモジュールは import しただけで属性になるので、公開する名前に数えない。
    public = {
        name
        for name, value in vars(module).items()
        if not name.startswith("_") and not isinstance(value, ModuleType)
    }
    assert set(module.__all__) == public
