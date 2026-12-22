# swagelok_scraper

Reichert SAP-B1-Artikel mit Produktdaten von Swagelok an (für den UNITE-Katalog).

Ablauf:

1. Artikel inkl. Preis holen über `--preisliste`: Zahl = SAP-Preisliste (HANA, `OITM` + `ITM1`,
   gültige MTS-Artikel mit Preis > 0, Standard `1`), sonst Pfad zur CSV `Artikelnummer; Preis`
2. Pro `ItemCode` die Seite `https://products.swagelok.com/{lang}/p/{ItemCode}` lesen:
   Produktname, **eCl@ss** (4.1–10.1), **UNSPSC** (4.03–17.1001), Bild-URLs
3. Bilder herunterladen
4. Alles zusammen als Excel schreiben
5. Unite-Export: `categories_<ID>_deu.csv`, `products_<ID>_deu.csv` + Bilder-ZIP
   (`<ID>` = Katalog-ID, Standard `PKEJA`, per `--katalog-id` wählbar)
6. Optional SFTP-Upload zu Unite (nur mit `--upload` **und** `SEND_SFTP=true`)

## Unite-Export

- Vorlage (2 Kopfzeilen, Spaltenreihenfolge): `config/unite_products_header.csv`;
  Datei: `;`-getrennt, CRLF, UTF-8, Preis mit Dezimalkomma, `TAX` = `0.19`
- Produktgruppen-Baum: `config/unite_categories.csv` (bearbeitbar, aus dem bestehenden Katalog erzeugt);
  wird bei jedem Lauf als `categories_<ID>_deu.csv` mitgeschrieben und geprüft (Wurzel, Eltern,
  unbekannte Gruppen in der Produktdatei). Neue Gruppe = neue Zeile dort + Eintrag in `series_produktgruppe.csv`
- Bei `--preisliste <CSV>` werden Name und Series trotzdem aus SAP nachgeladen (`--ohne-sap` schaltet das ab);
  Artikelnummern mit `"` werden bereinigt, gesperrte (`validFor=N`) und fehlende Artikel stehen im Log
- Quelle je Feld: SAP > Swagelok > bestehender Katalog (`--katalog`, Standard: neueste
  `data_input/<ID>_*catalog.xml.gz`, z. B. `PKEJA_3_catalog.xml.gz`)
  - `DESCRIPTION_SHORT` = `<ItemCode> - <deutscher Name>` (SAP-`ItemName`, sonst Katalog-`KEYWORD`)
  - `DESCRIPTION_LONG` = Swagelok-Produktname (englisch)
  - `CATALOG_GROUP_ID` = SAP-Series → `config/series_produktgruppe.csv`, sonst Gruppe aus dem
    Katalog, sonst häufigste Katalog-Gruppe derselben eCl@ss-Nummer
  - `MIME_SOURCE1` = Swagelok-Bildname in Kleinbuchstaben (z. B. `177-13k-r4-b.jpg`), ohne Bild `na.jpg`
- Artikel ohne Preis oder ganz ohne Daten (weder Swagelok noch Katalog) werden ausgelassen;
  Lücken in Pflichtfeldern stehen als `WARNING` im Log
- Unite ersetzt den Katalog komplett → Upload nur mit `--limit 0`
- SFTP-Ziel: `<UNITE_SFTP_DIR>/catalog/<ID>` (beide CSV) und `<UNITE_SFTP_DIR>/catalog/media` (ZIP);
  auf dem Server existieren `catalog/PKEJA`, `catalog/BEZBX` und `catalog/media` (von Unite bestätigt).
  Anderer Zielordner für die CSVs: `--sftp-ordner <Ordner>` (relativ zu `UNITE_SFTP_DIR`, muss auf dem
  Server schon existieren; Bilder gehen weiter nach `catalog/media`)
- Nach dem Upload: Unite verarbeitet automatisch, Protokoll per Mail an `it-service@swagelok-leipzigberlin.de`;
  danach muss der Katalog im Unite-Portal **freigegeben** werden
- Weiterer Katalog: `--katalog-id XYZ`; eigener Gruppenbaum optional als `config/unite_categories_XYZ.csv`
  (sonst `config/unite_categories.csv`), alter Katalog als `data_input/XYZ_*catalog.xml.gz`

## Einrichtung

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Zugangsdaten in `.env` im Projekt-Root (wird nicht versioniert):

