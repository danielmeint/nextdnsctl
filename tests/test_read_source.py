"""Undecodable remote bodies surface as SourceError, not UnicodeDecodeError."""

import requests

from nextdnsctl.sources import SourceError, read_source


class _Latin1Body:
    encoding = None
    status_code = 200

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=1):
        yield "a.com\n".encode("latin-1") + b"\xff"


def test_undecodable_body_raises_source_error(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Latin1Body())
    try:
        read_source("https://lists.test/blocked.txt")
    except SourceError as e:
        assert "https://lists.test/blocked.txt" in str(e)
    else:
        raise AssertionError("expected SourceError")
