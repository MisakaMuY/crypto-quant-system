"""v2 导航页面注册表：自动交易、策略分析（智能择策+策略研究+升级中心）、K线行情与下单、历史回测（含数据采集）。"""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QWidget

from app.pages.auto_trader import AutoTraderPage
from app.pages.batch import BatchPage
from app.pages.okx_trade import OkxTradePage
from app.pages.selector_lab import SelectorLabPage


@dataclass(frozen=True)
class PageSpec:
    key: str
    title: str
    factory: Callable[..., QWidget]


PAGES: tuple[PageSpec, ...] = (
    PageSpec(key="auto_trader", title="自动交易", factory=AutoTraderPage),
    PageSpec(key="selector_lab", title="策略分析", factory=SelectorLabPage),
    PageSpec(key="okx_trade", title="", factory=OkxTradePage),
    PageSpec(key="batch", title="历史回测", factory=BatchPage),
)
