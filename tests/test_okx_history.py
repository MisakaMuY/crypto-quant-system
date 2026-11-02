import pytest

from data.okx_history import ArchiveReader, Collector

STEP = 300_000
START = 100 * STEP
END = 110 * STEP


class Public:
    id = "okx"
    verbose = False

    def publicGetPublicTime(self):
        return {"code": "0", "data": [{"ts": str(END + STEP)}]}

    def publicGetPublicInstruments(self, _):
        return {
            "code": "0",
            "data": [
                {
                    "instId": "BTC-USDT-SWAP",
                    "instType": "SWAP",
                    "ctType": "linear",
                    "settleCcy": "USDT",
                    "state": "live",
                    "instCategory": "1",
                    "listTime": "1",
                }
            ],
        }

    def candles(self, params, mark=False):
        cursor = int(params["after"])
        rows = []
        for stamp in range(END - STEP, START - STEP, -STEP):
            if stamp < cursor:
                rows.append(
                    [
                        str(stamp),
                        "100",
                        "102",
                        "99",
                        "101",
                        *(["1"] if mark else ["10", "1", "1000", "1"]),
                    ]
                )
        return {"code": "0", "data": rows}

    def publicGetMarketHistoryCandles(self, p):
        return self.candles(p)

    def publicGetMarketHistoryMarkPriceCandles(self, p):
        return self.candles(p, True)

    def publicGetPublicFundingRateHistory(self, p):
        return {"code": "0", "data": []}

    def publicGetMarketBooks(self, p):
        return {
            "code": "0",
            "data": [{"ts": str(END), "asks": [["101", "10"]], "bids": [["100", "10"]]}],
        }

    def publicGetPublicOpenInterest(self, p):
        return {"code": "0", "data": [{"ts": str(END), "oi": "10"}]}


def test_public_history_archives_candles_and_provenance_without_certifying_unknown_costs(tmp_path):
    output = tmp_path / "archive"
    report = Collector(Public(), output).collect(["BTC-USDT-SWAP"], "5m", START, END)
    assert report["private_api_calls"] == 0 and not report["errors"]
    assert report["datasets"]["BTC-USDT-SWAP"]["trade"]["coverage_complete"]
    assert report["datasets"]["BTC-USDT-SWAP"]["mark"]["rows"] == 10
    assert report["datasets"]["BTC-USDT-SWAP"]["funding"]["coverage_complete"] is False
    reader = ArchiveReader(output)
    frame = reader.load_klines("BTCUSDT", "5m")
    assert len(frame) == 10 and frame.iloc[0]["open"] == "100"
    assert reader.source_receipt["venue"] == "OKX"
    assert (output / "BTC-USDT-SWAP/CurrentOpenInterest.json").is_file()
    with pytest.raises(FileExistsError):
        Collector(Public(), output).collect(["BTC-USDT-SWAP"], "5m", START, END)


def test_source_tampering_is_detected_and_credentials_are_rejected(tmp_path):
    client = Public()
    client.apiKey = "SYNTHETIC_TEST"
    with pytest.raises(ValueError, match="credentials"):
        Collector(client, tmp_path / "no")
    output = tmp_path / "archive"
    Collector(Public(), output).collect(["BTC-USDT-SWAP"], "5m", START, END)
    reader = ArchiveReader(output)
    path = output / "BTC-USDT-SWAP/5m/trade/normalized.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        reader.load_klines("BTCUSDT", "5m")


def test_incomplete_candles_stay_missing_and_cannot_become_zero_bars(tmp_path):
    client = Public()
    original = client.publicGetMarketHistoryCandles

    def incomplete(params):
        result = original(params)
        result["data"][0][-1] = "0"
        return result

    client.publicGetMarketHistoryCandles = incomplete
    report = Collector(client, tmp_path / "archive").collect(["BTC-USDT-SWAP"], "5m", START, END)
    quality = report["datasets"]["BTC-USDT-SWAP"]["trade"]
    assert quality["missing_bars"] == 1 and quality["coverage_complete"] is False


def test_actual_funding_rate_and_observed_cadence_are_used_not_predicted_rate(tmp_path):
    client = Public()
    before = START - 3_600_000
    client.publicGetPublicFundingRateHistory = lambda p: {
        "code": "0",
        "data": [
            {
                "instId": "BTC-USDT-SWAP",
                "fundingTime": str(START),
                "realizedRate": "-.0001",
                "fundingRate": ".9",
            },
            {
                "instId": "BTC-USDT-SWAP",
                "fundingTime": str(before),
                "realizedRate": "0",
                "fundingRate": ".9",
            },
        ],
    }
    output = tmp_path / "archive"
    Collector(client, output).collect(["BTC-USDT-SWAP"], "5m", START, END)
    frame = ArchiveReader(output).load_funding("BTCUSDT")
    assert frame.iloc[0]["funding_rate"] == "-.0001"
    assert frame.iloc[0]["funding_interval_hours"] == 1


def test_binance_adapter_cannot_be_relabelled_as_okx(tmp_path):
    from tests.validation_core.test_local_data import MemoryData
    from validation_core.costs import OKX_COST_PROFILE
    from validation_core.local_data import LocalCaseRequest, prepare_local_case
    from validation_core.replay import SimulationConfig

    api = MemoryData()
    request = LocalCaseRequest(
        "source-label-test",
        1,
        7,
        "TOY",
        0,
        api.t,
        api.t + 48 * STEP,
        "TRAIN",
        "synthetic-test",
        "BAR_CLOSE_ASSUMED",
    )
    with pytest.raises(ValueError, match="do not relabel"):
        prepare_local_case(
            request,
            SimulationConfig(),
            tmp_path / "case",
            data_api=api,
            cost_profile=OKX_COST_PROFILE,
        )
