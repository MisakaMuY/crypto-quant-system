"""Read-only daily supplements for historical research; never overwrite base data."""

import hashlib
import json
import re
from pathlib import Path

import pandas as pd

from data import parse, source


class SupplementedData:
    """Merge explicitly archived daily inputs, rejecting conflicting observations.

    This verifies archived bytes against a local recovery manifest. Verification
    against publisher checksums is performed when collecting that archive. Neither
    this manifest nor these inputs constitute a batch receipt or strategy admission.
    """

    def __init__(self, store_dir: Path, manifest_path: Path, *, base_api=None):
        if base_api is None:
            import data as base_api
        self.base_api = base_api
        self.store_dir = store_dir
        raw = manifest_path.read_bytes()
        self.manifest_sha256 = hashlib.sha256(raw).hexdigest()
        self.supplements = []
        for item in json.loads(raw)["files"]:
            if item["status"] != "VERIFIED" or item["kind"] not in {"trade", "mark"}:
                raise ValueError("Only verified trade/mark supplements are supported")
            symbol, day = item["symbol"], item["date"]
            if not re.fullmatch(r"[A-Z0-9]+USDT", symbol):
                raise ValueError("Invalid supplement symbol")
            at = pd.Timestamp(day, tz="UTC")
            expected_url = source.file_url(item["kind"], symbol, day, "5m").replace(
                "/monthly/", "/daily/"
            )
            if item["source"] != expected_url:
                raise ValueError("Unexpected daily source URL")
            path = manifest_path.parent / item["file"]
            if path.resolve().parent != manifest_path.parent.resolve():
                raise ValueError("Supplement must be in the manifest directory")
            payload = path.read_bytes()
            if hashlib.sha256(payload).hexdigest() != item["sha256"]:
                raise ValueError("Supplement checksum changed")
            frame = parse.parse_klines(payload, item["kind"])
            expected = pd.date_range(at, periods=288, freq="5min")
            if len(frame) != 288 or list(frame.open_time) != list(expected):
                raise ValueError("Daily supplement is not a complete consecutive UTC day")
            self.supplements.append((item["kind"], symbol, frame))

    def load_klines(self, symbol, interval, start, end, kind="trade", store_dir=None):
        if interval != "5m":
            raise ValueError("Recovery supports only 5m bars")
        if store_dir is not None and Path(store_dir).resolve() != self.store_dir.resolve():
            raise ValueError("Recovery base directory cannot change")
        first, last = pd.Timestamp(start), pd.Timestamp(end)
        if first.tzinfo is None or last.tzinfo is None:
            raise ValueError("Recovery timestamps require UTC offsets")
        frames = [
            self.base_api.load_klines(
                symbol, interval, start, end, kind=kind, store_dir=self.store_dir
            )
        ]
        for supplement_kind, supplement_symbol, frame in self.supplements:
            if (kind, symbol) == (supplement_kind, supplement_symbol):
                frames.append(frame[(frame.open_time >= first) & (frame.open_time < last)])
        frames = [frame for frame in frames if not frame.empty]
        if not frames:
            return pd.DataFrame()
        combined = pd.concat(frames, ignore_index=True)
        duplicate = combined[combined.duplicated("open_time", keep=False)]
        if (
            not duplicate.empty
            and duplicate.groupby("open_time").nunique(dropna=False).gt(1).any().any()
        ):
            raise ValueError("Base and supplement observations conflict")
        return combined.drop_duplicates("open_time").sort_values("open_time").reset_index(drop=True)

    def load_funding(self, symbol, start, end, store_dir=None):
        if store_dir is not None and Path(store_dir).resolve() != self.store_dir.resolve():
            raise ValueError("Recovery base directory cannot change")
        return self.base_api.load_funding(symbol, start, end, store_dir=self.store_dir)
