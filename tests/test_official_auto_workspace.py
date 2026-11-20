from app.pages.okx_toolkit import ToolkitPage


def test_official_entry_never_constructs_the_old_controller(qapp, monkeypatch):
    import app.pages.okx_trading as old

    def forbidden(**kwargs):
        raise AssertionError("Official entry reused legacy controller")

    monkeypatch.setattr(old, "OkxTradingPage", forbidden)
    page = ToolkitPage(start_auto=True)
    assert page.automation is None
    assert page.nav.currentRow() == 0
    page.mode.setCurrentIndex(1)
    page.nav.setCurrentRow(2)
    page.nav.setCurrentRow(0)
    assert page.automation is None
