"""User-start activation follows full checks; never clears a circuit or a later stop."""

from execution.resume_diagnostics import resume_failure


def checked_start_activation(engine, store, owner, revision):
    try:
        engine.manual_resume("USER_EXPLICIT_APPLICATION_START", clear_circuit=False)
    except Exception as error:
        return resume_failure(error)
    if not store.activate_started_owner(owner, revision):
        return {"ok": False, "reason": "START_CANCELLED_BY_NEW_CONTROL_OR_OWNER"}
    return {"ok": True, "reason": "EXPLICIT_START_CHECKS_PASSED"}
