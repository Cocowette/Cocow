"""Envoi par Gmail (SMTP + mot de passe d'application). Les emails apparaissent dans « Envoyés »."""
from __future__ import annotations

import mimetypes
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

from .config import settings


class MailError(RuntimeError):
    pass


def build_message(sender: str, sender_name: str, to: str, subject: str, body: str,
                  attachment: Path | None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{sender_name} <{sender}>" if sender_name else sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    msg.set_content(body)
    if attachment:
        ctype, _ = mimetypes.guess_type(str(attachment))
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(attachment.read_bytes(), maintype=maintype, subtype=subtype, filename=attachment.name)
    return msg


def is_configured() -> bool:
    return bool(settings.gmail_address and settings.gmail_app_password)


def send(msg: EmailMessage) -> str:
    if not is_configured():
        raise MailError("Gmail n'est pas configuré (GMAIL_ADDRESS et GMAIL_APP_PASSWORD).")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as smtp:
            smtp.login(settings.gmail_address, settings.gmail_app_password)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        raise MailError("Gmail refuse la connexion : vérifie le mot de passe d'application.") from e
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"Échec de l'envoi : {e}") from e
    return msg["Message-ID"]
