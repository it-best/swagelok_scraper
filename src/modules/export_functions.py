"""Export für den Unite-Katalog-Upload.

Produktgruppe: wird für jeden Artikel über die Swagelok-Series aus SAP
(``OITM.U_SWK_SeriesCd``) und die Zuordnungstabelle
``config/series_produktgruppe.csv`` bestimmt. Die Tabelle ist bearbeitbar;
Spalte ``Quelle`` zeigt, woher eine Zuordnung stammt:

* ``Katalog``   – häufigste Gruppe dieser Series im bestehenden Unite-Katalog (PKEJA)
* ``GroupCd``   – Series nicht im Katalog, abgeleitet über ``U_SWK_GroupCd``
* ``Vorschlag`` – aus den Artikeltexten abgeleitet, bitte prüfen

Ohne SAP-Series (z. B. Start über die Preisliste) wird die Gruppe aus dem
bestehenden Unite-Katalog übernommen.

Unite-Produktdatei (CSV 1.0, Vorlage ``config/unite_products_header.csv``):
zwei Kopfzeilen, Trennzeichen ``;``, Zeilenende CRLF, UTF-8. Bilder werden
nur per Dateiname referenziert (Kleinbuchstaben) und separat als ZIP
hochgeladen; ohne Bild steht ``na.jpg`` drin (wie im bestehenden Katalog).
"""

from __future__ import annotations

import csv
import gzip
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pandas as pd

from modules.scraping_functions import image_filename

log = logging.getLogger("swagelok_scraper")

ROOT = Path(__file__).resolve().parents[2]
SERIES_MAPPING_PATH = ROOT / "config" / "series_produktgruppe.csv"
UNITE_HEADER_PATH = ROOT / "config" / "unite_products_header.csv"
UNITE_CATEGORIES_HEADER_PATH = ROOT / "config" / "unite_categories_header.csv"
# Produktgruppen-Baum (bearbeitbar), erstmals aus dem bestehenden Katalog erzeugt
UNITE_CATEGORIES_PATH = ROOT / "config" / "unite_categories.csv"

# Feste Werte, wie im bestehenden Katalog PKEJA
UNITE_DEFAULTS = {
    "MANUFACTURER_NAME": "Swagelok",
    "ARTICLE_PRICE price_type1": "net_list",
    "PRICE_QUANTITY": "1",
    "TAX": "0.19",
    "DELIVERY_TIME": "5",
    "ORDER_UNIT": "C62",
    "NO_CU_PER_OU": "1",
    "MIME_PURPOSE1": "normal",
}
# Unite-Doku schreibt "ECLASS-5.1.4"; der bestehende Katalog nutzt "eClass 5.1.4"
# und wird so akzeptiert -> beibehalten.
ECLASS_SYSTEM_NAME = "eClass 5.1.4"
ECLASS_SCRAPE_COLUMN = "eClass 5.1.4"
NO_IMAGE = "na.jpg"
DESCRIPTION_SHORT_MAX = 80
FILE_ENCODING = "utf-8"


def load_series_mapping(path: Path = SERIES_MAPPING_PATH) -> pd.DataFrame:
    """Liest die Zuordnung SeriesCd -> Produktgruppe.

    ``keep_default_na=False``, weil pandas sonst die Series "NA" als leer liest.
    """
    return pd.read_csv(path, sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False)


def add_product_group(df_items: pd.DataFrame, path: Path = SERIES_MAPPING_PATH) -> pd.DataFrame:
    """Hängt ``Produktgruppe``, ``Produktgruppe_Name`` und ``Produktgruppe_Quelle`` an.

    Erwartet die Spalte ``SeriesCd`` (aus ``get_top_items``). Artikel ohne
    bekannte Series bekommen keine Gruppe.
    """
    mapping = load_series_mapping(path)[["SeriesCd", "Produktgruppe", "Produktgruppe_Name", "Quelle"]]
    mapping = mapping.rename(columns={"Quelle": "Produktgruppe_Quelle"})
    return df_items.merge(mapping, on="SeriesCd", how="left")


