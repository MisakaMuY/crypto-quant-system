import hashlib
import io
import json
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from data.parse import parse_klines
from validation_core.recovery import SupplementedData


class BaseData:
    def __init__(self, frame):
        self.frame = frame

    def load_klines(self, *args, **kwargs):
        return self.frame.copy()


def archive(tmp_path, count=288):
    stream = io.BytesIO()
    at = int(pd.Timestamp("2022-04-01", tz="UTC").timestamp() * 1000)
    rows = [f"{at + i * 300000},1,2,0.5,1,3,0,3,1,1,1,0" for i in range(count)]
    with zipfile.ZipFile(stream, "w") as target:
        target.writestr("data.csv", "\n".join(rows))
    raw = stream.getvalue()
    (tmp_path / "daily.zip").write_bytes(raw)
    manifest = {
        "files": [
            {
                "status": "VERIFIED",
                "kind": "trade",
                "symbol": "BTCUSDT",
                "date": "2022-04-01",
                "file": "daily.zip",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "source": "https://data.binance.vision/data/futures/um/daily/klines/"
                "BTCUSDT/5m/BTCUSDT-5m-2022-04-01.zip",
            }
        ]
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path, parse_klines(raw, "trade")


def test_recovery_fills_gaps_without_mutating_original_and_rejects_conflicts(tmp_path):
    path, daily = archive(tmp_path)
    base = daily.iloc[100:].copy()
    api = SupplementedData(Path("unused"), path, base_api=BaseData(base))
    result = api.load_klines("BTCUSDT", "5m", "2022-04-01T00:00Z", "2022-04-02T00:00Z")
    pd.testing.assert_frame_equal(result, daily)
    assert len(base) == 188
    api.base_api.frame.loc[100, "close"] = 1.5
    with pytest.raises(ValueError, match="conflict"):
        api.load_klines("BTCUSDT", "5m", "2022-04-01T00:00Z", "2022-04-02T00:00Z")


def test_recovery_rejects_tampered_and_incomplete_archives(tmp_path):
    path, daily = archive(tmp_path, count=287)
    with pytest.raises(ValueError, match="complete consecutive"):
        SupplementedData(tmp_path, path, base_api=BaseData(daily))
    (tmp_path / "daily.zip").write_bytes(b"modified")
    with pytest.raises(ValueError, match="checksum"):
        SupplementedData(tmp_path, path, base_api=BaseData(daily))


def test_recovery_restricts_input_window_and_base_directory(tmp_path):
    path, daily = archive(tmp_path)
    api = SupplementedData(tmp_path, path, base_api=BaseData(pd.DataFrame()))
    result = api.load_klines("BTCUSDT", "5m", "2022-04-01T01:00Z", "2022-04-01T02:00Z")
    assert len(result) == 12
    with pytest.raises(ValueError, match="cannot change"):
        api.load_klines(
            "BTCUSDT", "5m", "2022-04-01T01:00Z", "2022-04-01T02:00Z", store_dir=tmp_path / "other"
        )


def test_cli_requires_frozen_supplement_identity_before_running(tmp_path, monkeypatch):
    from validation_core.__main__ import main

    path, _ = archive(tmp_path)
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"changes": []}), encoding="utf-8")
    output = tmp_path / "output"
    monkeypatch.setattr(
        "sys.argv",
        [
            "validation_core",
            "run-generation",
            "--spec",
            str(spec),
            "--output",
            str(output),
            "--store-dir",
            str(tmp_path),
            "--recovery-manifest",
            str(path),
        ],
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2 and not output.exists()
