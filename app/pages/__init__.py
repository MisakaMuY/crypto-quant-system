"""导航页面注册表：新增入口只需在 PAGES 里加一项，主窗口不用改。"""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QWidget

from app.pages.batch import BatchPage
from app.pages.okx_toolkit import ToolkitPage
from app.pages.research import ResearchPage
from app.pages.todos import TodoPage


@dataclass(frozen=True)
class PageSpec:
    key: str
    title: str
    factory: Callable[[], QWidget]


def official_automation(**kwargs):
    return ToolkitPage(start_auto=True, **kwargs)


PAGES: tuple[PageSpec, ...] = (
    PageSpec(key="batch", title="历史回溯", factory=BatchPage),
    PageSpec(key="research", title="策略整合 · S2研发", factory=ResearchPage),
    PageSpec(key="todos", title="项目待办", factory=TodoPage),
    PageSpec(key="okx_trading", title="欧易自动交易", factory=official_automation),
    PageSpec(key="okx_toolkit", title="OKX 官方工作台", factory=ToolkitPage),
)
