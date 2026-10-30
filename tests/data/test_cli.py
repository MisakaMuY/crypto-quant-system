from dataclasses import replace

import pytest

import data.__main__ as cli
from data import download
from data.config import load_config


@pytest.fixture
def planned(tmp_path, monkeypatch):
    """不联网：截下 download.run 收到的文件计划。"""
    cfg = replace(load_config(), store_dir=tmp_path)
    (tmp_path / "binance_um").mkdir()
    (tmp_path / "binance_um" / "symbols.csv").write_text(
        "symbol,first_month,last_month,months\nAUSDT,2023-11,2024-02,4\n币安USDT,2024-02,2024-03,2\n",
        encoding="utf-8",
    )
    jobs: list[download.Job] = []

    def fake_run(js, *args, **kwargs):
        jobs.extend(js)
        return download.Summary()

    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(download, "run", fake_run)
    return tmp_path, jobs


def test_download_all_symbols_uses_each_listing_range(planned):
    _, jobs = planned
    args = ["download", "--all-symbols", "--timeframes", "1d", "--kinds", "trade"]
    assert cli.main([*args, "--start", "2024-01", "--end", "2024-02"]) == 0
    assert sorted(j.key for j in jobs) == [
        "trade/AUSDT/1d/2024-01",
        "trade/AUSDT/1d/2024-02",
        "trade/币安USDT/1d/2024-02",  # 2024-03 超出 --end
    ]


def test_download_need_csv_plans_exact_symbol_months(planned):
    tmp_path, jobs = planned
    need = tmp_path / "need.csv"
    need.write_text("symbol,month\nAUSDT,2024-01\nBUSDT,2024-03\n", encoding="utf-8")
    assert cli.main(["download", "--need", str(need), "--timeframes", "5m"]) == 0
    assert sorted(j.key for j in jobs) == [
        "funding/AUSDT/-/2024-01",
        "funding/BUSDT/-/2024-03",
        "mark/AUSDT/5m/2024-01",
        "mark/BUSDT/5m/2024-03",
        "trade/AUSDT/5m/2024-01",
        "trade/BUSDT/5m/2024-03",
    ]


def test_download_requires_exactly_one_source(planned):
    with pytest.raises(SystemExit):
        cli.main(["download", "--timeframes", "5m"])
