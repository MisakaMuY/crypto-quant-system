import json

import ccxt
import pytest

from tests.test_demo_controller import intent
from tests.test_okx_demo_broker import engine


@pytest.mark.parametrize("failure", [False, True])
def test_deadline_is_durable_header_scoped_and_not_retried(tmp_path, monkeypatch, failure):
    controller, broker, client = engine(tmp_path, monkeypatch)
    original = client.headers
    create = client.create_order
    seen = []

    def submit(*args):
        seen.append(dict(client.headers))
        record = broker.history.find_event("entry-deadline:intent1")
        assert json.loads(record["evidence_json"]) == {"expTime": "10000"}
        assert "expTime" not in args[-1]
        if failure:
            raise ccxt.RequestTimeout("SECRET")
        return create(*args)

    client.create_order = submit
    assert controller.submit(intent(), 1000) == ("RECONCILE" if failure else "OPEN")
    assert seen == [{**original, "expTime": "10000"}]
    assert client.headers is original
    assert controller.submit(intent(), 1000) == "ALREADY_RECORDED_NO_RESUBMIT"
    assert len(seen) == 1
    if failure:
        assert broker.reconcile_order("intent1").known is False
    assert "SECRET" not in json.dumps(broker.history.events())


def test_existing_expiry_header_is_restored(tmp_path, monkeypatch):
    controller, broker, client = engine(tmp_path, monkeypatch)
    client.headers["expTime"] = "previous"
    original = client.headers
    assert controller.submit(intent(), 1000) == "OPEN"
    assert client.headers is original and client.headers["expTime"] == "previous"
