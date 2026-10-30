"""币安官方公开历史数据站 data.binance.vision（USDⓈ-M 永续）。

只读公开文件，不用 API Key。币安 API 在当前网络下返回 451，所以不走 API（见决策 0005）。
"""

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from urllib.parse import quote

FILE_BASE = "https://data.binance.vision/data/futures/um/monthly"
LISTING_BASE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
LISTING_PREFIX = "data/futures/um/monthly/klines/"

# 数据种类 → 数据站上的目录名
KIND_DIRS = {"trade": "klines", "mark": "markPriceKlines", "funding": "fundingRate"}


class NotAvailable(Exception):
    """数据站上没有这个文件（例如该月交易对尚未上市或已下架）。"""


class ChecksumMismatch(Exception):
    pass


def file_name(kind: str, symbol: str, month: str, interval: str | None = None) -> str:
    if kind == "funding":
        return f"{symbol}-fundingRate-{month}.zip"
    return f"{symbol}-{interval}-{month}.zip"


def file_url(kind: str, symbol: str, month: str, interval: str | None = None) -> str:
    # 有的交易对名含中文等非 ASCII 字符，路径要做百分号编码
    name = quote(file_name(kind, symbol, month, interval))
    if kind == "funding":
        return f"{FILE_BASE}/{KIND_DIRS[kind]}/{quote(symbol)}/{name}"
    return f"{FILE_BASE}/{KIND_DIRS[kind]}/{quote(symbol)}/{interval}/{name}"


class HttpFetcher:
    """带超时、重试和退避的 GET；404 直接抛 NotAvailable，不重试。"""

    def __init__(self, use_proxy: bool, timeout: float, retries: int) -> None:
        handlers = [] if use_proxy else [urllib.request.ProxyHandler({})]
        self._opener = urllib.request.build_opener(*handlers)
        self._timeout = timeout
        self._retries = retries

    def get(self, url: str) -> bytes:
        for attempt in range(self._retries + 1):
            try:
                with self._opener.open(url, timeout=self._timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise NotAvailable(url) from e
                if e.code not in (429, 500, 502, 503, 504) or attempt == self._retries:
                    raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == self._retries:
                    raise
            time.sleep(2**attempt)
        raise AssertionError("unreachable")


Fetch = Callable[[str], bytes]


def download_verified(fetch: Fetch, url: str) -> bytes:
    """下载 zip 并用同名 .CHECKSUM 文件校验 SHA256。"""
    payload = fetch(url)
    expected = fetch(url + ".CHECKSUM").decode().split()[0].lower()
    actual = hashlib.sha256(payload).hexdigest()
    if actual != expected:
        raise ChecksumMismatch(f"{url}: expected {expected}, got {actual}")
    return payload


def list_symbols(fetch: Fetch) -> list[str]:
    """列出数据站上所有有过永续 K 线的交易对，包含已下架的（避免幸存者偏差）。"""
    symbols: list[str] = []
    marker = ""
    while True:
        url = f"{LISTING_BASE}?delimiter=/&prefix={quote(LISTING_PREFIX)}&marker={quote(marker)}"
        xml = fetch(url).decode()
        prefixes = re.findall(rf"<Prefix>{re.escape(LISTING_PREFIX)}([^/<]+)/</Prefix>", xml)
        symbols.extend(prefixes)
        next_marker = re.search(r"<NextMarker>([^<]+)</NextMarker>", xml)
        if "<IsTruncated>true</IsTruncated>" not in xml or not next_marker:
            return sorted(set(symbols))
        marker = next_marker.group(1)


TESTNET_EXCHANGE_INFO = "https://testnet.binancefuture.com/fapi/v1/exchangeInfo"


def fetch_contract_types(fetch: Fetch) -> list[dict[str, str]]:
    """合约分类（加密币 / 股票 / 商品…）。正式盘 API 在当前网络返回 451，只能用测试网的公开接口；
    测试网合约比正式盘少，查不到的由候选池规则另行处理（见决策 0007）。"""
    info = json.loads(fetch(TESTNET_EXCHANGE_INFO).decode())
    return sorted(
        (
            {
                "symbol": s["symbol"],
                "contract_type": s.get("contractType", ""),
                "underlying_type": s.get("underlyingType", ""),
                "underlying_sub_type": "|".join(s.get("underlyingSubType") or []),
            }
            for s in info["symbols"]
        ),
        key=lambda row: row["symbol"],
    )


def list_months(fetch: Fetch, symbol: str, interval: str = "1d") -> list[str]:
    """某交易对在数据站上有月度 K 线文件的月份（YYYY-MM），用于确定上市 / 下架范围。"""
    prefix = f"{LISTING_PREFIX}{symbol}/{interval}/"
    xml = fetch(f"{LISTING_BASE}?prefix={quote(prefix)}").decode()
    pattern = (
        rf"<Key>{re.escape(prefix)}{re.escape(symbol)}-{interval}-(\d{{4}}-\d{{2}})\.zip</Key>"
    )
    return sorted(set(re.findall(pattern, xml)))
