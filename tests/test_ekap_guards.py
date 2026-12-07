"""Hard-stop guards inside EkapClient: BLOCKED marker before every request, shared daily budget (offline, mocked transport)."""
from datetime import datetime, timezone

import pytest
from pathlib import Path

from ihale import config, ekap, pipeline


class Sess:
    def __init__(self):
        self.headers = {}
        self.calls = 0

    def request(self, method, url, data=None, timeout=None, **_):
        self.calls += 1
        return ekap._Response(200, {"Content-Type": "text/html"}, b"<html></html>")


class NoWait(ekap.RateLimiter):
    def wait(self):  # the gap is tested in test_ratelimit.py
        pass


def client(sess=None, **kw):
    limiter = NoWait(config.data_dir() / "ekap-last-request.txt")
    return ekap.EkapClient(limiter=limiter, session=sess or Sess(), **kw)


def test_marker_present_sends_nothing():
    pipeline.write_blocked_marker("test")
    sess = Sess()
    c = client(sess)
    with pytest.raises(ekap.BlockedError):
        c._request("GET")
    with pytest.raises(ekap.BlockedError):
        c.load_form()
    assert sess.calls == 0 and c.requests_made == 0
    assert c.budget.used() == 0          # a refused request costs no budget


def test_marker_checked_before_every_request_not_just_the_first():
    sess = Sess()
    c = client(sess)
    c._request("GET")
    assert sess.calls == 1
    pipeline.write_blocked_marker("appeared mid-run")
    with pytest.raises(ekap.BlockedError):
        c._request("GET")
    assert sess.calls == 1


def test_daily_budget_boundary_200_allowed_201st_refused():
    sess = Sess()
    c = client(sess, max_requests=1000)
    for _ in range(200):
        c._request("GET")
    assert sess.calls == 200
    with pytest.raises(ekap.RequestBudgetExceeded):
        c._request("GET")
    assert sess.calls == 200 and c.budget.used() == 200


def test_two_clients_share_the_daily_budget():
    s1, s2 = Sess(), Sess()
    a, b = client(s1, max_requests=1000), client(s2, max_requests=1000)
    for _ in range(150):
        a._request("GET")
    for _ in range(50):
        b._request("GET")
    with pytest.raises(ekap.RequestBudgetExceeded):
        a._request("GET")
    with pytest.raises(ekap.RequestBudgetExceeded):
        b._request("GET")
    assert s1.calls + s2.calls == 200
    # a fresh client in a "new process" does not reset the day
    with pytest.raises(ekap.RequestBudgetExceeded):
        client(Sess(), max_requests=1000)._request("GET")


def test_per_run_cap_still_applies_and_costs_no_daily_budget():
    c = client(max_requests=2)
    c._request("GET"); c._request("GET")
    with pytest.raises(ekap.RequestBudgetExceeded):
        c._request("GET")
    assert c.budget.used() == 2


def test_budget_resets_on_next_utc_day_and_limit_is_constructor_only(monkeypatch):
    now = [datetime(2026, 11, 21, 23, 59, tzinfo=timezone.utc)]
    d = ekap.DailyBudget(config.data_dir(), 2, now=lambda: now[0])
    d.reserve(); d.reserve()
    with pytest.raises(ekap.RequestBudgetExceeded):
        d.reserve()
    now[0] = datetime(2026, 11, 22, 0, 1, tzinfo=timezone.utc)
    assert d.reserve() == 1
    monkeypatch.setenv("IHALE_DAILY_LIMIT", "1000")      # no env var can raise it
    assert client().budget.limit == 200
    assert client(daily_limit=5).budget.limit == 5


# ---------------------------------------------------------------- block evidence (logs/blocked-responses)
import json as _json
from datetime import date


class BlockSess:
    def __init__(self, status=200, body=b"<html>Giri\xc5\x9f Yap</html>", ctype="text/html; charset=utf-8"):
        self.headers = {}
        self.resp = (status, body, ctype)

    def request(self, method, url, data=None, timeout=None, **_):
        return ekap._Response(self.resp[0], {"Content-Type": self.resp[2]}, self.resp[1])


def test_blocked_response_is_saved_with_sidecar_and_still_raises(data_dir):
    c = client(BlockSess())
    with pytest.raises(ekap.BlockedError):
        c.load_form()
    out = data_dir / "logs" / "blocked-responses"
    bodies = list(out.glob("*.html"))
    sidecars = list(out.glob("*.json"))
    assert len(bodies) == 1 and len(sidecars) == 1
    assert bodies[0].read_bytes() == "<html>Giriş Yap</html>".encode("utf-8")
    meta = _json.loads(sidecars[0].read_text(encoding="utf-8"))
    assert meta["status"] == 200 and meta["type"] is None and meta["body_file"] == bodies[0].name
    assert "login wall" in meta["reason"]


def test_http_403_saved_as_bin_when_not_text(data_dir):
    c = client(BlockSess(403, b"\x00\x01nope", "application/octet-stream"))
    with pytest.raises(ekap.BlockedError):
        c._classify(c._request("GET"), "mal", date(2026, 10, 20))
    f = list((data_dir / "logs" / "blocked-responses").glob("*-mal-2026-10-20.bin"))
    assert len(f) == 1