def _parse_catalog(catalog_path: Path) -> ET.Element:
    opener = gzip.open if catalog_path.suffix == ".gz" else open
    with opener(catalog_path, "rb") as fh:
        return ET.parse(fh).getroot()


def load_catalog_groups(catalog_path: Path) -> pd.DataFrame:
    """Liest Artikel -> Produktgruppe aus einem Unite-BMEcat (.xml oder .xml.gz).

    Wird zum Neuaufbau bzw. Abgleich der Series-Zuordnung verwendet.
    Liefert ``ItemCode``, ``Produktgruppe`` (z. B. "A"), ``Produktgruppe_Name`` (z. B. "Fittings").
    """
    root = _parse_catalog(catalog_path)
    group_names = {
        s.findtext("GROUP_ID"): s.findtext("GROUP_NAME")
        for s in root.iter("CATALOG_STRUCTURE")
    }
    rows = [
        (m.findtext("ART_ID"), m.findtext("CATALOG_GROUP_ID"))
        for m in root.iter("ARTICLE_TO_CATALOGGROUP_MAP")
    ]
    df = pd.DataFrame(rows, columns=["ItemCode", "Produktgruppe"]).drop_duplicates("ItemCode")
    df["Produktgruppe_Name"] = df["Produktgruppe"].map(group_names)
    return df


def load_catalog_articles(catalog_path: Path) -> pd.DataFrame:
    """Liest die Artikeldaten des bestehenden Unite-Katalogs als Rückfallebene.

    Liefert ``ItemCode`` und ``Katalog_Kurztext``, ``Katalog_Langtext``,
    ``Katalog_Keyword``, ``Katalog_eClass``, ``Katalog_Bild``, ``Katalog_Gruppe``.
    """
    root = _parse_catalog(catalog_path)
    rows = []
    for art in root.iter("ARTICLE"):
        mime = next(
            (m.findtext("MIME_SOURCE") for m in art.iter("MIME") if m.findtext("MIME_PURPOSE") == "normal"),
            None,
        )
        rows.append({
            "ItemCode": art.findtext("SUPPLIER_AID"),
            "Katalog_Kurztext": art.findtext("ARTICLE_DETAILS/DESCRIPTION_SHORT"),
            "Katalog_Langtext": art.findtext("ARTICLE_DETAILS/DESCRIPTION_LONG"),
            "Katalog_Keyword": art.findtext("ARTICLE_DETAILS/KEYWORD"),
            "Katalog_eClass": art.findtext("ARTICLE_FEATURES/REFERENCE_FEATURE_GROUP_ID"),
            "Katalog_Bild": mime,
        })
    df = pd.DataFrame(rows).drop_duplicates("ItemCode")
    groups = load_catalog_groups(catalog_path)[["ItemCode", "Produktgruppe"]]
    df = df.merge(groups.rename(columns={"Produktgruppe": "Katalog_Gruppe"}), on="ItemCode", how="left")
    log.info("Bestehender Katalog %s: %d Artikel", catalog_path.name, len(df))
    return df


def unite_image_name(url: str) -> str:
    """Swagelok-Bild-URL -> Unite-Dateiname (Kleinbuchstaben, nur a-z 0-9 . _ -)."""
    return re.sub(r"[^a-z0-9._-]", "_", image_filename(url).lower())


def _first(*values) -> str:
    """Erster nicht-leere Wert als String."""
    for v in values:
        if v is not None and not (isinstance(v, float) and pd.isna(v)) and str(v).strip():
            return str(v).strip()
    return ""


def _text(value: str) -> str:
    """Zeilenumbrüche und Semikolons entfernen (würden die CSV-Struktur stören)."""
    return re.sub(r"\s+", " ", value.replace(";", ",")).strip()


def _shorten(text: str, limit: int) -> str:
    """Kürzt an einer Wortgrenze auf höchstens ``limit`` Zeichen."""
    if len(text) <= limit:
        return text
    cut = text[:limit + 1].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;-") if len(cut) > limit // 2 else text[:limit]


