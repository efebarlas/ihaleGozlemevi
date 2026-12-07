"""ihale ingest: offline intake of bulletin files a human dropped into <data>/inbox (EKAP v2 hard stop).

Every test runs with the BLOCKED marker present and the socket patched to fail on connect: ingest must never need the
network. Build and deploy are recorded, not run.
"""
import io
import socket
import zipfile
from datetime import date
from pathlib import Path

import pytest

from ihale import config, ingest, pipeline
from ihale.store import Store

FX = Path(__file__).parent / "fixtures"
MAL = (FX / "mal_sonuc_excerpt.pdf").read_bytes()          # header: 18 KASIM 2026, MAL ALIMI, Sonuç İlanları
DAY = date(2026, 11, 18)


@pytest.fixture
def offline(monkeypatch):
    """BLOCKED present, any socket connect fails, build/deploy recorded."""
    pipeline.write_blocked_marker("test: EKAP v2 security check")
    attempts = []

    def no_net(self, *a, **k):
        attempts.append(a)
        raise AssertionError("ingest tried to use the network")
    monkeypatch.setattr(socket.socket, "connect", no_net)
    monkeypatch.setattr(socket.socket, "connect_ex", no_net)
    calls = []
    monkeypatch.setattr(pipeline, "build_site", lambda *a, **k: calls.append("build"))
    monkeypatch.setattr(pipeline, "deploy_site", lambda *a, **k: calls.append("deploy"))
    inbox = config.data_dir() / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    yield inbox, calls, attempts
    assert attempts == []


def test_bare_pdf_with_any_name_is_read_from_its_header_and_published(offline):
    inbox, calls, _ = offline
    (inbox / "indirilen (1).pdf").write_bytes(MAL)
    assert pipeline.blocked_marker().exists()
    assert ingest.ingest() == pipeline.EXIT_OK
    assert Store().has_day(DAY, "mal") and calls == ["build", "deploy"]
    assert (config.bulletins_dir() / "2026-11-18" / "BULTEN_18112026_MAL_SONUC.pdf").read_bytes() == MAL
    assert (inbox / "done" / "2026-11-18" / "indirilen (1).pdf").exists() and not (inbox / "indirilen (1).pdf").exists()
    assert (config.data_dir() / "export" / "meta.json").exists()


def test_old_style_zip_is_accepted(offline):
    inbox, calls, _ = offline
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("BULTEN_18112026_MAL_SONUC.pdf", MAL)
        z.writestr("okunamaz.txt", "x")
    (inbox / "BULTEN_18112026_MAL.zip").write_bytes(buf.getvalue())
    assert ingest.ingest() == pipeline.EXIT_OK
    assert Store().has_day(DAY, "mal") and calls[-1] == "deploy"
    assert (inbox / "done" / "2026-11-18" / "BULTEN_18112026_MAL.zip").exists()


@pytest.mark.parametrize("name", ["BULTEN_19112026_MAL_SONUC.pdf", "BULTEN_18112026_HIZMET_SONUC.pdf"])
def test_name_and_header_disagree_is_refused(offline, name):
    inbox, calls, _ = offline
    (inbox / name).write_bytes(MAL)
    assert ingest.ingest() == pipeline.EXIT_OK and calls == []
    assert not Store().has_day(DAY, "mal")
    reason = (inbox / "rejected" / (name + ".reason.txt")).read_text(encoding="utf-8")
    assert "file name says" in reason and "PDF header says" in reason


def test_zip_name_disagreeing_with_its_pdf_is_refused(offline):
    inbox, calls, _ = offline
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("BULTEN_18112026_MAL_SONUC.pdf", MAL)
    (inbox / "BULTEN_20112026_MAL.zip").write_bytes(buf.getvalue())
    ingest.ingest()
    assert (inbox / "rejected" / "BULTEN_20112026_MAL.zip.reason.txt").exists() and calls == []


def test_unidentifiable_and_non_result_files_are_refused(offline, monkeypatch):
    inbox, calls, _ = offline
    (inbox / "notlar.txt").write_text("merhaba", encoding="utf-8")
    (inbox / "ilanlar.pdf").write_bytes(MAL)
    monkeypatch.setattr(ingest, "from_header", lambda pdf: (DAY, "mal", False))     # header without Sonuç İlanları
    ingest.ingest()
    rej = inbox / "rejected"
    assert "neither a zip nor a PDF" in (rej / "notlar.txt.reason.txt").read_text(encoding="utf-8")
    assert "not a result bulletin" in (rej / "ilanlar.pdf.reason.txt").read_text(encoding="utf-8")
    assert calls == [] and not Store().has_day(DAY, "mal")


def test_already_stored_day_is_skipped_not_reparsed(offline, monkeypatch):
    inbox, calls, _ = offline
    (inbox / "a.pdf").write_bytes(MAL)
    ingest.ingest()
    parses = []
    real = pipeline.parse_and_store
    monkeypatch.setattr(pipeline, "parse_and_store", lambda *a, **k: parses.append(a) or real(*a, **k))
    calls.clear()
    (inbox / "BULTEN_18112026_MAL_SONUC.pdf").write_bytes(MAL)
    assert ingest.ingest() == pipeline.EXIT_OK
    assert parses == [] and calls == []                       # nothing new: no re-parse, no deploy
    assert (inbox / "done" / "2026-11-18" / "BULTEN_18112026_MAL_SONUC.pdf").exists()


def test_empty_inbox_does_nothing(offline):
    _, calls, _ = offline
    assert ingest.ingest() == pipeline.EXIT_OK and calls == []


def test_ingest_module_has_no_network_code_path():
    import ast
    tree = ast.parse(Path(ingest.__file__).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {node.module or ""} | {a.name for a in node.names}
    banned = {"ekap", "urllib", "urllib.request", "http", "http.client", "socket", "ssl", "requests"}
    assert not names & banned, names & banned
