"""Swagelok-Produktdaten-Scraper (Einstiegspunkt).

Ablauf:
    1. Artikel inkl. Preis holen (``--preisliste``): Zahl = SAP-Preisliste
       (OITM/ITM1), sonst Pfad zu einer Preisliste als CSV
    2. Für jeden ItemCode die Swagelok-Produktseite scrapen
       (Name, eCl@ss, UNSPSC, Bild-URLs) und Bilder laden
    3. Swagelok-Daten und bestehenden Unite-Katalog (Rückfallebene) anhängen
    4. Ergebnis als Excel schreiben
    5. Unite-Export (categories/products_PKEJA_deu.csv + Bilder-ZIP)

    Alle Ausgaben eines Laufs landen in data_output/<name>_<Zeitstempel>/ (``--name``).
    6. Optional SFTP-Upload zu Unite (nur mit --upload UND SEND_SFTP=true)

Beispiele:
    python src/main.py                                  # 20 Artikel aus SAP-Preisliste 1
    python src/main.py --limit 0 --preisliste 2         # alle Artikel, SAP-Preisliste 2
    python src/main.py --preisliste data_input/Preisliste_MPI_Swagelok_10_2025.csv --name MPI --limit 0
    python src/main.py --preisliste ... --limit 0 --upload   # zusätzlich hochladen
    python src/main.py --preisliste 17 --name MPI --limit 0 --aus-lauf data_output/mpi_20261203_093044
                                                        # Preise neu aus SAP, Swagelok-Daten aus altem Lauf
    python src/main.py --sftp-test                      # nur SFTP-Verbindung prüfen
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from datetime import datetime
from pathlib import Path

from modules.export_functions import (
    add_product_group,
    build_image_zip,
    build_unite_products,
    check_product_groups,
    eclass_group_map,
    load_catalog_articles,
    load_categories,
    unite_categories_filename,
    unite_products_filename,
    write_categories_csv,
    write_unite_csv,
)
from modules.scraping_functions import log, scrape_items

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "data_output"
INPUT_DIR = ROOT / "data_input"
CONFIG_DIR = ROOT / "config"


def catalog_id_arg(value: str) -> str:
    """--katalog-id: nur Buchstaben/Ziffern/_/- (wird Teil von Dateinamen und SFTP-Pfad)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise argparse.ArgumentTypeError(f"ungültige Katalog-ID: {value!r}")
    return value


