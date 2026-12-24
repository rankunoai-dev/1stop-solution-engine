"""Every endpoint must save its changes before it answers."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from src.modules.api import (
    routes_admin_audit,
    routes_admin_jobs,
    routes_admin_quarantine,
    routes_admin_spend,
    routes_admin_sync,
    routes_admin_users,
    routes_auth,
    routes_catalog,
    routes_chat,
    routes_tools,
)
from src.modules.api.deps import get_db_conn

_MODULES = (
    routes_admin_audit,
    routes_admin_jobs,
    routes_admin_quarantine,
    routes_admin_spend,
    routes_admin_sync,
    routes_admin_users,
    routes_auth,
    routes_catalog,
    routes_chat,
    routes_tools,
)


def _walk(dependant: Dependant) -> Iterator[Dependant]:
    for child in dependant.dependencies:
        yield child
        yield from _walk(child)


def test_db_connection_commits_before_the_response() -> None:
    """The default scope commits after the response, so a new login could get 401."""
    routers = {
        id(value): value
        for module in _MODULES
        for name, value in vars(module).items()
        if name.startswith("router")
    }
    checked = 0
    for router in routers.values():
        for route in router.routes:
            assert isinstance(route, APIRoute)
            for dep in _walk(route.dependant):
                if dep.call is get_db_conn:
                    checked += 1
                    assert dep.scope == "function", f"{route.path} commits after answering"
    assert checked > 20
