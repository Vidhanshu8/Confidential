"""The app is private: search engines are told not to index it or follow its links."""
from fastapi.testclient import TestClient

from app import main


def test_every_response_is_noindex_nofollow_and_robots_txt_disallows_all():
    c = TestClient(main.app)
    for path in ("/api/health", "/api/does-not-exist", "/robots.txt"):
        assert c.get(path).headers["x-robots-tag"] == "noindex, nofollow"
    r = c.get("/robots.txt")
    assert r.status_code == 200 and "Disallow: /" in r.text and "User-agent: *" in r.text
