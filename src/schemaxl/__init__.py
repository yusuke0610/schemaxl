"""schemaxl — Pydantic モデルを単一の真実として Excel 帳票を宣言的に生成する。

公開 API はこのモジュールから re-export する。詳細な設計は README.md を参照。

`__version__` はパッケージバージョンの単一の真実(pyproject.toml は hatch の
dynamic version でここを読む)。
"""

from schemaxl.backends.base import Backend
from schemaxl.backends.pdf_backend import PdfBackend
from schemaxl.core.block import KeyValue, Spacer, Text
from schemaxl.core.check import check
from schemaxl.core.database import check_db
from schemaxl.core.docs import docs
from schemaxl.core.model import (
    Auto,
    Fill,
    Layout,
    Report,
    Table,
)
from schemaxl.core.overflow import Shrink, SplitBlock, TextMeasurer, Truncate, Wrap
from schemaxl.core.page import A3, A4, B5, Letter, Margin, Page
from schemaxl.core.plan import PlacementPlan
from schemaxl.core.profile import Profile, ProfileFinding, profile
from schemaxl.core.style import HeaderStyle
from schemaxl.core.units import mm, pt
from schemaxl.fonts import FontMetricsMeasurer

__all__ = [
    "A3",
    "A4",
    "B5",
    "Auto",
    "Backend",
    "Fill",
    "FontMetricsMeasurer",
    "HeaderStyle",
    "KeyValue",
    "Layout",
    "Letter",
    "Margin",
    "Page",
    "PdfBackend",
    "PlacementPlan",
    "Profile",
    "ProfileFinding",
    "Report",
    "Shrink",
    "Spacer",
    "SplitBlock",
    "Table",
    "Text",
    "TextMeasurer",
    "Truncate",
    "Wrap",
    "check",
    "check_db",
    "docs",
    "mm",
    "profile",
    "pt",
]

__version__ = "0.1.0.dev0"
