import pytest
from django_scopes import scopes_disabled


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    # pretix models are scoped by organizer; fixtures build objects outside any request.
    with scopes_disabled():
        yield


@pytest.fixture(autouse=True)
def no_scopes():
    with scopes_disabled():
        yield


