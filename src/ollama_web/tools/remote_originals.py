"""Turn authorization and session storage for remote originals."""

from __future__ import annotations

import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from ..config import settings
from ..sessions import ChatFile, SessionStore
from .helper.safe_http import SavedURL, UnsafeURL, fetch_public_bytes, normalize_http_url

_USER_URL = re.compile(r"https?://[^\s<>\"\x60]+", re.IGNORECASE)
_NAME_CONTROL = re.compile(r"[\x00-\x1f\x7f/\\]")


@dataclass
class RemoteOriginals:
    store: SessionStore
    session_id: str
    user_messages: Iterable[str] = ()
    _authorized: set[str] = field(default_factory=set, init=False)

    def __post_init__(self) -> None:
        urls = (
            url
            for content in self.user_messages
            for match in _USER_URL.finditer(content)
            for url in (match.group(), match.group().rstrip(".,);]。）、」』"))
        )
        self.allow_search_results(urls)

    def allow_search_results(self, urls: Iterable[str]) -> None:
        for url in urls:
            try:
                self._authorized.add(str(normalize_http_url(url)))
            except UnsafeURL:
                continue

    def find(self, url: str) -> ChatFile | None:
        return self.store.find_url_file(self.session_id, str(normalize_http_url(url)))

    def acquire(self, url: str, *, source: str = "url") -> tuple[ChatFile, bool]:
        """Return the original and whether another call had already saved it."""
        normalized = str(normalize_http_url(url))
        if saved := self.store.find_url_file(self.session_id, normalized):
            return saved, True
        if source == "url" and normalized not in self._authorized:
            raise ValueError("Use a URL from a user message or this turn's web_search results")

        owner = object()
        session = self.store.get(self.session_id)
        if session is None:
            raise ValueError("Session is unavailable")
        deadline = time.monotonic() + settings.scrape_timeout
        while not self.store.reserve_url_import(
            self.session_id, owner, session.get("_file_epoch", ""),
        ):
            if time.monotonic() >= deadline:
                raise ValueError("Another remote import is still in progress")
            time.sleep(0.05)
        try:
            if saved := self.store.find_url_file(self.session_id, normalized):
                return saved, True
            data: bytes | None
            try:
                data, final_url, _ = fetch_public_bytes(
                    url, timeout=max(0.001, deadline - time.monotonic()),
                    already_saved=lambda hop: self.find(hop) is not None,
                )
            except SavedURL as cached:
                data, final_url = None, cached.url
            final = normalize_http_url(final_url)
            path = final.path
            name = _NAME_CONTROL.sub("_", PurePosixPath(path).name)[:180] or "remote-file"
            saved = self.store.save_url_file(
                self.session_id, owner, name, data, source, (normalized, str(final)),
            )
            return saved, data is None
        finally:
            self.store.release_url_import(self.session_id, owner)
