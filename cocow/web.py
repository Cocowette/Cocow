"""Interface web : tableau de bord, opportunités, file de validation, historique, réglages."""
from __future__ import annotations

import logging
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import contacts, db, discovery, mailer, pipeline, sheets
from .config import load_profile, settings

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.globals["CONF_LABELS"] = contacts.CONF_LABELS
templates.env.filters["date_fr"] = lambda s: (
    datetime.fromisoformat(s).astimezone(ZoneInfo(settings.timezone)).strftime("%d/%m/%Y %H:%M") if s else ""
)
security = HTTPBasic(auto_error=False)


def auth(credentials: HTTPBasicCredentials | None = Depends(security)):
    if not settings.app_password:
        return
    ok = credentials and secrets.compare_digest(credentials.password.encode(), settings.app_password.encode())
    if not ok:
        raise HTTPException(401, "Mot de passe requis", headers={"WWW-Authenticate": "Basic"})


app = FastAPI(title="Cocow — candidatures", dependencies=[Depends(auth)])
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")


def conn_dep():
    with db.session() as conn:
        yield conn


def flash(url: str, msg: str) -> RedirectResponse:
    from urllib.parse import quote

    sep = "&" if "?" in url else "?"
    return RedirectResponse(f"{url}{sep}msg={quote(msg)}", status_code=303)


def _bg(fn, *args):
    def job():
        with db.session() as conn:
            try:
                fn(conn, *args)
            except Exception:  # noqa: BLE001
                log.exception("Tâche de fond en échec")
    threading.Thread(target=job, daemon=True).start()


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, conn=Depends(conn_dep), msg: str = ""):
    counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) n FROM applications GROUP BY status")}
    opp_counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) n FROM opportunities GROUP BY status")}
    last_run = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    return templates.TemplateResponse(request, "dashboard.html", dict(
        counts=counts, opp_counts=opp_counts, last_run=last_run, msg=msg,
        followups=pipeline.followups_due(conn), sends_today=pipeline.sends_today(conn),
        mode=db.get_setting(conn, "send_mode"), max_day=db.get_setting(conn, "max_sends_per_day"),
        gmail_ok=mailer.is_configured(), sheet_ok=sheets.is_configured(),
        profile_ok=settings.profile_path.name == "profil.toml",
        cv_ok=Path(load_profile()["candidat"]["cv_base_path"]).exists(),
    ))


@app.post("/run")
def run_now():
    _bg(pipeline.run)
    return flash("/", "Recherche lancée. Recharge la page dans quelques minutes pour voir le journal.")


@app.get("/opportunites", response_class=HTMLResponse)
def opportunities(request: Request, conn=Depends(conn_dep), statut: str = "qualifiee", msg: str = ""):
    rows = conn.execute(
        """SELECT o.*, c.name AS company, c.size_fte, c.sector, c.website FROM opportunities o
           JOIN companies c ON c.id = o.company_id WHERE (? = 'toutes' OR o.status = ?)
           ORDER BY COALESCE(o.score, -1) DESC, o.id DESC LIMIT 300""", (statut, statut)).fetchall()
    return templates.TemplateResponse(request, "opportunities.html", dict(rows=rows, statut=statut, msg=msg))


@app.post("/opportunites/{opp_id}/preparer")
def prepare_opp(opp_id: int):
    _bg(pipeline.prepare, opp_id)
    return flash("/file", "Préparation lancée (contact, CV, email). Elle apparaîtra ici dans une à deux minutes.")


@app.post("/opportunites/{opp_id}/ecarter")
def drop_opp(opp_id: int, conn=Depends(conn_dep)):
    conn.execute("UPDATE opportunities SET status = 'ecartee', score_reason = COALESCE(score_reason, '') || ' (écartée à la main)' WHERE id = ?", (opp_id,))
    return flash("/opportunites", "Opportunité écartée.")


@app.post("/opportunites/{opp_id}/retenir")
def keep_opp(opp_id: int, conn=Depends(conn_dep)):
    conn.execute("UPDATE opportunities SET status = 'qualifiee' WHERE id = ?", (opp_id,))
    return flash("/opportunites", "Opportunité retenue.")


@app.post("/entreprises")
def add_company(company: str = Form(...), website: str = Form(""), reason: str = Form(""), conn=Depends(conn_dep)):
    existing = db.find_company(conn, company)
    if existing and (existing["excluded"] or existing["already_contacted"]):
        return flash("/opportunites", f"{existing['name']} est exclue ou déjà contactée.")
    opp_id = discovery.add_manual(conn, company, website, reason)
    conn.execute("UPDATE opportunities SET status = 'qualifiee', score = 70, score_reason = 'Ajoutée à la main' WHERE id = ?", (opp_id,))
    return flash("/opportunites", f"{company} ajoutée. Clique sur « Préparer » pour lancer la candidature.")


def _apps(conn, where: str, args=()):
    return conn.execute(
        f"""SELECT a.*, c.name AS company, o.kind, o.title, o.url, o.score, o.score_reason, o.summary,
                   ct.name AS contact_name, ct.role AS contact_role, ct.confidence, ct.source_url AS contact_source,
                   ct.note AS contact_note
            FROM applications a JOIN companies c ON c.id = a.company_id JOIN opportunities o ON o.id = a.opportunity_id
            LEFT JOIN contacts ct ON ct.id = a.contact_id WHERE {where} ORDER BY a.id DESC""", args).fetchall()


