"""Offline ingest of bulletin files a human dropped into <data>/inbox/ (EKAP v2 hard stop, 2026-12-03).

No network code path: this module never imports or calls the EKAP client, so it works while BLOCKED is present.
Accepted: the old BULTEN_ddmmyyyy_TYPE.zip, a bare result PDF (BULTEN_ddmmyyyy_TYPE_SONUC.pdf or any other name).
Date and type come from the filename when it matches, and from the PDF's own header ("KAMU İHALE BÜLTENİ
03 ARALIK 2026 – Sayı 5755" / "MAL ALIMI İHALELERİ BÜLTENİ – Sonuç İlanları"); if both exist and disagree, the
file is refused. Only result bulletins (Sonuç İlanları) are taken.

Then the same steps as the daily run: parse -> store -> flag -> audit -> export -> build -> deploy (normal guards).
Processed files go to inbox/done/<date>/, refused ones to inbox/rejected/ with a <name>.reason.txt. A day already
stored is skipped and logged, never re-parsed.
"""
from __future__ import annotations

import io
import logging
import re
import shutil
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import config

log = logging.getLogger("ihale")

MONTHS = {"OCAK": 1, "ŞUBAT": 2, "MART": 3, "NİSAN": 4, "MAYIS": 5, "HAZİRAN": 6, "TEMMUZ": 7, "AĞUSTOS": 8,
          "EYLÜL": 9, "EKİM": 10, "KASIM": 11, "ARALIK": 12}
HEADER_TYPES = {"MAL ALIMI": "mal", "HİZMET ALIMI": "hizmet", "YAPIM İŞLERİ": "yapim"}
NAME_RE = re.compile(r"BULTEN_(\d{2})(\d{2})(\d{4})_(MAL|HIZMET|YAPIM)(_SONUC)?\.(ZIP|PDF)$", re.I)
DATE_RE = re.compile(r"KAMU İHALE BÜLTENİ\s+(\d{1,2})\s+([A-ZÇĞİÖŞÜ]+)\s+(\d{4})")
TYPE_RE = re.compile(r"(MAL ALIMI|HİZMET ALIMI|YAPIM İŞLERİ) İHALELERİ BÜLTENİ(\s*[–-]\s*Sonuç İlanları)?")


class Refused(Exception):
    """The file cannot be identified safely; it goes to inbox/rejected/ with this reason."""


@dataclass
class Bulletin:
    day: date
    type_: str
    pdf: bytes            # the result (SONUC) PDF
    source: Path


def inbox_dir() -> Path:
    return config.data_dir() / "inbox"


def from_name(name: str) -> tuple[date, str, bool | None] | None:
    """(day, type, is_sonuc or None for a zip) from BULTEN_ddmmyyyy_TYPE[_SONUC].zip/pdf, else None."""
    m = NAME_RE.search(name)
    if not m:
        return None
    try:
        day = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None
    sonuc = None if m.group(6).upper() == "ZIP" else bool(m.group(5))
    return day, m.group(4).lower(), sonuc


def from_header(pdf: bytes) -> tuple[date, str, bool] | None:
    """(day, type, is_sonuc) from the bulletin header on the first pages, else None."""
    import pdfplumber
    try:
        with pdfplumber.open(io.BytesIO(pdf)) as doc:
            text = "\n".join((doc.pages[i].extract_text() or "") for i in range(min(3, len(doc.pages))))
    except Exception as e:  # noqa: BLE001
        raise Refused(f"not a readable PDF ({type(e).__name__})") from e
    dm, tm = DATE_RE.search(text), TYPE_RE.search(text)
    if not dm or not tm or dm.group(2) not in MONTHS:
        return None
    try:
        day = date(int(dm.group(3)), MONTHS[dm.group(2)], int(dm.group(1)))
    except ValueError:
        return None
    return day, HEADER_TYPES[tm.group(1)], bool(tm.group(2))


def identify_pdf(name: str, pdf: bytes, source: Path) -> Bulletin:
    by_name, by_head = from_name(name), from_header(pdf)
    if by_name is None and by_head is None:
        raise Refused("date and type found neither in the file name nor in the PDF header")
    if by_head is not None and not by_head[2]:
        raise Refused("not a result bulletin (header lacks 'Sonuç İlanları'); only Sonuç İlanları are ingested")
    if by_name is not None and by_name[2] is False and by_head is None:
        raise Refused("file name says a non-result bulletin (no _SONUC) and the header cannot confirm otherwise")
    if by_name is not None and by_head is not None and by_name[:2] != by_head[:2]:
        raise Refused(f"file name says {by_name[0]} {by_name[1]} but the PDF header says {by_head[0]} {by_head[1]}")
    day, type_ = (by_head or by_name)[:2]
    return Bulletin(day, type_, pdf, source)


