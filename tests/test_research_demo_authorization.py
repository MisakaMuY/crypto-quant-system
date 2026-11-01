from dataclasses import replace
from decimal import Decimal as D

from execution.controller import DemoController
from execution.history import DemoHistory
from risk.okx_snapshot import build_okx_risk
from risk.pretrade import assess_pretrade
from tests.test_demo_controller import Broker, intent
from tests.test_live_risk_state import risk_inputs


def test_caller_research_boolean_does_not_self_authorize(tmp_path):
    broker = Broker()
    history = DemoHistory(tmp_path / "account.sqlite")
    controller = DemoController(history, broker, clock=lambda: 1000)
    controller.reconcile(1000)
    request = replace(intent().risk, strategy_admitted=False, research_demo_authorized=True)
    assert controller.submit(replace(intent(), risk=request), 1000) == "NO_ADMITTED_STRATEGY"
    assert broker.submissions == 0


def test_separate_trusted_research_permission_can_submit_without_faking_formal_admission(tmp_path):
    broker = Broker()
    history = DemoHistory(tmp_path / "account.sqlite")
    controller = DemoController(
        history, broker, clock=lambda: 1000, research_authorization=lambda _: True
    )
    controller.reconcile(1000)
    request = replace(intent().risk, strategy_admitted=False, research_demo_authorized=True)
    assert controller.submit(replace(intent(), risk=request), 1000) == "OPEN"
    assert broker.submissions == 1 and request.strategy_admitted is False


def test_research_permission_never_bypasses_demo_permissions_or_circuit(tmp_path):
    inputs = risk_inputs(tmp_path)
    inputs.update(admitted=False, research_authorized=True)
    request = build_okx_risk(**inputs)
    assert request.strategy_admitted is False and request.research_demo_authorized is True
    assert assess_pretrade(request).allowed
    assert assess_pretrade(replace(request, demo_verified=False)).reason == "DEMO_NOT_VERIFIED"
    assert (
        assess_pretrade(replace(request, daily_loss_fraction=D(".03"))).reason == "CIRCUIT_BREAKER"
    )
    assert not assess_pretrade(replace(request, withdrawal_permission=True)).allowed