```
HANA_HOST=...
HANA_PORT=30015
HANA_USER=...
HANA_PASSWORD=...
HANA_DATABASE_NAME=          # nur bei Multi-Tenant, sonst leer
HANA_SCHEMA=LEIPZ_PB1        # SAP-B1-Firmendatenbank
HANA_ENCRYPT=false
HANA_SSL_VALIDATE_CERTIFICATE=false

UNITE_SFTP_HOST=...
UNITE_SFTP_PORT=22
UNITE_SFTP_USER=...
UNITE_SFTP_PASSWORD=...
UNITE_SFTP_DIR=              # leer = Login-Verzeichnis
UNITE_CATALOG_ID=PKEJA       # optional, Standard PKEJA (--katalog-id hat Vorrang)
SEND_SFTP=false              # Sicherheitsschalter: Upload nur bei true (plus --upload)
```

Erster SFTP-Kontakt: `python src/main.py --sftp-trust` speichert den Host-Schlüssel in
`config/unite_known_hosts` (Fingerabdruck im Log, bitte mit Unite abgleichen);
danach `python src/main.py --sftp-test` listet die Verzeichnisse.

## Nutzung

```powershell
python src/main.py                 # 20 Artikel aus SAP-Preisliste 1 (Standard)
python src/main.py --preisliste 2  # SAP-Preisliste 2
python src/main.py --limit 100
python src/main.py --limit 0       # alle Artikel
python src/main.py --no-bilder     # ohne Bild-Download
python src/main.py --preisliste data_input/Preisliste_MPI_Swagelok_10_2025.csv --name MPI --limit 0
python src/main.py --preisliste data_input/Preisliste_MPI_Swagelok_10_2025.csv --name MPI --limit 0 --upload
```

MPI-Katalog (SAP-Preisliste 17) aktualisieren und hochladen. Swagelok-Daten aus einem früheren Lauf
übernehmen spart das Scraping (nur neue Artikel werden abgerufen). `SEND_SFTP` nur für diesen Aufruf
auf `true`, die `.env` bleibt auf `false`:

```powershell
$env:SEND_SFTP="true"; python src/main.py --limit 0 --preisliste 17 --name mpi --aus-lauf data_output/mpi_20261204_091118 --upload; Remove-Item Env:SEND_SFTP
```

CSVs in einen anderen SFTP-Ordner als `catalog/<ID>` laden (Ordner vorher prüfen, Upload wie oben):

```powershell
python src/main.py --sftp-test --sftp-ordner catalog/PKEJA     # zeigt den Ordnerinhalt, lädt nichts hoch
python src/main.py --limit 0 --preisliste 17 --name mpi --sftp-ordner catalog/PKEJA --upload
```

Hinweis: Unite verarbeitet automatisch alles, was in einem überwachten `catalog/<ID>`-Ordner landet.

Jeder Lauf schreibt sein Log zusätzlich nach `data_output/<name>_<Zeitstempel>/lauf.log` (UTF-8).
Einen laufenden Durchlauf live mitlesen (z. B. wenn er im Hintergrund läuft; `Strg+C` beendet nur das Mitlesen):

```powershell
Get-Content data_output\mpi_20261203_093044\lauf.log -Wait -Tail 20 -Encoding UTF8
```

