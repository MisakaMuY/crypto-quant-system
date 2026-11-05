"""One public-only virtual account, per-contract execution journals, shared risk.

Per-contract cash starts at zero: it is a delta ledger, never another funded
account. Root cash + all deltas is authoritative. Kernel service/portfolio locks
serialize decisions and recovery; SQLite commits retain fills across a crash.
"""

from contextlib import contextmanager
from decimal import Decimal

from execution.paper import PaperEngine, single_paper_feedback
from execution.runtime_store import RuntimeStore, exclusive_file
from risk.circuit import CircuitLedger
from risk.paper_portfolio import allocate, occupied_budgets
from validation_core.contracts import digest

ZERO = Decimal(0)


class ContractEngine(PaperEngine):
    def __init__(self, portfolio, store, *, legacy=False):
        self.portfolio = portfolio
        super().__init__(
            portfolio.client,
            portfolio.scanner,
            store,
            portfolio.investment,
            portfolio.leverage,
            initial_equity=Decimal(1000) if legacy else ZERO,
            ignore_simulation_circuit=portfolio.simulation_policy.ignore_loss_limits,
        )

    def circuit_snapshot(self):
        return self.portfolio.circuit_snapshot()

    def risk_capital(self):
        snapshot = self.portfolio.account(marked=True)
        allocation = allocate(
            total=self.portfolio.investment,
            equity=snapshot["equity"],
            cash=snapshot["cash"],
            positions=snapshot["positions"],
            max_positions=self.portfolio.max_positions,
            symbol=self._entry_symbol,
        )
        if allocation.investment <= 0 or allocation.entry_risk_cap <= 0:
            raise ValueError("PORTFOLIO_CAPACITY_OR_BUDGET_EXHAUSTED")
        return (
            snapshot["equity"],
            allocation.investment,
            allocation.investment,
            allocation.occupied_stop_risk,
            allocation.entry_risk_cap,
        )

    def prepare_risk(self, plan, instrument):
        self._entry_symbol = instrument["instId"].replace("-USDT-SWAP", "/USDT:USDT")
        return super().prepare_risk(plan, instrument)

    def _research_permit(self, intent):
        control = self.portfolio.store.snapshot()
        return not (
            control and (control["pause_requested"] or control["stop_requested"])
        ) and super()._research_permit(intent)

    def _risk_permit(self, intent):
        result = super()._risk_permit(intent)
        account = self.portfolio.account(marked=True)
        allocation = allocate(
            total=self.portfolio.investment,
            equity=account["equity"],
            cash=account["cash"],
            positions=account["positions"],
            max_positions=self.portfolio.max_positions,
            symbol=intent.symbol,
        )
        # A fresh global snapshot can only reduce authorization, never grant
        # more than the intent that was already journalled by the controller.
        from risk.pretrade import assess_pretrade

        decision = assess_pretrade(result, simulation_policy=self.simulation_policy)
        if (
            not decision.allowed
            or allocation.investment < result.available_margin
            or allocation.entry_risk_cap < decision.estimated_loss
            or allocation.occupied_stop_risk > result.occupied_stop_risk
            or self.simulation_policy.blocks(self.portfolio.circuit_snapshot())
        ):
            raise ValueError("PORTFOLIO_RESERVATION_CHANGED")
        return result


