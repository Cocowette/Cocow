"""Repérage : offres d'emploi pertinentes et entreprises à signaux (rachat, levée de fonds, croissance)."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

from . import db
from .llm import LLM, dumps

SYSTEM = (
    "Tu es un chargé de recherche pour un candidat à un poste de directeur marketing en Belgique francophone. "
    "Tu cherches sur le web des informations récentes et vérifiables. Tu cites toujours l'URL exacte de la "
    "source. Tu n'inventes jamais une offre, une entreprise, un chiffre ou une URL : si tu n'as pas trouvé, "
    "tu ne l'écris pas."
)


class FoundOffer(BaseModel):
    title: str
    company: str = Field(description="Entreprise qui recrute ; nom du cabinet si le client n'est pas nommé")
    via_recruiter: bool = Field(description="Vrai si l'offre est publiée par un cabinet ou une agence d'intérim")
    city: str
    url: str
    published: Optional[str] = Field(description="Date de publication AAAA-MM-JJ si connue")
    summary: str
    apply_email: Optional[str] = Field(description="Adresse email de candidature écrite dans l'offre, sinon null")
    company_website: Optional[str]


class FoundOffers(BaseModel):
    offers: list[FoundOffer]


class FoundSignal(BaseModel):
    company: str
    signal_type: Literal["rachat", "levee_de_fonds", "croissance_effectifs", "expansion", "nouveau_dirigeant", "autre"]
    summary: str = Field(description="Ce qui s'est passé, en une ou deux phrases, avec les chiffres de la source")
    url: str
    published: Optional[str] = Field(description="AAAA-MM-JJ si connue")
    city: Optional[str]
    sector: Optional[str]
    size_fte: Optional[int] = Field(description="Effectif approximatif si la source le donne")
    company_website: Optional[str]


class FoundSignals(BaseModel):
    signals: list[FoundSignal]


def _criteria(profile: dict) -> str:
    c = profile.get("criteres", {})
    return dumps(c)


def jobs_prompt(profile: dict, today: date) -> str:
    c = profile.get("criteres", {})
    return f"""Nous sommes le {today.isoformat()}.
Cherche les offres d'emploi publiées ces 30 derniers jours qui correspondent à ce profil :
{_criteria(profile)}

Intitulés à chercher (et proches) : {", ".join(c.get("intitules", []))}.
Zone : {c.get("ville_centre", "Liège")} et {c.get("rayon_km", 50)} km autour (Verviers, Huy, Herve, Seraing,
Herstal, Waremme, Eupen, Spa, Malmedy, Hasselt et Maastricht en limite, Namur en limite).
Sites à parcourir en priorité : leforem.be, jobijoba.be, be.jooble.org, be.indeed.com, michaelpage.be,
hays.be, roberthalf.be, pagepersonnel.be, select-jobs.be, references.be (Le Soir), linkedin.com/jobs,
ainsi que les pages carrières de PME de la région.
Élargis aux postes de marketing manager senior ou responsable marketing et communication s'ils sont dans une
PME et rattachés à la direction. Écarte les stages, postes juniors, postes d'exécution (community manager,
graphiste) et les agences de communication.

Pour chaque offre, donne : intitulé, entreprise (ou cabinet si le client n'est pas nommé), ville, URL exacte
de l'offre, date de publication, résumé en deux phrases (taille de l'entreprise, secteur, salaire si
indiqué), adresse email de candidature si elle est écrite dans l'offre, site de l'entreprise.
Donne au maximum 15 offres, les plus pertinentes d'abord."""


def signals_prompt(profile: dict, today: date) -> str:
    c = profile.get("criteres", {})
    lo, hi = c.get("taille_ideale_spontanee", [10, 80])
    return f"""Nous sommes le {today.isoformat()}.
Cherche des entreprises situées à moins de {c.get("rayon_km", 50)} km de {c.get("ville_centre", "Liège")} qui ont
connu ces 6 derniers mois un événement qui rend probable un besoin en direction marketing :
- rachat, reprise, changement d'actionnaire, entrée d'un fonds ;
- levée de fonds ou financement (Wallonie Entreprendre, Noshaq, invest, business angels) ;
- croissance régulière des effectifs, recrutements en série, nouvelle usine, nouveau site, export ;
- nouveau CEO ou nouveau directeur général ;
- lancement d'une marque ou d'une nouvelle gamme B2C.
Cible : secteurs {", ".join(c.get("secteurs", []))}, idéalement {lo} à {hi} personnes (jamais moins de
{c.get("taille_min_etp", 10)}). Écarte les agences de communication, les grands groupes et les entreprises en faillite.
Sources utiles : lecho.be, trends.levif.be (Gazelles), lameuse.be / sudinfo.be, lavenir.net, rtbf.be,
ccimag.be (CCI Liège-Verviers-Namur), noshaq.be, wallonie-entreprendre.be, gre-liege.be, spi.be,
lesoir.be, et les communiqués des entreprises.

Pour chaque entreprise : nom, type de signal, ce qui s'est passé (avec chiffres), URL exacte de la source,
date, ville, secteur, effectif approximatif si la source le donne, site web.
Donne au maximum 15 entreprises, les plus prometteuses d'abord."""


