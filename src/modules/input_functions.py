"""Alternative Datenquelle: Preisliste als CSV statt SAP-Abfrage.

Erwartetes Format (z. B. ``Preisliste_MPI_Swagelok_10_2025.csv``)::

    Artikelnummer; Preis
    177-13K-R4-A; 18,21 €
    6LVV-P2V222P-AA; 1.309,55 €

Trennzeichen ``;``, deutsches Zahlenformat (Tausenderpunkt, Dezimalkomma),
optional mit Währungssymbol. Kodierung UTF-8 oder Windows-1252.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from pathlib import Path

import pandas as pd

log = logging.getLogger("swagelok_scraper")


def read_text_any(path: Path) -> str:
    """Liest eine Textdatei als UTF-8, sonst als Windows-1252 (Excel-Export)."""
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def parse_price(value: str) -> float | None:
    """'1.309,55 €' -> 1309.55; leere/ungültige Werte -> None."""
    text = re.sub(r"[^0-9,.\-]", "", value or "")
    if not text:
        return None
    if "," in text:  # deutsches Format: Punkt = Tausender, Komma = Dezimal
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def read_price_list(path: Path, currency: str = "EUR") -> pd.DataFrame:
    """Liest die Preisliste und liefert ``ItemCode``, ``Price``, ``Currency``.

    Zeilen ohne gültigen Preis (> 0) und doppelte Artikelnummern werden
    verworfen und im Log gemeldet.
    """
    reader = csv.reader(io.StringIO(read_text_any(path)), delimiter=";", skipinitialspace=True)
    rows, invalid = [], []
    for n, fields in enumerate(reader, 1):
        if not fields or not fields[0].strip():
            continue
        # Anführungszeichen sind Altlasten (z. B. 'MS-5K-CY-2"' ist in SAP gesperrt)
        code = fields[0].replace('"', "").strip()
        if n == 1 and code.lower() in {"artikelnummer", "itemcode", "artikel"}:
            continue  # Kopfzeile
        price = parse_price(fields[1] if len(fields) > 1 else "")
        if price is None or price <= 0:
            invalid.append(code)
            continue
        rows.append((code, price))

    df = pd.DataFrame(rows, columns=["ItemCode", "Price"])
    dupes = df.loc[df["ItemCode"].duplicated(), "ItemCode"].tolist()
    df = df.drop_duplicates("ItemCode").reset_index(drop=True)
    df["Currency"] = currency

    if invalid:
        log.warning("Preisliste: %d Zeilen ohne gültigen Preis übersprungen: %s", len(invalid), invalid[:10])
    if dupes:
        log.warning("Preisliste: %d doppelte Artikelnummern (erste gilt): %s", len(dupes), dupes[:10])
    odd = [c for c in df["ItemCode"] if re.search(r'[^A-Za-z0-9.\-/]', c)]
    if odd:
        log.warning("Preisliste: Artikelnummern mit Sonderzeichen, bitte prüfen: %s", odd[:10])
    log.info("Preisliste %s: %d Artikel", path.name, len(df))
    return df