class PaperPortfolio:
    def __init__(
        self,
        client,
        scanner,
        store,
        investment,
        leverage,
        max_positions=5,
        *,
        ignore_simulation_circuit=False,
    ):
        if type(max_positions) is not int or not 1 <= max_positions <= 5:
            raise ValueError("Portfolio position limit must be 1..5")
        self.client, self.scanner, self.store = client, scanner, store
        self.clock = scanner.clock
        self.investment, self.leverage, self.max_positions = investment, leverage, max_positions
        self.engines = {}
        from risk.simulation_circuit import SimulationCircuitPolicy

        self.simulation_policy = SimulationCircuitPolicy("LOCAL_PAPER", ignore_simulation_circuit)
        self.circuit = CircuitLedger(store.path)
        self.legacy = ContractEngine(self, store, legacy=True)
        for path in sorted((store.path.parent / "contracts").glob("*/history.sqlite3")):
            child = RuntimeStore(path)
            symbol = child.cached("portfolio-symbol")["symbol"]
            self.engines[symbol] = ContractEngine(self, child)
        self.last_manage = 0
        self._managing = False
        self._in_work = False
        self.last_trigger_check = 0

    @contextmanager
    def _work(self):
        with exclusive_file(self.store.path.with_suffix(".portfolio.lock")):
            self._in_work = True
            try:
                yield
            finally:
                self._in_work = False

    def engine(self, symbol):
        if symbol not in self.engines:
            path = self.store.path.parent / "contracts" / digest(symbol)[:24] / "history.sqlite3"
            child = RuntimeStore(path)
            child.cache("portfolio-symbol", {"symbol": symbol})
            track = self.store.cached("research-track")
            if track:
                child.rolling_cache("research-track", track)
            self.engines[symbol] = ContractEngine(self, child)
        return self.engines[symbol]

    def all_engines(self):
        return [self.legacy, *self.engines.values()]

    def account(self, *, marked=False):
        cash, equity = ZERO, ZERO
        positions, closed = [], []
        for engine in self.all_engines():
            account = engine.broker.account()
            cash += Decimal(account["cash"])
            closed.extend(engine.broker.closed())
            position = account["position"]
            if position:
                positions.append(position)
                if marked:
                    _, mark = engine.broker.quote(position["symbol"])
                    direction = Decimal(1) if position["side"] == "LONG" else Decimal(-1)
                    qty, contract = (
                        Decimal(position["quantity"]),
                        Decimal(position["contract_size"]),
                    )
                    equity += direction * (mark - Decimal(position["entry_price"])) * qty * contract
                    equity -= mark * qty * contract * Decimal(position["fee_rate"])
                    equity -= (
                        qty
                        * Decimal(position["funding_reserve_per_contract"])
                        * Decimal(max(0, self.clock() - position["opened_at_ms"]))
                        / position["holding_ms"]
                    )
        return {
            "cash": cash,
            "equity": cash + equity,
            "positions": sorted(positions, key=lambda p: p["symbol"]),
            "closed": sorted(closed, key=lambda p: (p["closed_at_ms"], p["entry_client_id"])),
        }

    def circuit_snapshot(self):
        account = self.account(marked=True)
        now = self.clock()
        day = now // 86_400_000 * 86_400_000
        net = sum(
            (Decimal(p["modeled_net_pnl"]) for p in account["closed"] if p["closed_at_ms"] >= day),
            ZERO,
        )
        return self.circuit.observe(
            now,
            max(Decimal(".00000001"), account["equity"]),
            verified_day_equity=account["cash"] - net if not account["positions"] else None,
            completed_trades=tuple(
                (p["entry_client_id"], p["closed_at_ms"], Decimal(p["modeled_net_pnl"]))
                for p in account["closed"]
            ),
        )

    def manage(self):
        if self._managing:
            return
        self._managing = True
        try:
            self._manage_all()
        finally:
            self._managing = False

    def _manage_all(self):
        errors = []
        for engine in self.all_engines():
            if engine.broker.account()["position"] or engine.store.history.snapshot()[0] not in {
                "READY",
                "DISABLED",
            }:
                try:
                    engine.manage()
                except Exception as error:
                    errors.append(type(error).__name__)
        self.last_manage = self.clock()
        if errors:
            raise ValueError("Portfolio management incomplete: " + ",".join(errors))

    def progress(self, _progress=None):
        if not self._in_work and not self._managing and self.clock() - self.last_manage >= 5000:
            self.tick(new_entries=True)

    def _check_armed(self):
        if self.clock() - self.last_trigger_check < 5000:
            return
        self.last_trigger_check = self.clock()
        control = self.store.snapshot()
        if control and (control["pause_requested"] or control["stop_requested"]):
            return
        if len(self.account()["positions"]) >= self.max_positions or self.simulation_policy.blocks(
            self.circuit_snapshot()
        ):
            return
        for engine in self.engines.values():
            if engine.broker.account()["position"]:
                continue
            plans = (engine.store.cached("live-armed") or {}).get("plans", {})
            if any(p["state"] == "ARMED" for p in plans.values()):
                engine.tick(new_entries=True)

    def cycle(self, scan, publish=lambda: None):
        with self._work():
            self.manage()
            for row in scan["rows"]:
                publish()
                if self.clock() - self.last_manage >= 5000:
                    self.manage()
                self._check_armed()
                control = self.store.snapshot()
                if control and (control["pause_requested"] or control["stop_requested"]):
                    break
                account = self.account()
                if self.simulation_policy.blocks(self.circuit_snapshot()):
                    break
                if len(account["positions"]) >= self.max_positions:
                    row.update(reason="PORTFOLIO_POSITION_LIMIT", decision="NO_TRADE")
                    continue
                if any(p["symbol"] == row["symbol"] for p in account["positions"]):
                    row.update(reason="ALREADY_HOLDING_CONTRACT", decision="NO_TRADE")
                    continue
                self.engine(row["symbol"]).cycle({**scan, "rows": [row]}, publish=publish)
        return "PORTFOLIO_RUNNING"

    def tick(self, *, new_entries=True):
        with self._work():
            self.manage()
            # Pending conditional plans do not pre-reserve cash. Their triggered
            # submissions must pass the same fresh shared risk/capital gate.
            if new_entries and not self.simulation_policy.blocks(self.circuit_snapshot()):
                self._check_armed()
        return "PORTFOLIO_RUNNING"

    def manual_resume(self, note):
        with exclusive_file(self.store.path.with_suffix(".portfolio.lock")):
            if self.account()["positions"]:
                raise ValueError("Paper portfolio still has exposure")
            state = self.circuit_snapshot()
            if self.simulation_policy.ignore_loss_limits:
                if state.daily_loss_fraction is None:
                    raise ValueError("Fresh verified daily baseline required")
                self.legacy.record(
                    "SIMULATION_CIRCUIT_TEST_RESUME",
                    "LOSS_LIMITS_IGNORED_FOR_TEST",
                    evidence={"simulation_policy": self.simulation_policy},
                )
            else:
                self.circuit.manual_resume(
                    self.clock(), confirmed_flat=True, data_complete=True, note=note
                )
        return "PORTFOLIO_READY"

    def summary(self):
        account = self.account()
        capital, risk = occupied_budgets(account["positions"])
        return {
            "virtual_cash": str(account["cash"]),
            "virtual_initial_equity": self.legacy.broker.account()["initial_equity"],
            "virtual_positions": account["positions"],
            "virtual_position": None,
            "position_count": len(account["positions"]),
            "max_positions": self.max_positions,
            "occupied_capital": str(capital),
            "occupied_stop_risk": str(risk),
            "total_investment": str(self.investment),
            "local_closed_positions": len(account["closed"]),
            "controller_state": "PORTFOLIO_RUNNING",
        }


def portfolio_feedback(store):
    reports = [single_paper_feedback(store)]
    for path in sorted((store.path.parent / "contracts").glob("*/history.sqlite3")):
        reports.append(single_paper_feedback(RuntimeStore(path)))
    settlements = [s for r in reports for s in r["local_settlements"]]
    return {
        "kind": "LOCAL_PAPER_PORTFOLIO_FEEDBACK_V1",
        "simulation_circuit_test_only": any(
            r.get("simulation_circuit_test_only") is True for r in reports
        ),
        "venue": "LOCAL_PAPER",
        "formal_admission": False,
        "historical_validation_result": False,
        "actual_exchange_net_pnl": None,
        "local_closed_positions": len(settlements),
        "modeled_net_pnl": str(sum((Decimal(s["modeled_net_pnl"]) for s in settlements), ZERO)),
        "local_settlements": settlements,
        "contract_reports": reports,
    }
