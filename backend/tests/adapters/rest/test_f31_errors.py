"""F31 REST status codes for agent domain errors: client errors, never 500 for a domain error."""

import pytest

from papertrading.adapters.inbound.rest.errors import status_for


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("reasoning_too_long", 400),
        ("agent_limit", 400),
        ("invalid_request", 400),
        ("agent_not_found", 404),
        ("agent_not_paused", 409),
        ("agent_paused", 409),
        ("agent_stopped", 409),
        ("agents_limit", 409),
        ("live_limit", 409),
        ("some_new_domain_error", 400),
    ],
)
def test_each_agent_domain_error_has_its_status(code: str, status: int) -> None:
    assert status_for(code) == status
