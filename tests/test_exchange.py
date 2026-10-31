"""欧易只读连通检查：用假的客户端，不联网；这里出现的"密钥"都是假的占位字符串。"""

import pytest

import exchange.__main__ as cli
from exchange import okx

FAKE = {"OKX_API_KEY": "fake-key-1234567890", "OKX_API_SECRET": "fake-secret-abcdef",
        "OKX_API_PASSPHRASE": "fake-pass-xyz"}  # fmt: skip


class FakeClient:
    def __init__(self, perm="read_only,trade", fail_private=False):
        self.perm, self.fail_private = perm, fail_private

    def fetch_time(self):
        return 1_761_843_600_000

    def iso8601(self, ms):
        return "2025-10-30T17:00:00.000Z"

    def fetch_ticker(self, symbol):
        assert symbol == "BTC/USDT:USDT"
        return {"last": 77323.8}

    def privateGetAccountConfig(self):  # noqa: N802 — ccxt 的方法名
        if self.fail_private:
            raise RuntimeError("50113 Invalid Sign")
        return {"data": [{"perm": self.perm, "acctLv": "2", "posMode": "net_mode"}]}

    def fetch_balance(self):
        return {"USDT": {"total": 5000.0, "free": 5000.0}}


def test_env_parsing_and_demo_default(tmp_path, monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    path = tmp_path / ".env"
    path.write_text('# 注释\nOKX_API_KEY="abc"\nLIVE_TRADING=false\n\nBAD LINE\n', encoding="utf-8")
    env = okx.load_env(path)
    assert env == {"OKX_API_KEY": "abc", "LIVE_TRADING": "false"}
    assert not okx.live_trading(env)
    assert okx.live_trading({"LIVE_TRADING": "TRUE "})  # 大小写和空格不影响
    assert not okx.live_trading({"LIVE_TRADING": "yes"})  # 只认 true
    assert okx.load_env(tmp_path / "missing") == {}


def test_client_is_demo_unless_live_flag(monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    demo = okx.make_client({**FAKE, "OKX_PROXY": "http://127.0.0.1:1"})
    assert demo.headers.get("x-simulated-trading") == "1"
    assert demo.httpsProxy == "http://127.0.0.1:1" and demo.apiKey == FAKE["OKX_API_KEY"]
    live = okx.make_client({**FAKE, "LIVE_TRADING": "true", "OKX_PROXY": "http://127.0.0.1:1"})
    assert "x-simulated-trading" not in (live.headers or {})


def test_full_check_reports_permissions_and_balance_without_secrets():
    report = okx.check(FakeClient(), FAKE)
    text = "\n".join(report.lines + report.problems)
    assert report.ok and report.demo
    assert "77323.8" in text and "read_only、trade" in text and "5000.0" in text
    for secret in FAKE.values():
        assert secret not in text  # 只显示前 4 位
    assert "fake…（共 19 位）" in text


@pytest.mark.parametrize(
    ("client", "fragment"),
    [
        (FakeClient(perm="read_only,trade,withdraw"), "提币权限"),
        (FakeClient(perm="read_only"), "没有交易权限"),
        (FakeClient(fail_private=True), "私有接口失败"),
    ],
)
def test_check_flags_red_line_and_key_problems(client, fragment):
    report = okx.check(client, FAKE)
    assert not report.ok and any(fragment in p for p in report.problems)


def test_missing_keys_still_checks_public_api():
    report = okx.check(FakeClient(), {})
    assert any("77323.8" in line for line in report.lines)
    assert any("还没有填 API Key" in p for p in report.problems)


def test_cli_prints_demo_mode_and_never_the_secret(monkeypatch, capsys):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    monkeypatch.setattr(okx, "load_env", lambda: dict(FAKE))
    monkeypatch.setattr(okx, "make_client", lambda env: FakeClient())
    assert cli.main(["check"]) == 0
    out = capsys.readouterr().out
    assert "模拟盘" in out and "连接正常" in out
    assert all(secret not in out for secret in FAKE.values())


GOOD_SHAPE = {"OKX_API_KEY": "0a1b2c3d-1111-2222-3333-444455556666",
              "OKX_API_SECRET": "ABCDEF0123456789ABCDEF0123456789",
              "OKX_API_PASSPHRASE": "Fake-pass-1"}  # fmt: skip


def test_shape_report_flags_copy_mistakes_without_showing_values():
    good = okx.shape_report(GOOD_SHAPE)
    assert all(line.startswith("✓") for line in good)
    bad = okx.shape_report({"OKX_API_KEY": "0a1b 2c3d", "OKX_API_SECRET": "ＡＢＣ",
                            "OKX_API_PASSPHRASE": ""})  # fmt: skip
    text = "\n".join(bad)
    assert "中间有空格" in text and "全角" in text and "没有填" in text
    assert "0a1b" not in text and "ＡＢＣ" not in text


def test_environment_report_tells_demo_from_live_keys(monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)

    class Client:
        def __init__(self, demo, works_on):
            self.demo, self.works_on = demo, works_on

        def privateGetAccountConfig(self):  # noqa: N802
            if self.demo != self.works_on:
                raise RuntimeError('okx {"msg":"Invalid OK-ACCESS-KEY","code":"50111"}')
            return {"data": [{"perm": "read_only,trade"}]}

    live_key = okx.environment_report(
        {**GOOD_SHAPE, "LIVE_TRADING": "true"}, lambda env, demo: Client(demo, False)
    )
    assert live_key[0].startswith("✕ 【模拟盘】") and "50111" in live_key[0]
    assert live_key[1].startswith("✓ 这把 Key 在【实盘】可用")
    demo_key = okx.environment_report(GOOD_SHAPE, lambda env, demo: Client(demo, True))
    assert demo_key[0].startswith("✓ 这把 Key 在【模拟盘】可用")


def test_diagnose_cli_never_prints_values(monkeypatch, capsys):
    monkeypatch.setattr(okx, "load_env", lambda: dict(GOOD_SHAPE))
    monkeypatch.setattr(okx, "environment_report", lambda env: ["✓ 这把 Key 在【模拟盘】可用"])
    assert cli.main(["diagnose"]) == 0
    out = capsys.readouterr().out
    assert all(value not in out for value in GOOD_SHAPE.values())


def test_cli_shouts_when_live(monkeypatch, capsys):
    monkeypatch.setattr(okx, "load_env", lambda: {**FAKE, "LIVE_TRADING": "true"})
    monkeypatch.setattr(okx, "make_client", lambda env: FakeClient())
    cli.main(["check"])
    assert "实盘" in capsys.readouterr().out


@pytest.mark.parametrize("stage", ["public", "private", "balance"])
def test_exception_messages_never_echo_credentials(stage):
    class LeakyClient(FakeClient):
        def fail(self):
            raise RuntimeError(" ".join(FAKE.values()))

        def fetch_time(self):
            return self.fail() if stage == "public" else super().fetch_time()

        def privateGetAccountConfig(self):
            return self.fail() if stage == "private" else super().privateGetAccountConfig()

        def fetch_balance(self):
            return self.fail() if stage == "balance" else super().fetch_balance()

    report = okx.check(LeakyClient(), FAKE)
    output = "\n".join(report.lines + report.problems)
    assert not report.ok and all(value not in output for value in FAKE.values())


def test_diagnose_default_does_not_probe_live(monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    probes = []

    def factory(env, demo):
        probes.append(demo)
        return FakeClient()

    okx.environment_report(GOOD_SHAPE, factory)
    assert probes == [True]


def test_diagnose_live_requires_explicit_flag_and_prints_warning(monkeypatch, capsys):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    probes = []

    def factory(env, demo):
        probes.append(demo)
        return FakeClient()

    env = {**GOOD_SHAPE, "LIVE_TRADING": "true"}
    monkeypatch.setattr(okx, "load_env", lambda: env)
    okx_report = okx.environment_report
    monkeypatch.setattr(okx, "environment_report", lambda current: okx_report(current, factory))
    assert cli.main(["diagnose"]) == 0
    assert probes == [True, False]
    assert "LIVE_TRADING=true" in capsys.readouterr().out


def test_client_initialization_error_does_not_print_exception_text(monkeypatch, capsys):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    monkeypatch.setattr(okx, "load_env", lambda: dict(FAKE))

    def broken_client(env):
        raise RuntimeError(" ".join(env.values()))

    monkeypatch.setattr(okx, "make_client", broken_client)
    assert cli.main(["check"]) == 1
    output = capsys.readouterr().out
    assert "无法初始化" in output and all(value not in output for value in FAKE.values())
