"""テスト全体の設定。"""

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-snapshots",
        action="store_true",
        help="tests/snapshots の配置計画を、今の出力で書き換える",
    )
