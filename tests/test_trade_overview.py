from app.trade_overview import TradeOverview


def test_pause_reason_remains_visible_without_expanding_details(qapp):
    view = TradeOverview()
    view.update_view(
        {"pause_requested": True},
        active=True,
        balance="5000 USDT",
        pnl="0 USDT",
        resume="恢复未通过：存在尚未分类的账户资金流。下一步：核对资金流。",
    )
    assert view.state.text() == "开仓已暂停"
    assert "流水分类未完成" in view.reason.text()
    assert "下一步" in view.reason.toolTip()


def test_stale_snapshot_never_claims_running(qapp):
    view = TradeOverview()
    view.update_view(
        {"pause_requested": False}, active=False, balance="未读取", pnl="未读取", resume=""
    )
    assert "状态已过期" in view.state.text()


def test_models_use_short_names_and_keep_values_readable(qapp):
    view = TradeOverview()
    view.update_view(
        {
            "model_deployment": {"STR004_TREND_PULLBACK_5M_RESEARCH": {}},
            "investment": "100",
            "leverage": 3,
        },
        active=True,
        balance="100 USDT；长说明",
        pnl="0 USDT；费用未知",
        resume="",
    )
    assert view.models.text() == "策略：趋势回踩"
    assert view.values[0].text() == "100 USDT"
    assert "长说明" in view.values[0].toolTip()
