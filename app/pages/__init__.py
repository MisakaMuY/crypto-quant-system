"""导航页面注册表：新增入口只需在 PAGES 里加一项，主窗口不用改。"""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QWidget

from app.pages.batch import BatchPage
from app.pages.relay import RelayPage
from app.pages.validation import ValidationPage


@dataclass(frozen=True)
class PageSpec:
    key: str
    title: str
    factory: Callable[[], QWidget]


PAGES: tuple[PageSpec, ...] = (
    PageSpec(key="validation", title="历史回溯验证", factory=ValidationPage),
    PageSpec(key="batch", title="批量回测", factory=BatchPage),
    PageSpec(key="relay", title="转达板", factory=RelayPage),
)
