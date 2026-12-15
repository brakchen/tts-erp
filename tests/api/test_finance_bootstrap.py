from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from tts_erp_v2.accounts.pages import BUILTIN_ROLES, navigation_pages
from tts_erp_v2.api.v2.finance import coverage, require_finance


def test_finance_default_permissions():
    for name, (_, pages) in BUILTIN_ROLES.items():
        assert ("finance" in pages) == (name == "admin")
    assert all(page.page_id != "finance" for page in navigation_pages(None))


@pytest.mark.parametrize("pages", [None, set(), {"page:bi-cockpit"}, {"page:finance"}])
def test_finance_session(pages):
    user = None if pages is None else SimpleNamespace(pages=pages)
    request = Request({"type": "http", "access_grant": SimpleNamespace(user=user)})
    if pages == {"page:finance"}:
        require_finance(request)
    else:
        with pytest.raises(HTTPException) as exc:
            require_finance(request)
        assert exc.value.status_code == 403


def test_finance_coverage():
    assert coverage(0, 0, False) == "NO_SHOPS"
    assert coverage(2, 0, False) == "NO_ROWS"
    assert coverage(2, 1, False) == "PARTIAL"
    assert coverage(2, 2, True) == "PARTIAL"
    assert coverage(2, 2, False) == "OBSERVED"


def test_bootstrap_empty_database(db_engine, monkeypatch):
    from fastapi import Response
    from sqlalchemy.orm import Session

    from tts_erp_v2.api.v2 import finance

    request = Request({"type": "http", "query_string": b""})
    for shops, expected in [
        ([], "NO_SHOPS"),
        ([finance.Shop(shopPk="9223372036854775807", label="TEST_empty")], "NO_ROWS"),
    ]:
        with Session(db_engine) as session:
            if shops:
                monkeypatch.setattr(
                    finance, "visible_shops", lambda session, shops=shops: shops
                )
            else:
                assert isinstance(finance.visible_shops(session), list)
                session.rollback()
                monkeypatch.setattr(finance, "visible_shops", lambda session: [])
            response = Response()
            result = finance.bootstrap(request, response, session)
            assert result.coverage == expected
            assert result.currencies == []
            assert result.latestBillDay is None
            assert response.headers["cache-control"] == "private, no-store"
