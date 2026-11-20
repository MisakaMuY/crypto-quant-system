"""v2 导航页面注册表：自动交易、行情与手动下单、历史回测、策略研究、数据采集。"""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QWidget

from app.pages.auto_trader import AutoTraderPage
from app.pages.batch import BatchPage
from app.pages.data_page import DataPage
from app.pages.okx_trade import OkxTradePage
from app.pages.research import ResearchPage
from app.pages.selector_lab import SelectorLabPage


@dataclass(frozen=True)
class PageSpec:
    key: str
    title: str
    factory: Callable[..., QWidget]


PAGES: tuple[PageSpec, ...] = (
    PageSpec(key="auto_trader", title="自动交易", factory=AutoTraderPage),
    PageSpec(key="selector_lab", title="智能择策", factory=SelectorLabPage),
    PageSpec(key="okx_trade", title="行情与下单", factory=OkxTradePage),
    PageSpec(key="batch", title="历史回测", factory=BatchPage),
    PageSpec(key="research", title="策略研究", factory=ResearchPage),
    PageSpec(key="data", title="数据采集", factory=DataPage),
)