def scraped_image(row: pd.Series) -> tuple[str, str] | None:
    """(Unite-Dateiname, lokaler Dateiname) des ersten heruntergeladenen Bildes, sonst None.

    Swagelok liefert für Artikel ohne Foto den Platzhalter ``NA.JPG``; der zählt nicht.
    """
    local = _first(row.get("Bilddateien")).split(" | ")[0]
    urls = _first(row.get("Bild_Zoom"), row.get("Bild")).split(" | ")
    if local and urls[0]:
        name = unite_image_name(urls[0])
        if name != NO_IMAGE:
            return name, local
    return None


def eclass_group_map(df_catalog: pd.DataFrame) -> dict[str, str]:
    """eCl@ss-Nummer -> häufigste Produktgruppe im bestehenden Katalog.

    Rückfall für neue Artikel ohne SAP-Series und ohne Katalogeintrag.
    """
    df = df_catalog.dropna(subset=["Katalog_eClass", "Katalog_Gruppe"])
    return (
        df.groupby("Katalog_eClass")["Katalog_Gruppe"]
        .agg(lambda s: s.value_counts().index[0])
        .to_dict()
    )


def eclass_group_map_from_run(df: pd.DataFrame) -> dict[str, str]:
    """eCl@ss-Nummer -> häufigste Produktgruppe unter den Artikeln des Laufs,
    deren Gruppe aus SAP (Series) kommt."""
    if "Produktgruppe" not in df.columns or ECLASS_SCRAPE_COLUMN not in df.columns:
        return {}
    d = df[["Produktgruppe", ECLASS_SCRAPE_COLUMN]].dropna().astype(str)
    d = d[(d["Produktgruppe"] != "") & (d[ECLASS_SCRAPE_COLUMN] != "")]
    return d.groupby(ECLASS_SCRAPE_COLUMN)["Produktgruppe"].agg(lambda s: s.value_counts().index[0]).to_dict()


def build_unite_products(df: pd.DataFrame, eclass_groups: dict[str, str] | None = None) -> pd.DataFrame:
    """Baut die Unite-Produkttabelle (Spalten laut Vorlage) aus den Lauf-Daten.

    Erwartet ``ItemCode`` und ``Price``; optional ``Currency``, ``ItemName``
    (SAP), ``Produktgruppe``, Swagelok-Spalten (``Swagelok_Name``,
    ``eClass 5.1.4``, ``Bild``/``Bild_Zoom``, ``Bilddateien``) und
    ``Katalog_*``-Spalten aus :func:`load_catalog_articles`.

    Priorität je Feld: SAP > Swagelok > bestehender Katalog. Produktgruppe
    zuletzt über ``eclass_groups`` (siehe :func:`eclass_group_map`).
    Artikel ohne Preis oder ganz ohne Beschreibung werden ausgelassen.
    """
    columns = read_unite_header()[0]
    # Rückfall Gruppe: eCl@ss -> Gruppe aus dem alten Katalog, ergänzt um die
    # häufigste Gruppe derselben eCl@ss im aktuellen Lauf (SAP-Series-Zuordnung)
    eclass_groups = {**eclass_group_map_from_run(df), **(eclass_groups or {})}
    records, no_price, no_data = [], [], []
    for _, r in df.iterrows():
        code = str(r["ItemCode"])
        price = r.get("Price")
        if price is None or pd.isna(price) or float(price) <= 0:
            no_price.append(code)
            continue

        name_de = _first(r.get("ItemName"), r.get("Katalog_Keyword"))
        long_text = _first(r.get("Swagelok_Name"), r.get("Katalog_Langtext"), name_de)
        if not long_text:
            no_data.append(code)
            continue
        short = f"{code} - {name_de}" if name_de else _first(r.get("Katalog_Kurztext"), f"{code} - {long_text}")
        eclass = _first(r.get(ECLASS_SCRAPE_COLUMN), r.get("Katalog_eClass"))
        img = scraped_image(r)
        rec = dict.fromkeys(columns, "")
        rec.update(UNITE_DEFAULTS)
        rec.update({
            "SUPPLIER_AID": code,
            "DESCRIPTION_SHORT": _shorten(_text(short), DESCRIPTION_SHORT_MAX),
            "DESCRIPTION_LONG": _text(long_text),
            "MANUFACTURER_AID": code,
            "PRICE_AMOUNT1": f"{float(price):.2f}".replace(".", ","),
            "PRICE_CURRENCY": _first(r.get("Currency"), "EUR"),
            "KEYWORD": _text(name_de),
            "CATALOG_GROUP_ID": _first(r.get("Produktgruppe"), r.get("Katalog_Gruppe"), eclass_groups.get(eclass)),
            "REFERENCE_FEATURE_GROUP_ID": eclass,
            "MIME_SOURCE1": img[0] if img else _first(r.get("Katalog_Bild"), NO_IMAGE),
            "MIME_DESCR1": code,
            "ARTICLE_ORDER": str(len(records) + 1),
        })
        if rec["REFERENCE_FEATURE_GROUP_ID"]:
            rec["REFERENCE_FEATURE_SYSTEM_NAME"] = ECLASS_SYSTEM_NAME
        records.append(rec)

    out = pd.DataFrame(records, columns=columns)
    no_group = out["CATALOG_GROUP_ID"] == ""
    if no_group.any():
        log.warning("Unite-Export: %d Artikel ohne Produktgruppe ausgelassen (Pflichtfeld; "
                    "SAP-Series pflegen oder config/series_produktgruppe.csv ergänzen): %s",
                    int(no_group.sum()), out.loc[no_group, "SUPPLIER_AID"].tolist()[:20])
        out = out[~no_group].reset_index(drop=True)
        out["ARTICLE_ORDER"] = [str(i) for i in range(1, len(out) + 1)]
    if no_price:
        log.warning("Unite-Export: %d Artikel ohne Preis ausgelassen: %s", len(no_price), no_price[:10])
    if no_data:
        log.warning("Unite-Export: %d Artikel weder bei Swagelok noch im Katalog, ausgelassen: %s",
                    len(no_data), no_data[:10])
    _report_gaps(out)
    return out