def _to_structured(llm: LLM, research_text: str, schema, what: str):
    return llm.structured(
        "Tu convertis une note de recherche en JSON. Tu ne gardes que les éléments qui ont une URL source "
        "explicite dans la note. Tu n'ajoutes rien qui n'est pas dans la note.",
        f"Note de recherche ({what}) :\n\n{research_text}",
        schema,
    )


def discover_offers(llm: LLM, profile: dict, today: date | None = None) -> list[FoundOffer]:
    today = today or date.today()
    text = llm.research(SYSTEM, jobs_prompt(profile, today))
    return _to_structured(llm, text, FoundOffers, "offres d'emploi").offers


def discover_signals(llm: LLM, profile: dict, today: date | None = None) -> list[FoundSignal]:
    today = today or date.today()
    text = llm.research(SYSTEM, signals_prompt(profile, today))
    return _to_structured(llm, text, FoundSignals, "signaux d'entreprises").signals


def _valid_url(url: str | None) -> bool:
    return bool(url) and url.startswith(("http://", "https://"))


def save_offers(conn, offers: list[FoundOffer]) -> int:
    added = 0
    for o in offers:
        if not _valid_url(o.url):
            continue
        if conn.execute("SELECT 1 FROM opportunities WHERE url = ?", (o.url,)).fetchone():
            continue
        cid = db.upsert_company(conn, o.company, website=o.company_website, city=o.city)
        conn.execute(
            """INSERT INTO opportunities(kind, company_id, title, url, source, summary, published, location,
               apply_email, created_at) VALUES ('offre', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (cid, o.title, o.url, "cabinet" if o.via_recruiter else "offre directe", o.summary,
             o.published, o.city, o.apply_email, db.now()),
        )
        added += 1
    return added


SIGNAL_LABELS = {
    "rachat": "Rachat ou reprise",
    "levee_de_fonds": "Levée de fonds",
    "croissance_effectifs": "Croissance des effectifs",
    "expansion": "Expansion",
    "nouveau_dirigeant": "Nouveau dirigeant",
    "autre": "Autre signal",
}


def save_signals(conn, signals: list[FoundSignal]) -> int:
    added = 0
    for s in signals:
        if not _valid_url(s.url):
            continue
        if conn.execute("SELECT 1 FROM opportunities WHERE url = ?", (s.url,)).fetchone():
            continue
        cid = db.upsert_company(
            conn, s.company, website=s.company_website, city=s.city, sector=s.sector, size_fte=s.size_fte
        )
        # Un seul signal ouvert par entreprise : on n'empile pas les doublons.
        if conn.execute(
            "SELECT 1 FROM opportunities WHERE company_id = ? AND kind = 'signal' AND status IN ('nouvelle','qualifiee','preparee')",
            (cid,),
        ).fetchone():
            continue
        conn.execute(
            """INSERT INTO opportunities(kind, company_id, title, url, source, summary, signal_type, published,
               location, created_at) VALUES ('signal', ?, ?, ?, 'actualité', ?, ?, ?, ?, ?)""",
            (cid, SIGNAL_LABELS.get(s.signal_type, "Signal"), s.url, s.summary, s.signal_type,
             s.published, s.city, db.now()),
        )
        added += 1
    return added


def add_manual(conn, company: str, website: str | None, reason: str) -> int:
    cid = db.upsert_company(conn, company, website=website or None)
    cur = conn.execute(
        """INSERT INTO opportunities(kind, company_id, title, source, summary, created_at)
           VALUES ('manuel', ?, 'Candidature spontanée', 'ajout manuel', ?, ?)""",
        (cid, reason, db.now()),
    )
    return cur.lastrowid
