import pytest
from django_scopes import scopes_disabled


# pretix models are scoped by organizer; tests and fixtures build objects outside any request.
# ONE autouse fixture, set up before every other function-scoped fixture and torn down after them.
# (A pytest_fixture_setup hookwrapper also entering scopes_disabled() used to interleave with this
# one: the wrapper's exit restored "scopes on" after this fixture's setup, so the FIRST test in a
# run ran with scopes enabled and failed, and later tests passed only on state leaked by an
# earlier teardown. Found by the first CI run, 2026-10-10.)
@pytest.fixture(autouse=True)
def no_scopes():
    with scopes_disabled():
        yield