def _report_gaps(out: pd.DataFrame) -> None:
    """Meldet fehlende Pflichtfelder im Log."""
    checks = {
        "ohne Produktgruppe (Pflichtfeld!)": out["CATALOG_GROUP_ID"] == "",
        "ohne eCl@ss": out["REFERENCE_FEATURE_GROUP_ID"] == "",
        "ohne Bild (na.jpg)": out["MIME_SOURCE1"] == NO_IMAGE,
        "ohne deutschen Kurztext": out["KEYWORD"] == "",
    }
    for label, mask in checks.items():
        if mask.any():
            log.warning("Unite-Export: %d Artikel %s, z. B. %s",
                        int(mask.sum()), label, out.loc[mask, "SUPPLIER_AID"].head(5).tolist())


def read_unite_header(path: Path = UNITE_HEADER_PATH) -> list[list[str]]:
    """Die zwei Kopfzeilen einer Unite-Vorlage (technische Namen, Beschreibung)."""
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = [row for row in csv.reader(fh, delimiter=";") if row]
    if len(rows) != 2 or len(rows[0]) != len(rows[1]):
        raise ValueError(f"{path}: erwartet zwei Kopfzeilen gleicher Länge")
    return rows


def unite_products_filename(catalog_id: str, language: str = "deu") -> str:
    """Dateiname nach Unite-Konvention, z. B. products_PKEJA_deu.csv."""
    return f"products_{catalog_id}_{language}.csv"


def unite_categories_filename(catalog_id: str, language: str = "deu") -> str:
    """Dateiname nach Unite-Konvention, z. B. categories_PKEJA_deu.csv."""
    return f"categories_{catalog_id}_{language}.csv"