Lauf komplett abbrechen: im eigenen Terminal `Strg+C`; läuft er im Hintergrund, alle `main.py`-Prozesse beenden:

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like "*main.py*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId }
```

Nach einem Abbruch bleiben Bilder und `lauf.log` im Ausgabeordner; Excel- und Unite-Dateien fehlen,
hochgeladen wird nichts (Upload ist der letzte Schritt).

| Option | Bedeutung |
|---|---|
| `--limit N` | Anzahl Artikel aus OITM, `0` = alle (Standard: 20) |
| `--lang de` | Sprache der Produktseite (Standard: `en`) |
| `--workers 4` | parallele Anfragen an Swagelok (Standard: 4) |
| `--pause 1.0` | Sekunden Pause je Worker nach jeder Anfrage |
| `--no-bilder` | keine Bilder herunterladen |
| `--name NAME` | Ausgabeordner `data_output/<name>_<Zeitstempel>/` (Standard: `sap<Nr>` bzw. Name der CSV) |
| `-o DATEI` | Ziel-Excel statt `<Ausgabeordner>/swagelok_daten.xlsx` |
| `--preisliste N\|DATEI` | Zahl = SAP-Preisliste (Standard: 1), sonst Artikel + Preise aus CSV |
| `--alle-artikel` | auch Nicht-Lagerartikel (MTO/ATO/FS) exportieren; Standard: nur MTS (gilt für SAP und CSV) |
| `--ohne-sap` | bei CSV-Preisliste keine SAP-Stammdaten nachladen |
| `--katalog-id ID` | Unite-Katalog-ID: Dateinamen + SFTP-Ordner `catalog/<ID>` (Standard: `UNITE_CATALOG_ID` bzw. `PKEJA`) |
| `--katalog DATEI` | bestehender Unite-Katalog als Rückfallebene (Standard: neueste `data_input/<ID>_*catalog.xml.gz`) |
| `--aus-lauf ORDNER` | Swagelok-Daten + Bilder aus einem früheren Lauf übernehmen, nur neue Artikel scrapen |
| `--upload` | Unite-Export per SFTP hochladen (nur mit `--limit 0` und `SEND_SFTP=true`) |
| `--sftp-ordner ORDNER` | Zielordner der CSVs auf dem SFTP (Standard: `catalog/<ID>`); Bilder immer `catalog/media` |
| `--sftp-test` / `--sftp-trust` | SFTP-Verbindung prüfen / Host-Schlüssel einmalig übernehmen |

## Docker

Voraussetzung: Docker Desktop (mit WSL 2). Das Image enthält nur `src/` und `config/`; die `.env`
wird erst beim Start gelesen und landet nicht im Image. `data_input/` und `data_output/` werden
eingebunden, die Ergebnisse liegen also wie gewohnt im Projektordner.

**Im Container ist der SFTP-Upload gesperrt**: `docker-compose.yml` setzt `SEND_SFTP=false` und
überschreibt damit die `.env`. Hochladen nur mit dem normalen Python-Aufruf (siehe oben).

```powershell
docker compose build                                                    # Image bauen (nach Code-Änderungen erneut)
docker compose run --rm scraper --limit 2 --no-bilder --name dockertest # kurzer Test
docker compose run --rm scraper --limit 0 --preisliste 17 --name mpi    # voller Lauf (ca. 40 min mit Scraping)
docker compose run --rm scraper --limit 0 --preisliste 17 --name mpi --aus-lauf data_output/mpi_20261204_091118
docker compose run -d scraper --limit 0 --preisliste 17 --name mpi      # im Hintergrund, Fortschritt in lauf.log
```

Alle Optionen aus der Tabelle oben funktionieren auch im Container.

### Spalten im Ergebnis

| Spalte | Quelle |
|---|---|
| `ItemCode`, `ItemName`, `Price`, `Currency` | SAP |
| `Status` | `OK`, `nicht gefunden`, `HTTP …` oder `Fehler: …` |
| `Swagelok_Name` | Produktname laut Swagelok |
| `eClass …`, `UNSPSC …` | eine Spalte pro Version |
| `Bild`, `Bild_Zoom` | Bild-URLs bei Swagelok |
| `Bilddateien` | Dateinamen in `<Ausgabeordner>/bilder/` |
| `URL` | Produktseite |

## Projektstruktur

```
src/
  main.py                      Einstiegspunkt (SAP -> Swagelok -> Excel)
  modules/
    db_functions.py            HANA-Verbindung, Artikelabfrage
    scraping_functions.py      Abruf und Auswertung der Swagelok-Seiten, Bild-Download
    input_functions.py         Preisliste (CSV) als alternative Datenquelle
    export_functions.py        Unite-Produktdatei, Bilder-ZIP, Produktgruppen
    sftp_functions.py          SFTP-Upload zu Unite
config/
  unite_products_header.csv    Kopfzeilen der Unite-Produktvorlage
  unite_categories_header.csv  Kopfzeilen der Unite-Kategorievorlage
  unite_categories.csv         Produktgruppen-Baum (root/node/leaf)
  series_produktgruppe.csv     SeriesCd -> Produktgruppe
Dockerfile                     Image (python:3.12-slim, SEND_SFTP=false)
docker-compose.yml             Start mit .env, Datenordnern und Upload-Sperre
.dockerignore                  hält .env, .venv, .git und Daten aus dem Image
test/
  test_db_connection.py        interaktive Tests (# %%-Zellen) der DB-Funktionen
  scraper_swagelok.py          interaktive Tests der Scraping-Funktionen
data_output/<name>_<Zeitstempel>/   ein Ordner je Lauf (nicht versioniert):
  lauf.log, swagelok_daten.xlsx, bilder/, categories_<ID>_deu.csv, products_<ID>_deu.csv, images_<ID>_<Zeitstempel>.zip
```

## Hinweise

- Bildnamen bei Swagelok ≠ Artikelnummer (z. B. 177-13K-R4-A → `177-13K-R4-B.jpg`), daher wird
  die Bild-URL aus der Produktseite gelesen. Gespeichert wird als `<ItemCode>.<Endung>`.
- Alle Ausgaben eines Laufs liegen in einem Ordner, z. B. `--name MPI` → `data_output/mpi_20261201_130000/`
  (Name klein geschrieben, Sonderzeichen → `_`; die Uhrzeit verhindert Überschreiben bei mehreren Läufen am Tag).
- Nicht alle Artikel haben bei Swagelok alle Klassifikationen hinterlegt; fehlende bleiben leer.
- Laufzeit mit 4 Workern: ca. 0,5 Sekunden pro Artikel (20 Artikel ≈ 11 s).
