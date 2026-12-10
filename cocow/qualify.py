"""Tri : chaque opportunité reçoit un score de 0 à 100 au regard des critères du candidat."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from . import db
from .llm import LLM, dumps


class Verdict(BaseModel):
    opportunity_id: int
    score: int = Field(description="0 à 100")
    decision: Literal["retenir", "ecarter"]
    reason: str = Field(description="Une ou deux phrases, en français, concrètes")
    sector: Optional[Literal["B2C", "B2B industriel", "Autre"]]
    size_fte: Optional[int]
    distance_km: Optional[int] = Field(description="Distance estimée depuis le centre de recherche")


class Verdicts(BaseModel):
    verdicts: list[Verdict]


SYSTEM = (
    "Tu tries des opportunités pour un candidat directeur marketing. Tu es exigeant : un score de 65 ou plus "
    "veut dire que ça vaut vraiment la peine d'envoyer un CV. Tu suis les critères à la lettre."
)


def _prompt(profile: dict, items: list[dict]) -> str:
    return f"""Critères du candidat :
{dumps(profile.get("criteres", {}))}

Résumé du candidat : {profile.get("profil", {}).get("resume", "").strip()}

Barème indicatif :
- Offre d'emploi : intitulé de direction marketing ou poste marketing senior rattaché à la direction (+), PME
  B2C ou B2B industriel (+), distance au-delà du rayon (écarter), agence de communication (écarter), poste
  junior ou d'exécution (écarter), grand groupe (-).
- Signal d'entreprise : un rachat, une levée de fonds ou une forte croissance dans une PME de la bonne taille
  et du bon secteur rend une candidature spontanée pertinente. Moins de {profile.get("criteres", {}).get("taille_min_etp", 10)}
  personnes : écarter. Une PME qui a déjà un responsable marketing reste une cible possible.

Opportunités à évaluer :
{dumps(items)}

Rends un verdict pour chaque opportunity_id."""


def qualify_pending(conn, llm: LLM, profile: dict, batch_size: int = 10) -> tuple[int, int]:
    """Évalue les opportunités au statut « nouvelle ». Renvoie (retenues, écartées)."""
    min_score = int(db.get_setting(conn, "min_score"))
    rows = conn.execute(
        """SELECT o.*, c.name AS company, c.excluded, c.already_contacted, c.exclusion_reason,
                  c.city AS company_city, c.sector AS company_sector, c.size_fte AS company_size
           FROM opportunities o JOIN companies c ON c.id = o.company_id
           WHERE o.status = 'nouvelle'"""
    ).fetchall()
    kept = dropped = 0
    to_ask = []
    for r in rows:
        if r["excluded"] or r["already_contacted"]:
            reason = r["exclusion_reason"] or "Déjà contactée (candidature en cours)"
            conn.execute(
                "UPDATE opportunities SET status = 'ecartee', score = 0, score_reason = ? WHERE id = ?",
                (reason, r["id"]),
            )
            dropped += 1
            continue
        to_ask.append(
            {
                "opportunity_id": r["id"],
                "type": r["kind"],
                "intitule": r["title"],
                "entreprise": r["company"],
                "lieu": r["location"] or r["company_city"],
                "resume": r["summary"],
                "secteur_connu": r["company_sector"],
                "effectif_connu": r["company_size"],
                "source": r["source"],
            }
        )
    for i in range(0, len(to_ask), batch_size):
        batch = to_ask[i : i + batch_size]
        result = llm.structured(SYSTEM, _prompt(profile, batch), Verdicts)
        known = {b["opportunity_id"] for b in batch}
        for v in result.verdicts:
            if v.opportunity_id not in known:
                continue
            keep = v.decision == "retenir" and v.score >= min_score
            conn.execute(
                "UPDATE opportunities SET score = ?, score_reason = ?, distance_km = ?, status = ? WHERE id = ?",
                (v.score, v.reason, v.distance_km, "qualifiee" if keep else "ecartee", v.opportunity_id),
            )
            opp = conn.execute("SELECT company_id FROM opportunities WHERE id = ?", (v.opportunity_id,)).fetchone()
            conn.execute(
                "UPDATE companies SET sector = COALESCE(sector, ?), size_fte = COALESCE(size_fte, ?) WHERE id = ?",
                (v.sector, v.size_fte, opp["company_id"]),
            )
            kept += keep
            dropped += not keep
    conn.commit()
    return kept, dropped