def _write_unite_file(rows, header_path: Path, path: Path) -> Path:
    """2 Kopfzeilen der Vorlage + Datenzeilen; ``;``, CRLF, UTF-8.

    Ohne CSV-Quoting (wie der bisherige Katalog): ``"`` bleibt als Zollzeichen
    stehen (``1/8"``). Felder dürfen daher kein ``;`` und keinen Zeilenumbruch
    enthalten - :func:`_text` sorgt dafür, hier wird es nur noch geprüft.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for row in [*read_unite_header(header_path), *rows]:
        fields = ["" if v is None else str(v) for v in row]
        bad = [f for f in fields if ";" in f or "\n" in f or "\r" in f]
        if bad:
            raise ValueError(f"Feld mit ';' oder Zeilenumbruch in {path.name}: {bad[0]!r}")
        lines.append(";".join(fields))
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode(FILE_ENCODING))
    return path


def write_unite_csv(df_products: pd.DataFrame, path: Path) -> Path:
    """Schreibt die Produktdatei."""
    columns = read_unite_header()[0]
    _write_unite_file(df_products[columns].itertuples(index=False, name=None), UNITE_HEADER_PATH, path)
    log.info("Unite-Produktdatei: %d Artikel -> %s", len(df_products), path)
    return path


def load_categories(path: Path = UNITE_CATEGORIES_PATH) -> pd.DataFrame:
    """Liest den Produktgruppen-Baum und prüft die Unite-Regeln.

    Erste Zeile muss die Wurzel sein (``root``, PARENT_ID ``0``), GROUP_IDs
    eindeutig, jede PARENT_ID muss existieren.
    """
    columns = read_unite_header(UNITE_CATEGORIES_HEADER_PATH)[0]
    df = pd.read_csv(path, sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False)
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise ValueError(f"{path}: Spalten fehlen: {missing}")
    df = df[columns]
    errors = []
    if df.empty or df.iloc[0]["CATALOG_STRUCTURE type"] != "root" or df.iloc[0]["PARENT_ID"] != "0":
        errors.append("erste Zeile muss die Wurzel sein (type root, PARENT_ID 0)")
    if df["GROUP_ID"].duplicated().any():
        errors.append(f"doppelte GROUP_ID: {df.loc[df['GROUP_ID'].duplicated(), 'GROUP_ID'].tolist()}")
    bad_parent = df.loc[(df["PARENT_ID"] != "0") & ~df["PARENT_ID"].isin(df["GROUP_ID"]), "GROUP_ID"].tolist()
    if bad_parent:
        errors.append(f"PARENT_ID existiert nicht bei: {bad_parent}")
    bad_type = df.loc[~df["CATALOG_STRUCTURE type"].isin(["root", "node", "leaf"]), "GROUP_ID"].tolist()
    if bad_type:
        errors.append(f"CATALOG_STRUCTURE type nicht root/node/leaf bei: {bad_type}")
    if errors:
        raise ValueError(f"{path}: " + "; ".join(errors))
    return df


def check_product_groups(df_products: pd.DataFrame, df_categories: pd.DataFrame) -> None:
    """Warnt, wenn Artikel auf Gruppen zeigen, die im Gruppen-Baum fehlen."""
    known = set(df_categories["GROUP_ID"])
    used = df_products["CATALOG_GROUP_ID"].str.split("|").explode()
    unknown = sorted(set(used[(used != "") & ~used.isin(known)]))
    if unknown:
        log.warning("Unite-Export: Produktgruppen nicht in %s: %s", UNITE_CATEGORIES_PATH.name, unknown)


def write_categories_csv(df_categories: pd.DataFrame, path: Path) -> Path:
    """Schreibt die Kategoriedatei (categories_<Katalog>_deu.csv)."""
    _write_unite_file(df_categories.itertuples(index=False, name=None), UNITE_CATEGORIES_HEADER_PATH, path)
    log.info("Unite-Kategoriedatei: %d Gruppen -> %s", len(df_categories), path)
    return path


def build_image_zip(df: pd.DataFrame, image_dir: Path, zip_path: Path) -> Path | None:
    """Packt die heruntergeladenen Bilder unter ihrem Unite-Namen in ein ZIP.

    Jeder Unite-Name kommt nur einmal vor (mehrere Artikel teilen sich Bilder).
    Liefert ``None``, wenn es keine Bilder gibt.
    """
    files: dict[str, Path] = {}
    for _, r in df.iterrows():
        img = scraped_image(r)
        if img and img[0] not in files and (image_dir / img[1]).exists():
            files[img[0]] = image_dir / img[1]
    if not files:
        return None
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, src in sorted(files.items()):
            zf.write(src, arcname)
    log.info("Bilder-ZIP: %d Bilder -> %s", len(files), zip_path)
    return zip_path
