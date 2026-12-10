"""Enchaînement : repérer, trier, préparer, puis envoyer (après validation ou en automatique)."""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import compose, contacts, db, discovery, mailer, qualify, sheets
from .config import load_profile, settings
from .llm import LLM, LLMError, get_llm

log = logging.getLogger(__name__)
_lock = threading.Lock()


def _opp(conn, opp_id: int) -> dict:
    row = conn.execute(
        """SELECT o.*, c.name AS company, c.city AS company_city, c.sector AS company_sector,
                  c.size_fte AS company_size, c.excluded, c.already_contacted
           FROM opportunities o JOIN companies c ON c.id = o.company_id WHERE o.id = ?""",
        (opp_id,),
    ).fetchone()
    if not row:
        raise ValueError(f"Opportunité {opp_id} introuvable")
    return dict(row)


def prepare(conn, opp_id: int, llm: LLM | None = None, profile: dict | None = None,
            fetcher: contacts.Fetcher | None = None) -> int:
    """Trouve le contact, adapte le CV, rédige l'email. Crée une candidature « à valider »."""
    llm = llm or get_llm()
    profile = profile or load_profile()
    opp = _opp(conn, opp_id)
    if opp["excluded"] or opp["already_contacted"]:
        raise ValueError(f"{opp['company']} est exclue ou déjà contactée.")
    existing = conn.execute(
        "SELECT id FROM applications WHERE company_id = ? AND status IN ('a_valider','envoyee')", (opp["company_id"],)
    ).fetchone()
    if existing:
        return existing["id"]

    found = contacts.find_contacts(conn, llm, opp["company_id"], profile, apply_email=opp.get("apply_email"),
                                   fetcher=fetcher)
    best = found[0] if found else None
    contact_row = None
    if best:
        contact_row = conn.execute("SELECT * FROM contacts WHERE company_id = ? AND email = ?",
                                   (opp["company_id"], best["email"])).fetchone()

    base_path = profile["candidat"]["cv_base_path"]
    base = compose.BaseCV(base_path)
    cv = compose.tailor_cv(llm, base, profile, opp)
    draft = compose.write_email(llm, profile, opp, best, cv)

    cand = profile.get("candidat", {})
    fname = f"CV_{compose.safe_name(cand.get('prenom', ''))}_{compose.safe_name(cand.get('nom', ''))}_{compose.safe_name(opp['company'])}"
    docx_path = compose.render_cv(base_path, cv, settings.output_dir, fname)
    pdf_path = compose.to_pdf(docx_path)

    warnings = compose.check_numbers(base, profile, opp, cv.accroche, " ".join(cv.puces), draft.objet, draft.corps)
    if not best:
        warnings.append("Aucune adresse trouvée : ajoute-la à la main.")
    elif best["confidence"] == "generique":
        warnings.append("Seule une adresse générique a été trouvée (type info@).")
    elif best["confidence"].startswith("format_confirme"):
        warnings.append(f"Adresse déduite, non publiée : {best.get('note') or ''}")

    signature = profile.get("redaction", {}).get("signature", "").strip()
    body = draft.corps.strip() + ("\n\n" + signature if signature else "")
    cur = conn.execute(
        """INSERT INTO applications(opportunity_id, company_id, contact_id, to_email, subject, body, cv_path,
           warnings, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'a_valider', ?)""",
        (opp_id, opp["company_id"], contact_row["id"] if contact_row else None, best["email"] if best else None,
         draft.objet, body, str(pdf_path or docx_path), "\n".join(warnings) or None, db.now()),
    )
    conn.execute("UPDATE opportunities SET status = 'preparee' WHERE id = ?", (opp_id,))
    conn.commit()
    return cur.lastrowid


def sends_today(conn) -> int:
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    return conn.execute("SELECT COUNT(*) FROM applications WHERE status = 'envoyee' AND sent_at >= ?",
                        (start,)).fetchone()[0]


def send_application(conn, app_id: int, profile: dict | None = None) -> str:
    profile = profile or load_profile()
    app = conn.execute(
        """SELECT a.*, c.name AS company, c.already_contacted, c.excluded, o.kind, o.title,
                  ct.name AS contact_name
           FROM applications a JOIN companies c ON c.id = a.company_id
           JOIN opportunities o ON o.id = a.opportunity_id LEFT JOIN contacts ct ON ct.id = a.contact_id
           WHERE a.id = ?""",
        (app_id,),
    ).fetchone()
    if not app:
        raise ValueError("Candidature introuvable")
    if app["status"] == "envoyee":
        raise ValueError("Cette candidature est déjà partie.")
    if app["excluded"] or app["already_contacted"]:
        raise ValueError(f"{app['company']} est exclue ou déjà contactée : envoi bloqué.")
    if not app["to_email"] or not contacts.EMAIL_RE.fullmatch(app["to_email"]):
        raise ValueError("Adresse du destinataire manquante ou invalide.")
    max_day = int(db.get_setting(conn, "max_sends_per_day"))
    if sends_today(conn) >= max_day:
        raise ValueError(f"Plafond de {max_day} envois par jour atteint.")
    cand = profile.get("candidat", {})
    attachment = Path(app["cv_path"]) if app["cv_path"] and Path(app["cv_path"]).exists() else None
    msg = mailer.build_message(settings.gmail_address or cand.get("email", ""),
                               f"{cand.get('prenom', '')} {cand.get('nom', '')}".strip(),
                               app["to_email"], app["subject"], app["body"], attachment)
    try:
        message_id = mailer.send(msg)
    except mailer.MailError as e:
        conn.execute("UPDATE applications SET status = 'erreur', error = ? WHERE id = ?", (str(e), app_id))
        conn.commit()
        raise
    conn.execute("UPDATE applications SET status = 'envoyee', sent_at = ?, message_id = ?, error = NULL WHERE id = ?",
                 (db.now(), message_id, app_id))
    conn.execute("UPDATE opportunities SET status = 'envoyee' WHERE id = ?", (app["opportunity_id"],))
    conn.execute("UPDATE companies SET already_contacted = 1 WHERE id = ?", (app["company_id"],))
    conn.commit()
    try:
        sheets.append_application(app["company"], app["title"] if app["kind"] == "offre" else "Directeur marketing",
                                  app["kind"], f"{app['contact_name'] or ''} {app['to_email']}".strip(),
                                  attachment.name if attachment else "")
    except Exception as e:  # noqa: BLE001 - le suivi ne doit pas faire échouer l'envoi
        log.warning("Google Sheet non mis à jour : %s", e)
    return message_id


