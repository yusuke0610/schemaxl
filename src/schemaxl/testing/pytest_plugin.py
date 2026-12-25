"""`plan_snapshot` fixture と `--update-snapshots` を足す pytest プラグイン。

schemaxl を入れただけで利用者の pytest に項目が増えないよう、entry point では登録しない。使う側が
`conftest.py` に `pytest_plugins = ["schemaxl.testing.pytest_plugin"]` と書く。
"""

from __future__ import annotations

import pytest

from schemaxl.testing._snapshot import PlanSnapshot

# 使ったファイル → それを使ったテスト。別のテストが同じファイルを使う誤りを見つける。
_OWNERS = pytest.StashKey[dict[str, str]]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("schemaxl").addoption(
        "--update-snapshots",
        action="store_true",
        help="plan_snapshot の保存済みの配置計画を、今の出力で書き換える",
    )


def pytest_configure(config: pytest.Config) -> None:
    # 並列に動くプロセスどうしでは、同じファイルを使うテストがあっても気づけず、片方が消える。
    parallel = config.getoption("numprocesses", None) or config.getoption("tx", None)
    if parallel and config.getoption("--update-snapshots"):
        raise pytest.UsageError(
            "--update-snapshots は pytest-xdist の並列実行では使えない。-n 0 を付けて実行する"
        )


@pytest.fixture
def plan_snapshot(request: pytest.FixtureRequest) -> PlanSnapshot:
    """配置計画を、テストの隣の `snapshots/<モジュール名>/<テスト名>.json` と突き合わせる関数。"""
    test = request.node.nodeid
    return PlanSnapshot(
        directory=request.path.parent / "snapshots" / request.path.stem,
        # クラスの中のテストは、同じ名前がほかのクラスにもありうるのでクラス名も付ける。
        default_name=test.partition("::")[2].replace("::", "."),
        update=request.config.getoption("--update-snapshots"),
        test=test,
        owners=request.config.stash.setdefault(_OWNERS, {}),
    )
