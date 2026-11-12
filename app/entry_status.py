"""Read-only entry permission wording; never changes execution or signals."""


def entry_permission_text(snapshot: dict, *, active: bool, reasons: dict[str, str]) -> str:
    if not active:
        return "开仓许可待核对（服务未运行或状态更新已中断）"
    if snapshot.get("stop_requested"):
        return "正在停止运行，不再开新仓；已有仓位继续按原规则处理"
    if snapshot.get("pause_requested") is True:
        return "新开仓已暂停；核对后可通过“人工复核后恢复”申请恢复"
    if (snapshot.get("circuit") or {}).get("latched") and snapshot.get(
        "ignore_simulation_circuit"
    ) is not True:
        return "已触发熔断，新开仓暂停"
    # Controls update immediately; a full scan may still carry the old pause reason.
    blockers = [
        r
        for r in snapshot.get("blockers", [])
        if (r != "USER_PAUSED_NEW_ENTRIES" or snapshot.get("pause_requested") is not False)
        and (r != "CIRCUIT_BREAKER" or snapshot.get("ignore_simulation_circuit") is not True)
    ]
    if blockers:
        return "暂不能新开仓：" + "；".join(reasons.get(r, "条件待核对") for r in blockers)
    if snapshot.get("pause_requested") is not False:
        return "开仓许可待核对（尚未取得明确的暂停状态）"
    if snapshot.get("execution_enabled") is not True:
        return "仅观察行情，自动执行尚未就绪"
    if snapshot.get("controller_state") not in {"READY", "PORTFOLIO_RUNNING"}:
        return "正在核对或管理执行状态，暂不开新仓"
    if snapshot.get("status") not in {
        "SCANNING",
        "OBSERVING_NO_ORDERS",
        "RESEARCH_DEMO_RUNNING",
        "LOCAL_PAPER_SCANNING",
        "LOCAL_PAPER_RUNNING",
        "LOCAL_PAPER_MANAGING",
    }:
        return "行情或运行状态待核对，暂不开新仓"
    return "已允许新开仓，等待合格信号；每笔仍须通过风控检查"