def auto_eligible(conn, app_id: int) -> tuple[bool, str]:
    app = conn.execute(
        """SELECT a.*, o.score, ct.confidence FROM applications a JOIN opportunities o ON o.id = a.opportunity_id
           LEFT JOIN contacts ct ON ct.id = a.contact_id WHERE a.id = ?""", (app_id,)).fetchone()
    if app["warnings"]:
        return False, "avertissements à relire"
    if not app["confidence"]:
        return False, "pas de contact"
    allow_pattern = db.get_setting(conn, "auto_allow_pattern_emails") == "1"
    if not contacts.auto_send_allowed(app["confidence"], allow_pattern):
        return False, f"adresse « {contacts.CONF_LABELS.get(app['confidence'], app['confidence'])} »"
    if (app["score"] or 0) < int(db.get_setting(conn, "min_score")):
        return False, "score trop bas"
    return True, ""


def run(conn, llm: LLM | None = None, profile: dict | None = None, today: date | None = None,
        fetcher: contacts.Fetcher | None = None) -> int:
    """Passage complet. Renvoie l'id du passage (journal consultable dans l'interface)."""
    if not _lock.acquire(blocking=False):
        raise RuntimeError("Un passage est déjà en cours.")
    try:
        llm = llm or get_llm()
        profile = profile or load_profile()
        run_id = conn.execute("INSERT INTO runs(started_at) VALUES (?)", (db.now(),)).lastrowid
        conn.commit()
        say = lambda m: db.log_run(conn, run_id, m)  # noqa: E731
        db.sync_exclusions(conn, profile)
        try:
            n = sheets.import_existing(conn)
            if n:
                say(f"{n} candidatures existantes lues dans le Google Sheet.")
        except Exception as e:  # noqa: BLE001
            say(f"Google Sheet illisible : {e}")
        for label, fn, saver in (("Offres d'emploi", discovery.discover_offers, discovery.save_offers),
                                 ("Entreprises à signaux", discovery.discover_signals, discovery.save_signals)):
            try:
                items = fn(llm, profile, today)
                say(f"{label} : {len(items)} trouvées, {saver(conn, items)} nouvelles.")
            except LLMError as e:
                say(f"{label} : recherche impossible ({e}).")
            conn.commit()
        try:
            kept, dropped = qualify.qualify_pending(conn, llm, profile)
            say(f"Tri : {kept} retenues, {dropped} écartées.")
        except LLMError as e:
            say(f"Tri impossible : {e}")
        limit = int(db.get_setting(conn, "max_prepare_per_run"))
        todo = conn.execute(
            "SELECT id FROM opportunities WHERE status = 'qualifiee' ORDER BY score DESC LIMIT ?", (limit,)
        ).fetchall()
        for row in todo:
            try:
                app_id = prepare(conn, row["id"], llm, profile, fetcher)
                say(f"Candidature préparée (n° {app_id}).")
            except Exception as e:  # noqa: BLE001
                say(f"Préparation impossible pour l'opportunité {row['id']} : {e}")
        if db.get_setting(conn, "send_mode") == "auto":
            for row in conn.execute("SELECT id FROM applications WHERE status = 'a_valider' ORDER BY id").fetchall():
                ok, why = auto_eligible(conn, row["id"])
                if not ok:
                    say(f"Candidature {row['id']} laissée à valider : {why}.")
                    continue
                try:
                    send_application(conn, row["id"], profile)
                    say(f"Candidature {row['id']} envoyée automatiquement.")
                except (ValueError, mailer.MailError) as e:
                    say(f"Envoi automatique arrêté : {e}")
                    break
        conn.execute("UPDATE runs SET finished_at = ? WHERE id = ?", (db.now(), run_id))
        conn.commit()
        return run_id
    finally:
        _lock.release()


def followups_due(conn, days: int = 7) -> list:
    limit = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    return conn.execute(
        """SELECT a.*, c.name AS company FROM applications a JOIN companies c ON c.id = a.company_id
           WHERE a.status = 'envoyee' AND a.sent_at <= ? ORDER BY a.sent_at""", (limit,)).fetchall()