def identify(path: Path) -> list[Bulletin]:
    """The result bulletins in one dropped file (a zip may hold several PDFs; only Sonuç ones are kept)."""
    data = path.read_bytes()
    if data[:2] == b"PK":
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as e:
            raise Refused("damaged zip") from e
        zname = from_name(path.name)
        out, notes = [], []
        for info in zf.infolist():
            inner = Path(info.filename).name
            if info.is_dir() or not inner.lower().endswith(".pdf"):
                continue
            try:
                b = identify_pdf(inner, zf.read(info), path)
            except Refused as e:
                notes.append(f"{inner}: {e}")
                continue
            if zname is not None and (zname[0], zname[1]) != (b.day, b.type_):
                raise Refused(f"zip name says {zname[0]} {zname[1]} but {inner} is {b.day} {b.type_}")
            out.append(b)
        if not out:
            raise Refused("zip holds no result (Sonuç İlanları) PDF" + (": " + "; ".join(notes) if notes else ""))
        return out
    if data[:5] != b"%PDF-":
        raise Refused("neither a zip nor a PDF")
    return [identify_pdf(path.name, data, path)]


def _move(path: Path, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / path.name
    n = 1
    while dest.exists():
        dest = folder / f"{path.stem}.{n}{path.suffix}"
        n += 1
    shutil.move(str(path), dest)
    return dest


def reject(path: Path, reason: str, inbox: Path) -> Path:
    dest = _move(path, inbox / "rejected")
    dest.with_name(dest.name + ".reason.txt").write_text(
        f"{datetime.now().isoformat(timespec='seconds')}\n{reason}\n", encoding="utf-8")
    log.warning("ingest: refused %s: %s", path.name, reason)
    return dest


def store_pdf(b: Bulletin, root: Path | None = None) -> Path:
    """Write the result PDF where the pipeline looks for it: <bulletins>/<day>/BULTEN_ddmmyyyy_TYPE_SONUC.pdf."""
    d = Path(root or config.bulletins_dir()) / b.day.isoformat()
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"BULTEN_{b.day:%d%m%Y}_{b.type_.upper()}_SONUC.pdf"
    tmp = p.with_suffix(".pdf.part")
    tmp.write_bytes(b.pdf)
    tmp.replace(p)
    return p


def ingest(folder: Path | None = None, deploy: bool = True) -> int:
    """Process every file in the inbox; returns a pipeline exit code (0 ok / nothing to do, 1 error, 6 D1 budget,
    8 audit). Never contacts EKAP; works while BLOCKED is present."""
    from . import pipeline
    from .store import Store

    inbox = Path(folder) if folder else inbox_dir()
    files = sorted(p for p in inbox.iterdir() if p.is_file()) if inbox.exists() else []
    if not files:
        log.info("ingest: inbox %s is empty", inbox)
        return pipeline.EXIT_OK
    store = Store()
    parsed: list[tuple[date, str]] = []
    for path in files:
        try:
            bulletins = identify(path)
        except Refused as e:
            reject(path, str(e), inbox)
            continue
        new = [b for b in bulletins if not store.has_day(b.day, b.type_)]
        for b in bulletins:
            if b not in new:
                log.info("ingest: %s %s already stored; skipped, not re-parsed (%s)", b.day, b.type_, path.name)
        try:
            for b in new:
                store_pdf(b)
                n = pipeline.parse_and_store(b.day, b.type_, store)
                parsed.append((b.day, b.type_))
                log.info("ingest: %s -> %s %s, %d records", path.name, b.day, b.type_, n)
        except Exception as e:  # noqa: BLE001: a file that fails to parse is refused, the rest continue
            pipeline._log_exc(f"ingest: parse failed for {path.name}", e)
            reject(path, f"parse failed: {type(e).__name__}: {e}", inbox)
            continue
        _move(path, inbox / "done" / bulletins[0].day.isoformat())
    if not parsed:
        log.info("ingest: nothing new to publish")
        return pipeline.EXIT_OK
    try:
        pipeline.flag_all(store)
        if pipeline.audit_step(max(d for d, _ in parsed)):
            return pipeline.EXIT_AUDIT
        pipeline.export_step(store)
        pipeline.build_site()
        if deploy:
            pipeline.deploy_site()
    except Exception as e:  # noqa: BLE001
        if pipeline.is_budget_exceeded(e):
            log.warning("NOT DEPLOYED, try tomorrow: %s", e)
            return pipeline.EXIT_BUDGET
        pipeline._log_exc("ingest: publish failed (not deployed)", e)
        return pipeline.EXIT_ERROR
    log.info("ingest done: %s", ", ".join(f"{d} {t}" for d, t in parsed))
    return pipeline.EXIT_OK