def default_catalog_file(catalog_id: str) -> Path | None:
    """Neuester bestehender Unite-Katalog data_input/<ID>_*catalog.xml(.gz), sonst None."""
    files = sorted(INPUT_DIR.glob(f"{catalog_id}_*catalog.xml*"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def categories_file(catalog_id: str) -> Path:
    """Produktgruppen-Baum: config/unite_categories_<ID>.csv, falls vorhanden, sonst der Standard."""
    specific = CONFIG_DIR / f"unite_categories_{catalog_id}.csv"
    return specific if specific.exists() else CONFIG_DIR / "unite_categories.csv"


def sftp_dir_arg(value: str) -> str:
    """--sftp-ordner: relativer Pfad, nur Buchstaben/Ziffern/_/-/. und '/', kein '..'."""
    value = value.strip().strip("/")
    if not value or not re.fullmatch(r"[A-Za-z0-9_./-]+", value) or ".." in value.split("/"):
        raise argparse.ArgumentTypeError(f"ungültiger SFTP-Ordner: {value!r}")
    return value


def price_source(value: str) -> int | Path:
    """--preisliste: reine Zahl = SAP-Preisliste, sonst Pfad zu einer CSV-Datei."""
    if value.strip().isdigit():
        return int(value)
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"weder SAP-Preislistennummer noch vorhandene Datei: {value}")
    return path


def start_run_log(run_dir: Path) -> Path:
    """Schreibt das Log des Laufs zusätzlich nach <run_dir>/lauf.log (UTF-8)."""
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "lauf.log"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(handler)
    return path


def run_name(args) -> str:
    """Name des Ausgabeordners: --name, sonst sap<Nr> bzw. Dateiname der CSV (klein, ohne Sonderzeichen)."""
    if args.name:
        raw = args.name
    elif isinstance(args.preisliste, Path):
        raw = args.preisliste.stem
    else:
        raw = f"sap{args.preisliste}"
    name = re.sub(r"[^a-z0-9_-]+", "_", raw.strip().lower()).strip("_")
    return name or "lauf"


def load_items(args):
    """Artikel aus CSV-Preisliste oder SAP; liefert DataFrame mit ItemCode/Price/Currency."""
    if isinstance(args.preisliste, Path):
        from modules.input_functions import read_price_list

        df = read_price_list(args.preisliste)
        df = df.head(args.limit) if args.limit else df
        if args.ohne_sap:
            log.warning("--ohne-sap: Fertigungsstrategie unbekannt, MTS-Filter nicht möglich")
            return df
        return enrich_from_sap(df, only_mts=not args.alle_artikel)

    from modules.db_functions import get_connection, get_top_items

    conn = get_connection()
    try:
        df = get_top_items(conn, limit=args.limit or None, price_list=args.preisliste,
                           only_mts=not args.alle_artikel)
    finally:
        conn.close()
    log.info("%d Artikel aus OITM geladen (SAP-Preisliste %d, %s)", len(df), args.preisliste,
             "alle Fertigungsstrategien" if args.alle_artikel else "nur MTS")
    return add_product_group(df)


def enrich_from_sap(df, only_mts: bool = True):
    """Preisliste um SAP-Stammdaten ergänzen (deutscher Name, Series -> Produktgruppe).

    Mit ``only_mts`` fallen Artikel weg, die in SAP keine MTS-Artikel sind
    (in SAP fehlende Artikel bleiben drin, ihre Strategie ist unbekannt).

    Ist SAP nicht erreichbar, geht es ohne weiter (Rückfall: bestehender Katalog).
    """
    from modules.db_functions import get_connection, get_item_master

    try:
        conn = get_connection()
    except Exception as exc:  # Verbindungsfehler sind treiberspezifisch
        log.warning("SAP nicht erreichbar (%s) - weiter ohne SAP-Stammdaten", exc)
        return df
    try:
        master = get_item_master(conn, df["ItemCode"].tolist())
    finally:
        conn.close()

    missing = sorted(set(df["ItemCode"]) - set(master["ItemCode"]))
    if missing:
        log.warning("Preisliste: %d Artikel nicht in SAP: %s", len(missing), missing[:10])
    locked = master.loc[master["validFor"] != "Y", "ItemCode"].tolist()
    if locked:
        log.warning("Preisliste: %d Artikel in SAP gesperrt (validFor=N): %s", len(locked), locked[:10])
    log.info("SAP-Stammdaten für %d/%d Artikel der Preisliste", len(master), len(df))
    df = df.merge(master, on="ItemCode", how="left")
    if only_mts:
        fs = df["FulfillmentStrategy"]
        drop = fs.notna() & ~fs.fillna("").str.contains("MTS")
        if drop.any():
            log.info("Preisliste: %d Nicht-MTS-Artikel ausgelassen (--alle-artikel nimmt sie mit): %s",
                     int(drop.sum()), df.loc[drop, "ItemCode"].tolist()[:10])
        df = df[~drop].reset_index(drop=True)
    return add_product_group(df)


SCRAPED_FIRST, SCRAPED_LAST = "Status", "URL"


def load_previous_run(run_dir: Path):
    """Swagelok-Daten (Status .. URL) und Bildordner aus einem früheren Lauf.

    Alles als Text lesen, damit eCl@ss-/UNSPSC-Nummern und ItemCodes nicht zu Zahlen werden.
    """
    import pandas as pd

    xlsx = run_dir / "swagelok_daten.xlsx"
    if not xlsx.is_file():
        raise SystemExit(f"--aus-lauf: {xlsx} fehlt")
    df = pd.read_excel(xlsx, sheet_name="Artikel", dtype=str)
    cols = df.columns.tolist()
    scraped = cols[cols.index(SCRAPED_FIRST):cols.index(SCRAPED_LAST) + 1]
    df = df[["ItemCode", *scraped]].drop_duplicates("ItemCode")
    log.info("--aus-lauf: Swagelok-Daten für %d Artikel aus %s", len(df), xlsx)
    return df, run_dir / "bilder"


def scrape_or_reuse(args, item_codes: list[str], image_dir: Path | None):
    """Swagelok scrapen; mit --aus-lauf nur Artikel, die im alten Lauf fehlen."""
    import pandas as pd

    if not args.aus_lauf:
        df = scrape_items(item_codes, args.lang, args.pause, image_dir, workers=args.workers)
        return df.rename(columns={"Artikelnummer": "ItemCode", "Name": "Swagelok_Name"}), image_dir

    old, old_images = load_previous_run(args.aus_lauf)
    new_codes = [c for c in item_codes if c not in set(old["ItemCode"])]
    if not new_codes:
        log.info("--aus-lauf: keine neuen Artikel, kein Scraping nötig")
        return old, old_images
    log.info("--aus-lauf: %d neue Artikel werden gescrapt: %s", len(new_codes), new_codes[:10])
    # neue Bilder in denselben Ordner wie die alten, damit das ZIP alles findet
    image_dir = None if args.no_bilder else old_images
    new = scrape_items(new_codes, args.lang, args.pause, image_dir, workers=args.workers)
    new = new.rename(columns={"Artikelnummer": "ItemCode", "Name": "Swagelok_Name"}).astype(object)
    return pd.concat([old, new], ignore_index=True), old_images


def sftp_commands(args) -> int:
    """--sftp-trust / --sftp-test ohne Scraping."""
    from modules import sftp_functions as sf

    cfg = sf.load_config(args.katalog_id, args.sftp_ordner)
    if args.sftp_trust:
        log.info("Host-Schlüssel gespeichert: %s (bitte mit Unite abgleichen)", sf.trust_host_key(cfg))
    for directory, entries in sf.list_remote(cfg).items():
        log.info("%s: %s", directory, entries[:20] or "(leer)")
    log.info("SEND_SFTP=%s, Katalog-ID=%s", cfg.enabled, cfg.catalog_id)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="SAP-Artikel mit Swagelok-Daten anreichern und für Unite exportieren")
    ap.add_argument("--limit", type=int, default=20, help="Anzahl Artikel (0 = alle); Standard: 20")
    ap.add_argument("--preisliste", type=price_source, default="1",
                    help="Zahl = SAP-Preisliste (Standard: 1), sonst Pfad zur CSV (Artikelnummer; Preis)")
    ap.add_argument("--alle-artikel", action="store_true",
                    help="auch Nicht-Lagerartikel (MTO/ATO/FS) exportieren; Standard: nur MTS")
    ap.add_argument("--ohne-sap", action="store_true",
                    help="bei --preisliste keine SAP-Stammdaten (Name, Series) nachladen")
    ap.add_argument("--katalog-id", type=catalog_id_arg,
                    help="Unite-Katalog-ID = Dateiname + SFTP-Ordner catalog/<ID> (Standard: UNITE_CATALOG_ID aus .env, sonst PKEJA)")
    ap.add_argument("--katalog", type=Path,
                    help="bestehender Unite-Katalog (BMEcat .xml/.xml.gz) als Rückfallebene "
                         "(Standard: neueste data_input/<ID>_*catalog.xml.gz)")
    ap.add_argument("--lang", default="en", help="Sprache der Swagelok-Seite (en, de, ...); Standard: en")
    ap.add_argument("--pause", type=float, default=1.0, help="Sekunden Pause je Worker nach jeder Anfrage")
    ap.add_argument("--workers", type=int, default=4, help="parallele Anfragen an Swagelok; Standard: 4")
    ap.add_argument("--no-bilder", action="store_true", help="keine Bilder herunterladen")
    ap.add_argument("--name", help="Name des Laufs -> Ausgabeordner data_output/<name>_<Zeitstempel>/ "
                                   "(Standard: sap<Nr> bzw. Name der CSV)")
    ap.add_argument("-o", "--output", type=Path, help="Ziel-Excel (Standard: <Ausgabeordner>/swagelok_daten.xlsx)")
    ap.add_argument("--aus-lauf", type=Path, metavar="ORDNER",
                    help="Swagelok-Daten + Bilder aus einem früheren Lauf (data_output/<name>_<Zeit>) "
                         "übernehmen; Artikel/Preise kommen neu, nur neue Artikel werden gescrapt")
    ap.add_argument("--upload", action="store_true",
                    help="Unite-Export per SFTP hochladen (zusätzlich SEND_SFTP=true in .env nötig)")
    ap.add_argument("--sftp-ordner", type=sftp_dir_arg, metavar="ORDNER",
                    help="Zielordner der CSVs auf dem SFTP, relativ zum Basisverzeichnis "
                         "(Standard: catalog/<Katalog-ID>); Bilder gehen weiter nach catalog/media")
    ap.add_argument("--sftp-test", action="store_true", help="nur SFTP-Verbindung testen und Verzeichnisse auflisten")
    ap.add_argument("--sftp-trust", action="store_true", help="Host-Schlüssel des SFTP-Servers einmalig übernehmen")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.sftp_test or args.sftp_trust:
        return sftp_commands(args)

    # Teilkatalog würde den Unite-Katalog überschreiben -> vorher abbrechen
    if args.upload and args.limit:
        log.error("--upload nur mit --limit 0: Unite ersetzt den Katalog komplett durch die Datei.")
        return 2
    if args.upload:
        from modules.sftp_functions import load_config as _cfg

        if not _cfg(args.katalog_id, args.sftp_ordner).enabled:
            log.error("--upload gesetzt, aber SEND_SFTP ist nicht 'true' in .env - Abbruch.")
            return 2

    # Ein Zeitstempel für alle Ausgaben desselben Laufs
    timestamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    run_dir = OUTPUT_DIR / f"{run_name(args)}_{timestamp}"
    start_run_log(run_dir)
    log.info("Aufruf: %s", " ".join(sys.argv[1:]) or "(Standard)")
    log.info("Ausgabeordner: %s", run_dir)

    # 1. Artikel
    df_items = load_items(args)
    if df_items.empty:
        log.warning("Keine Artikel gefunden - nichts zu tun.")
        return 1

    # 2. Swagelok scrapen (oder aus --aus-lauf übernehmen)
    image_dir = None if args.no_bilder else run_dir / "bilder"
    df_swagelok, image_dir = scrape_or_reuse(args, df_items["ItemCode"].tolist(), image_dir)

    # 3. Anhängen (Swagelok-Name als eigene Spalte, damit er nicht mit ItemName kollidiert)
    df_result = df_items.merge(df_swagelok, on="ItemCode", how="left")
    from modules.sftp_functions import load_config

    cfg = load_config(args.katalog_id, args.sftp_ordner)
    log.info("Katalog-ID %s -> SFTP %s", cfg.catalog_id, cfg.catalog_dir)
    katalog = args.katalog or default_catalog_file(cfg.catalog_id)
    eclass_groups = {}
    if katalog and katalog.exists():
        log.info("Rückfallebene: %s", katalog.name)
        df_catalog = load_catalog_articles(katalog)
        eclass_groups = eclass_group_map(df_catalog)
        df_result = df_result.merge(df_catalog, on="ItemCode", how="left")
    else:
        log.warning("Kein bestehender Katalog für %s (%s) - keine Rückfallwerte für Gruppe/Texte",
                    cfg.catalog_id, katalog or f"data_input/{cfg.catalog_id}_*catalog.xml*")

    # 4. Excel schreiben
    output = args.output or run_dir / "swagelok_daten.xlsx"
    output.parent.mkdir(parents=True, exist_ok=True)
    df_result.to_excel(output, index=False, sheet_name="Artikel")
    ok = int((df_result["Status"] == "OK").sum())
    log.info("%d/%d bei Swagelok gefunden -> %s", ok, len(df_result), output)

    # 5. Unite-Export
    cat_file = categories_file(cfg.catalog_id)
    log.info("Produktgruppen: %s", cat_file.name)
    df_categories = load_categories(cat_file)
    df_products = build_unite_products(df_result, eclass_groups)
    check_product_groups(df_products, df_categories)
    categories_csv = write_categories_csv(df_categories, run_dir / unite_categories_filename(cfg.catalog_id))
    products_csv = write_unite_csv(df_products, run_dir / unite_products_filename(cfg.catalog_id))
    image_zip = build_image_zip(df_result, image_dir, run_dir / f"images_{cfg.catalog_id}_{timestamp}.zip") \
        if image_dir and image_dir.is_dir() else None

    # 6. Upload (Bilder zuerst, damit sie bei der Katalogverarbeitung schon da sind)
    files = ([(image_zip, cfg.image_dir)] if image_zip else []) + [
        (categories_csv, cfg.catalog_dir),
        (products_csv, cfg.catalog_dir),
    ]
    if not args.upload:
        log.info("Kein Upload (--upload nicht gesetzt). Bereit: %s",
                 ", ".join(f"{p.name} -> {d}" for p, d in files))
        return 0
    from modules.sftp_functions import upload

    upload(files, cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
