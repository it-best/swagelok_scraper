"""Funktionen für die SAP HANA DB (Zugangsdaten aus .env im Projekt-Root)."""

from __future__ import annotations

import os

import pandas as pd
from dotenv import find_dotenv, load_dotenv
from hdbcli import dbapi

# .env vom aktuellen Arbeitsverzeichnis aus nach oben suchen
load_dotenv(find_dotenv(usecwd=True))


def env_bool(name: str, default: str = "false") -> bool:
    """Liest eine Umgebungsvariable als Boolean."""
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes")


def get_connection() -> dbapi.Connection:
    """Baut eine Verbindung zur SAP HANA DB anhand der HANA_*-Variablen auf."""
    return dbapi.connect(
        address=os.getenv("HANA_HOST"),
        port=int(os.getenv("HANA_PORT", "30015")),
        user=os.getenv("HANA_USER"),
        password=os.getenv("HANA_PASSWORD"),
        databaseName=os.getenv("HANA_DATABASE_NAME") or None,
        currentSchema=os.getenv("HANA_SCHEMA") or None,
        encrypt=env_bool("HANA_ENCRYPT"),
        sslValidateCertificate=env_bool("HANA_SSL_VALIDATE_CERTIFICATE"),
    )


def check_connection(conn: dbapi.Connection) -> tuple[str, str, object]:
    """Verbindungstest: liefert (Benutzer, Schema, Serverzeit)."""
    with conn.cursor() as cur:
        cur.execute("SELECT CURRENT_USER, CURRENT_SCHEMA, CURRENT_TIMESTAMP FROM DUMMY")
        return cur.fetchone()


def get_item_master(conn: dbapi.Connection, item_codes: list[str], chunk: int = 1000) -> pd.DataFrame:
    """Stammdaten zu gegebenen ItemCodes (z. B. aus einer Preisliste).

    Liefert ``ItemCode``, ``ItemName``, ``SeriesCd``, ``validFor``,
    ``FulfillmentStrategy``; Codes,
    die in OITM fehlen, fehlen auch im Ergebnis.
    """
    rows = []
    with conn.cursor() as cur:
        for i in range(0, len(item_codes), chunk):
            part = item_codes[i:i + chunk]
            cur.execute(
                f"""SELECT "ItemCode", "ItemName", "U_SWK_SeriesCd" AS "SeriesCd", "validFor",
                           "U_SWK_FulfillmentStrategyCode" AS "FulfillmentStrategy"
                    FROM "OITM" WHERE "ItemCode" IN ({", ".join("?" * len(part))})""",
                part,
            )
            rows.extend(cur.fetchall())
    return pd.DataFrame(rows, columns=["ItemCode", "ItemName", "SeriesCd", "validFor", "FulfillmentStrategy"])


def get_top_items(
    conn: dbapi.Connection, limit: int | None = None, price_list: int = 1, only_mts: bool = True
) -> pd.DataFrame:
    """Holt gültige Artikel aus OITM inkl. Preis > 0 aus Preisliste `price_list` (ITM1).

    `limit` begrenzt die Anzahl (None = alle); `only_mts` (Standard) nur
    Lagerartikel (Fertigungsstrategie MTS), sonst auch MTO/ATO/FS.
    """
    mts = "AND T0.\"U_SWK_FulfillmentStrategyCode\" LIKE '%MTS%'" if only_mts else ""
    top = f"TOP {int(limit)}" if limit else ""
    query = f"""
        SELECT {top}
            T0."ItemCode",
            T0."ItemName",
            T0."U_SWK_SeriesCd" AS "SeriesCd",
            T1."Price",
            T1."Currency"
        FROM "OITM" T0
        LEFT JOIN "ITM1" T1
            ON  T1."ItemCode"  = T0."ItemCode"
            AND T1."PriceList" = {int(price_list)}
        WHERE T1."Price" IS NOT NULL AND T1."Price" > 0
            AND T0."validFor" = 'Y'
            {mts}
    """
    with conn.cursor() as cur:
        cur.execute(query)
        columns = [col[0] for col in cur.description]
        rows = cur.fetchall()
    df = pd.DataFrame(rows, columns=columns)
    # HANA liefert Decimal -> für Berechnungen in float umwandeln
    df["Price"] = pd.to_numeric(df["Price"], errors="coerce")
    return df
