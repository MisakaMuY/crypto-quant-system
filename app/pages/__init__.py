"""导航页面注册表：新增入口只需在 PAGES 里加一项，主窗口不用改。"""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QWidget

from app.pages.auto_trading import AutoTradingPage
from app.pages.batch import BatchPage
from app.pages.okx_trading import OkxTradingPage
from app.pages.relay import RelayPage
from app.pages.research import ResearchPage
from app.pages.todos import TodoPage
from app.pages.validation import ValidationPage


@dataclass(frozen=True)
class PageSpec:
    key: str
    title: str
    factory: Callable[[], QWidget]


PAGES: tuple[PageSpec, ...] = (
    PageSpec(key="batch", title="历史回溯", factory=BatchPage),
    PageSpec(key="relay", title="转达板", factory=RelayPage),
    PageSpec(key="validation", title="单点调试", factory=ValidationPage),
    PageSpec(key="research", title="量策 S1", factory=ResearchPage),
    PageSpec(key="todos", title="项目待办", factory=TodoPage),
    PageSpec(key="auto_trading", title="模拟自动交易", factory=AutoTradingPage),
    PageSpec(key="okx_trading", title="欧易自动交易", factory=OkxTradingPage),
)
