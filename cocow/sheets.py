"""Synchronisation facultative avec le Google Sheet de suivi (compte de service Google)."""
from __future__ import annotations

import logging
from datetime import datetime

from . import db
from .config import settings

log = logging.getLogger(__name__)
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def is_configured() -> bool:
    return bool(settings.sheet_id and settings.google_service_account_file)


def _service():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(settings.google_service_account_file, scopes=SCOPES)
    return build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets()


def append_application(company: str, poste: str, kind: str, contact: str, documents: str) -> None:
    """Ajoute une ligne dans l'onglet Candidatures (colonnes A à H ; la colonne I est une formule)."""
    if not is_configured():
        return
    row = [datetime.now().strftime("%d/%m/%Y"), company, poste,
           "Offre" if kind == "offre" else "Spontanée", "Email (outil)", contact, documents, "Envoyée"]
    _service().values().append(
        spreadsheetId=settings.sheet_id, range="Candidatures!A:H",
        valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS", body={"values": [row]},
    ).execute()


def import_existing(conn) -> int:
    """Marque comme déjà contactées les entreprises présentes dans l'onglet Candidatures."""
    if not is_configured():
        return 0
    values = _service().values().get(spreadsheetId=settings.sheet_id, range="Candidatures!B2:B").execute()
    n = 0
    for row in values.get("values", []):
        if row and row[0].strip():
            cid = db.upsert_company(conn, row[0].strip())
            conn.execute("UPDATE companies SET already_contacted = 1 WHERE id = ?", (cid,))
            n += 1
    return n
