"""Shared lazy search pagination. Business writes stay in each job."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Page:
    items: list[dict[str, Any]]
    next_token: str | None


class Caller(Protocol):
    def fetch(self, token: str | None) -> Page: ...


@dataclass(frozen=True)
class SearchCaller:
    proxy_call: Callable[..., dict]
    endpoint: str
    field: str
    body: dict
    error: type[RuntimeError]

    def fetch(self, token: str | None) -> Page:
        body = dict(self.body)
        if token:
            body["next_page_token"] = token
        response = self.proxy_call("POST", self.endpoint, body=body)
        code = response.get("code", -1)
        if code != 0:
            raise self.error(
                f"upstream returned non-zero code={code} message={response.get('message')!r}"
            )
        data = response.get("data")
        if not isinstance(data, dict):
            raise self.error("invalid search response")
        items = data.get(self.field, [])
        next_token = data.get("next_page_token") or None
        if not isinstance(items, list) or (
            next_token is not None and not isinstance(next_token, str)
        ):
            raise self.error("invalid search page")
        return Page(items, next_token)


def walk(caller: Caller, error: type[RuntimeError]) -> Iterator[dict]:
    yield from walk_pages(caller.fetch, error, "upstream")


def walk_pages(
    fetch: Callable[[str | None], Page], error: type[RuntimeError], endpoint: str
) -> Iterator[dict]:
    seen: set[str] = set()
    token = None
    while True:
        page = fetch(token)
        yield from page.items
        token = page.next_token
        if not token:
            return
        if token in seen:
            raise error(
                f"{endpoint} pagination did not advance: next_page_token repeated (upstream loop); aborting the walk instead of running forever"
            )
        seen.add(token)
