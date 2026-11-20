from risk.signal_reward import cost_observation_allowed


def test_only_explicit_simulation_cost_gate_is_observational():
    policy = {"enabled": True, "venues": ["OKX_DEMO"]}
    gate = "FROZEN_TARGET_BELOW_COST_RESERVE"
    assert cost_observation_allowed(gate, "OKX_DEMO", policy)
    for venue in ("LIVE", "OKX_LIVE", "LOCAL_PAPER"):
        assert not cost_observation_allowed(gate, venue, policy)
    assert not cost_observation_allowed(gate, "OKX_DEMO", {})
    for reason in (
        "FROZEN_TARGET_RISK_RATIO_NOT_MET",
        "FUNDING_SNAPSHOT_UNKNOWN",
        "STOP_BEYOND_LIQUIDATION",
    ):
        assert not cost_observation_allowed(reason, "OKX_DEMO", policy)