@app.get("/file", response_class=HTMLResponse)
def queue(request: Request, conn=Depends(conn_dep), msg: str = ""):
    apps = _apps(conn, "a.status IN ('a_valider', 'erreur')")
    others = {a["id"]: conn.execute("SELECT * FROM contacts WHERE company_id = ? ORDER BY id", (a["company_id"],)).fetchall()
              for a in apps}
    eligible = {a["id"]: pipeline.auto_eligible(conn, a["id"]) for a in apps}
    return templates.TemplateResponse(request, "queue.html", dict(
        apps=apps, others=others, eligible=eligible, msg=msg, gmail_ok=mailer.is_configured()))


@app.post("/file/{app_id}")
def update_app(app_id: int, action: str = Form(...), to_email: str = Form(""), subject: str = Form(""),
               body: str = Form(""), conn=Depends(conn_dep)):
    if action in ("save", "send"):
        conn.execute("UPDATE applications SET to_email = ?, subject = ?, body = ?, warnings = NULL WHERE id = ?",
                     (to_email.strip(), subject.strip(), body, app_id))
        conn.commit()
    if action == "reject":
        conn.execute("UPDATE applications SET status = 'rejetee' WHERE id = ?", (app_id,))
        return flash("/file", "Candidature rejetée.")
    if action == "send":
        try:
            pipeline.send_application(conn, app_id)
        except (ValueError, mailer.MailError) as e:
            return flash("/file", f"Pas envoyée : {e}")
        return flash("/file", "Envoyée. Elle est dans tes « Envoyés » Gmail.")
    return flash("/file", "Modifications enregistrées.")


@app.get("/cv/{app_id}")
def download_cv(app_id: int, conn=Depends(conn_dep), fmt: str = ""):
    row = conn.execute("SELECT cv_path FROM applications WHERE id = ?", (app_id,)).fetchone()
    if not row or not row["cv_path"]:
        raise HTTPException(404)
    path = Path(row["cv_path"])
    if fmt == "docx":
        path = path.with_suffix(".docx")
    if not path.exists() or settings.output_dir.resolve() not in path.resolve().parents:
        raise HTTPException(404)
    return FileResponse(path, filename=path.name)


@app.get("/envoyees", response_class=HTMLResponse)
def sent(request: Request, conn=Depends(conn_dep)):
    return templates.TemplateResponse(request, "sent.html", dict(apps=_apps(conn, "a.status IN ('envoyee','rejetee')")))


@app.get("/reglages", response_class=HTMLResponse)
def settings_page(request: Request, conn=Depends(conn_dep), msg: str = ""):
    values = {k: db.get_setting(conn, k) for k in db.DEFAULT_SETTINGS}
    excluded = conn.execute("SELECT * FROM companies WHERE excluded = 1 OR already_contacted = 1 ORDER BY name").fetchall()
    runs = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 10").fetchall()
    return templates.TemplateResponse(request, "settings.html", dict(values=values, excluded=excluded, runs=runs, msg=msg))


@app.post("/reglages")
def save_settings(request: Request, send_mode: str = Form(...), max_sends_per_day: int = Form(...),
                  min_score: int = Form(...), max_prepare_per_run: int = Form(...), daily_run_time: str = Form(...),
                  daily_run_enabled: str = Form("0"), auto_allow_pattern_emails: str = Form("0"),
                  conn=Depends(conn_dep)):
    if send_mode not in ("validation", "auto"):
        raise HTTPException(400)
    for k, v in dict(send_mode=send_mode, max_sends_per_day=max(0, min(max_sends_per_day, 20)),
                     min_score=max(0, min(min_score, 100)), max_prepare_per_run=max(0, min(max_prepare_per_run, 20)),
                     daily_run_time=daily_run_time, daily_run_enabled=daily_run_enabled,
                     auto_allow_pattern_emails=auto_allow_pattern_emails).items():
        db.set_setting(conn, k, str(v))
    return flash("/reglages", "Réglages enregistrés.")


@app.post("/reglages/exclure")
def exclude(company: str = Form(...), reason: str = Form(""), conn=Depends(conn_dep)):
    cid = db.upsert_company(conn, company)
    conn.execute("UPDATE companies SET excluded = 1, exclusion_reason = ? WHERE id = ?", (reason or "Exclue à la main", cid))
    conn.execute("UPDATE opportunities SET status = 'ecartee' WHERE company_id = ? AND status IN ('nouvelle','qualifiee')", (cid,))
    return flash("/reglages", f"{company} ne sera jamais contactée.")


# ---------- Passage quotidien ----------

def _scheduler():
    while True:
        try:
            now = datetime.now(ZoneInfo(settings.timezone))
            with db.session() as conn:
                due = (db.get_setting(conn, "daily_run_enabled") == "1"
                       and now.strftime("%H:%M") >= db.get_setting(conn, "daily_run_time")
                       and db.get_setting(conn, "last_daily_run") != now.date().isoformat())
                if due:
                    db.set_setting(conn, "last_daily_run", now.date().isoformat())
                    conn.commit()
                    pipeline.run(conn)
        except Exception:  # noqa: BLE001
            log.exception("Passage quotidien en échec")
        time.sleep(60)


@app.on_event("startup")
def _startup():
    with db.session() as conn:
        db.sync_exclusions(conn, load_profile())
    threading.Thread(target=_scheduler, daemon=True).start()