def test_evidence_failure_never_masks_the_stop(data_dir, monkeypatch):
    def boom(self, *a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(ekap.Path, "mkdir", boom)
    c = client(BlockSess(429, b"x"))
    with pytest.raises(ekap.BlockedError):
        c._classify(ekap._Response(429, {}, b"x"))
    assert ekap.save_blocked_response(data_dir, status=1, content_type="", body=b"", url="", type_=None, day=None,
                                      reason="r") is None


# ---------------------------------------------------------------- unexpected-response evidence (logs/ekap-unexpected-*)
def test_unexpected_form_page_is_saved_with_headers_and_still_raises(data_dir):
    body = "<html><body>Yeni tasarım, beklenen alanlar yok</body></html>".encode("utf-8")
    c = client(BlockSess(200, body))
    with pytest.raises(ekap.UnexpectedResponseError):
        c.load_form()
    logs = data_dir / "logs"
    bodies = list(logs.glob("ekap-unexpected-*.html"))
    heads = list(logs.glob("ekap-unexpected-*.headers.txt"))
    assert len(bodies) == 1 and len(heads) == 1 and bodies[0].read_bytes() == body
    meta = heads[0].read_text(encoding="utf-8")
    assert "form page missing expected controls" in meta and "status: 200" in meta and "Content-Type: text/html" in meta
    assert not list((logs / "blocked-responses").glob("*")) if (logs / "blocked-responses").exists() else True


def test_unexpected_evidence_failure_never_masks_the_error(data_dir, monkeypatch):
    def boom(self, *a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(ekap.Path, "mkdir", boom)
    c = client(BlockSess(200, b"<html>bos</html>"))
    with pytest.raises(ekap.UnexpectedResponseError):
        c._classify(ekap._Response(200, {"Content-Type": "text/html"}, b"<html>bos</html>"), is_form_get=True)
    assert ekap.save_unexpected_response(data_dir, status=1, content_type="", body=b"", url="", reason="r") is None


# ---------------------------------------------------------------- EKAP v2 (2026-12-03): security check -> hard stop
SPA_SHELL = (b'<!doctype html><html><head><meta charset="utf-8"><title>EKAP</title><base href="/">'
             b'<link rel="modulepreload" href="chunk-AAAA.js"><script src="polyfills-BBBB.js" type="module"></script>'
             b'</head><body><div class="app-skeleton"></div><web-root></web-root></body></html>')


def test_spa_shell_instead_of_form_is_a_block_not_a_form_change(data_dir):
    with pytest.raises(ekap.BlockedError, match="app shell"):
        ekap.classify_response(200, "text/html", SPA_SHELL, is_form_get=True)
    c = client(BlockSess(200, SPA_SHELL, "text/html"))
    with pytest.raises(ekap.BlockedError):
        c.load_form()
    assert list((data_dir / "logs" / "blocked-responses").glob("*.html"))          # evidence kept
    assert not list((data_dir / "logs").glob("ekap-unexpected-*.html"))            # not filed as a form change


@pytest.mark.parametrize("text", ["Kısa bir güvenlik kontrolü", "Devam etmek için güvenlik kontrolünü tamamlayın",
                                  "https://ekapv2.kik.gov.tr/"])
def test_security_check_text_is_a_block(text):
    with pytest.raises(ekap.BlockedError):
        ekap.classify_response(200, "text/html", f"<html><body>{text}</body></html>".encode("utf-8"), is_form_get=True)
    with pytest.raises(ekap.BlockedError):          # also on a POST answer
        ekap.classify_response(200, "text/html", f"<html><body>{text}</body></html>".encode("utf-8"))


def test_ekapv2_cookie_or_redirect_header_is_a_block():
    hdr = {"Set-Cookie": "TS01=abc; Path=/; Domain=.ekapv2.kik.gov.tr"}
    with pytest.raises(ekap.BlockedError, match="EKAP v2"):
        ekap.classify_response(200, "text/html", b"<html></html>", is_form_get=True, headers=hdr)
    with pytest.raises(ekap.BlockedError):
        ekap.classify_response(302, "text/html", b"", headers={"Location": "https://ekapv2.kik.gov.tr/"})


def test_old_pages_linking_to_ekapv2_are_not_blocks():
    # the real pre-2026-12-03 form and no-bulletin pages carry ekapv2 links in their menus
    fx = Path(__file__).parent / "fixtures"
    assert ekap.classify_response(200, "text/html", (fx / "bultenindirme_form.html").read_bytes(), is_form_get=True) == "form"
    assert ekap.classify_response(200, "text/html", (fx / "no_bulletin_response.html").read_bytes()) == "no_bulletin"


def test_old_form_page_still_classifies_as_form():
    old = f'<html><form><select name="{ekap.TYPE_FIELD}"></select><input name="{ekap.DATE_FIELD}"></form></html>'
    assert ekap.classify_response(200, "text/html", old.encode("utf-8"), is_form_get=True,
                                  headers={"Set-Cookie": "ASP.NET_SessionId=x; path=/"}) == "form"
