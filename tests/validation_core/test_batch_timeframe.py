from tests.validation_core.test_generation import specification
from tests.validation_core.test_local_data import MemoryData
from validation_core.generation import request
from validation_core.local_data import TimeframeCaseRequest
from validation_strategies.false_break import PARAMETERS


def test_batch_false_break_requests_real_fifteen_minute_inputs():
    spec = specification(MemoryData())
    job = dict(
        spec["jobs"][0], strategy="STR017_FALSE_BREAK_15M_RESEARCH", parameters=dict(PARAMETERS)
    )
    case = request(spec, job)
    assert isinstance(case, TimeframeCaseRequest)
    assert case.interval_ms == 900_000
