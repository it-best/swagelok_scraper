"""SFTP-Upload zu Unite (Zugangsdaten aus .env).

Variablen::

    UNITE_SFTP_HOST, UNITE_SFTP_PORT (22), UNITE_SFTP_USER, UNITE_SFTP_PASSWORD
    UNITE_SFTP_DIR       Basisverzeichnis auf dem Server (leer = Login-Verzeichnis)
    UNITE_CATALOG_ID     Katalog-ID / Ordnername (Standard: PKEJA)
    SEND_SFTP            Sicherheitsschalter: nur bei "true" darf hochgeladen werden

Verzeichnisse auf dem Server (von Unite bestätigt, 03.12.2026)::

    /catalog/<KatalogID>/   Katalogdateien (products/categories, z. B. PKEJA, BEZBX)
    /catalog/media/         nur Bilder (ZIP) und PDF

(Die Unite-Doku nennt teils ``<KatalogID>/catalog`` und ``images`` - auf
unserem Server existieren diese Ordner nicht.)

Unite verarbeitet die Dateien automatisch; das Ergebnis geht per Mail an
it-service@swagelok-leipzigberlin.de. Danach muss der Katalog im
Unite-Lieferantenportal noch freigegeben werden (automatische Freigabe ist
auf Anfrage möglich).

Der Host-Schlüssel wird gegen ``config/unite_known_hosts`` (und die
System-known_hosts) geprüft. Unbekannte Server werden abgelehnt; einmalig
mit ``trust_host_key()`` (``main.py --sftp-trust``) eintragen.
"""

from __future__ import annotations

import logging
import os
import posixpath
from dataclasses import dataclass
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

log = logging.getLogger("swagelok_scraper")

load_dotenv(find_dotenv(usecwd=True))

ROOT = Path(__file__).resolve().parents[2]
KNOWN_HOSTS = ROOT / "config" / "unite_known_hosts"


@dataclass
class SftpConfig:
    host: str
    port: int
    user: str
    password: str
    base_dir: str
    catalog_id: str
    enabled: bool
    target_dir: str = ""  # Zielordner der CSVs (relativ zu base_dir); leer = catalog/<KatalogID>

    @property
    def catalog_dir(self) -> str:
        if self.target_dir:
            return posixpath.join(self.base_dir or ".", self.target_dir)
        return posixpath.join(self.base_dir or ".", "catalog", self.catalog_id)

    @property
    def image_dir(self) -> str:
        return posixpath.join(self.base_dir or ".", "catalog", "media")


def load_config(catalog_id: str | None = None, target_dir: str | None = None) -> SftpConfig:
    """Liest die UNITE_SFTP_*-Variablen; ``catalog_id`` überschreibt UNITE_CATALOG_ID,
    ``target_dir`` den Zielordner der CSVs (Standard: catalog/<KatalogID>)."""
    return SftpConfig(
        target_dir=(target_dir or "").strip().strip("/"),
        host=os.getenv("UNITE_SFTP_HOST", "").strip(),
        port=int(os.getenv("UNITE_SFTP_PORT") or 22),
        user=os.getenv("UNITE_SFTP_USER", "").strip(),
        password=os.getenv("UNITE_SFTP_PASSWORD", ""),
        base_dir=os.getenv("UNITE_SFTP_DIR", "").strip(),
        catalog_id=catalog_id or os.getenv("UNITE_CATALOG_ID", "PKEJA").strip() or "PKEJA",
        enabled=os.getenv("SEND_SFTP", "false").strip().lower() in ("1", "true", "yes"),
    )


def _client(cfg: SftpConfig, trust_new_host: bool = False):
    import paramiko

    missing = [n for n, v in (("UNITE_SFTP_HOST", cfg.host), ("UNITE_SFTP_USER", cfg.user),
                              ("UNITE_SFTP_PASSWORD", cfg.password)) if not v]
    if missing:
        raise RuntimeError(f"Fehlende Zugangsdaten in .env: {', '.join(missing)}")

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    KNOWN_HOSTS.touch(exist_ok=True)
    client.load_host_keys(str(KNOWN_HOSTS))
    client.set_missing_host_key_policy(
        paramiko.AutoAddPolicy() if trust_new_host else paramiko.RejectPolicy()
    )
    client.connect(cfg.host, port=cfg.port, username=cfg.user, password=cfg.password,
                   look_for_keys=False, allow_agent=False, timeout=30)
    return client


def trust_host_key(cfg: SftpConfig | None = None) -> str:
    """Verbindet einmal, speichert den Host-Schlüssel und liefert den Fingerabdruck."""
    import base64
    import hashlib

    cfg = cfg or load_config()
    client = _client(cfg, trust_new_host=True)
    try:
        key = client.get_transport().get_remote_server_key()
        client.save_host_keys(str(KNOWN_HOSTS))
        fp = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
        return f"{key.get_name()} SHA256:{fp}"
    finally:
        client.close()


def list_remote(cfg: SftpConfig | None = None) -> dict[str, list[str]]:
    """Verbindungstest: Inhalt von Basis-, Katalog- und Bildverzeichnis."""
    cfg = cfg or load_config()
    client = _client(cfg)
    try:
        sftp = client.open_sftp()
        result = {}
        for d in (cfg.base_dir or ".", cfg.catalog_dir, cfg.image_dir):
            try:
                result[d] = sorted(sftp.listdir(d))
            except OSError as exc:
                result[d] = [f"<nicht lesbar: {exc}>"]
        return result
    finally:
        client.close()


def upload(files: list[tuple[Path, str]], cfg: SftpConfig | None = None) -> None:
    """Lädt (lokale Datei, Zielverzeichnis) hoch.

    Jede Datei wird erst als ``<name>.part`` geschrieben und dann umbenannt,
    damit Unite keine halb übertragenen Dateien verarbeitet.
    """
    cfg = cfg or load_config()
    if not cfg.enabled:
        raise RuntimeError("SEND_SFTP ist nicht 'true' - Upload gesperrt.")
    client = _client(cfg)
    try:
        sftp = client.open_sftp()
        for local, remote_dir in files:
            target = posixpath.join(remote_dir, local.name)
            tmp = target + ".part"
            log.info("SFTP: %s -> %s:%s", local.name, cfg.host, target)
            sftp.put(str(local), tmp, confirm=True)
            try:
                sftp.remove(target)
            except OSError:
                pass
            sftp.rename(tmp, target)
        log.info("SFTP: %d Datei(en) hochgeladen", len(files))
    finally:
        client.close()
