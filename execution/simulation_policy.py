"""Persist the selected simulation circuit policy as an auditable session event."""

from uuid import uuid4

from execution.history import AuditEvent
from execution.runtime_store import exclusive_file
from validation_core.contracts import canonical


def record_policy(store, policy, stamp):
    with exclusive_file(store.path.with_suffix(".lock")):
        state, _ = store.history.snapshot()
        store.history.append(
            AuditEvent(
                uuid4().hex,
                state,
                "SIMULATION_CIRCUIT_POLICY",
                stamp,
                state,
                "LOSS_LIMITS_IGNORED_FOR_TEST"
                if policy.ignore_loss_limits
                else "NORMAL_CIRCUIT_LIMITS",
                "UNKNOWN",
                evidence_json=canonical({"simulation_policy": policy, "formal_admission": False}),
            )
        )
