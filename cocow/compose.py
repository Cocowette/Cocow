"""Rédaction : CV adapté (Word + PDF) et email, avec garde-fou contre les chiffres inventés."""
from __future__ import annotations

import re
import shutil
import subprocess
import unicodedata
from pathlib import Path
from typing import Optional

import docx
from pydantic import BaseModel, Field

from .llm import LLM, dumps


# ---------- Lecture du CV de base ----------

class BaseCV:
    """Repère dans le CV Word les paragraphes que l'outil a le droit de réécrire."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.doc = docx.Document(str(self.path))
        paras = self.doc.paragraphs
        texts = [p.text.strip() for p in paras]
        self.full_text = "\n".join(texts)
        self.title_idx = next(i for i, t in enumerate(texts) if t) + 1
        self.profile_idx = self._find(texts, ("profil",))
        self.skills_idx = self._find(texts, ("compétences clés", "competences cles", "compétences"))
        self.hook_idx = self.profile_idx + 1
        self.bullet_idxs = [i for i in range(self.hook_idx + 1, self.skills_idx) if texts[i]]
        self.skills_text_idx = self.skills_idx + 1
        self.skills = [s.strip() for s in re.split(r"\s*·\s*", texts[self.skills_text_idx]) if s.strip()]

    @staticmethod
    def _find(texts, names) -> int:
        for i, t in enumerate(texts):
            if t.lower() in names:
                return i
        raise ValueError(f"Section introuvable dans le CV : {names[0]}")

    @property
    def title(self) -> str:
        return self.doc.paragraphs[self.title_idx].text

    @property
    def hook(self) -> str:
        return self.doc.paragraphs[self.hook_idx].text

    @property
    def bullets(self) -> list[str]:
        return [self.doc.paragraphs[i].text for i in self.bullet_idxs]


def _set_text(paragraph, text: str) -> None:
    """Remplace le texte en gardant la mise en forme du premier morceau (police, gras, couleur)."""
    runs = paragraph.runs
    if not runs:
        paragraph.add_run(text)
        return
    runs[0].text = text
    for r in runs[1:]:
        r._element.getparent().remove(r._element)


# ---------- Garde-fou chiffres ----------

NUM_RE = re.compile(r"\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?")
IGNORED_NUMBERS = {str(n) for n in range(0, 32)} | {str(y) for y in range(2013, 2031)}


def _num_key(token: str) -> str:
    return re.sub(r"\D", "", token)


def unknown_numbers(text: str, *allowed_sources: str) -> list[str]:
    allowed = set()
    for src in allowed_sources:
        for tok in NUM_RE.findall(src or ""):
            allowed.add(_num_key(tok))
    bad = []
    for tok in NUM_RE.findall(text or ""):
        k = _num_key(tok)
        if k and k not in allowed and k not in IGNORED_NUMBERS:
            bad.append(tok.strip())
    return bad


# ---------- Génération ----------

class TailoredCV(BaseModel):
    titre: str = Field(description="Ligne de titre sous le nom, 6 à 12 mots")
    accroche: str = Field(description="Deux phrases maximum, adaptées à l'entreprise")
    puces: list[str] = Field(default_factory=list, description="Puces sous l'accroche ; vide = aucune (choix du candidat le 10/12)")
    competences: list[str] = Field(description="8 à 12 compétences choisies dans la liste fournie, les plus utiles d'abord")


class EmailDraft(BaseModel):
    objet: str
    corps: str = Field(description="Corps de l'email, de la salutation à la formule de politesse, sans signature")


SYSTEM = (
    "Tu écris des candidatures pour un candidat directeur marketing. Tu écris en français de Belgique, "
    "simplement, sans jargon ni formules creuses. Règle absolue : tu n'inventes aucun fait, aucun chiffre, "
    "aucun titre, aucune responsabilité. Tu n'utilises que le CV et les faits fournis."
)


def _context(profile: dict, opp: dict, contact: dict | None) -> str:
    kind = {"offre": "Réponse à une offre d'emploi", "signal": "Candidature spontanée liée à une actualité",
            "manuel": "Candidature spontanée"}[opp["kind"]]
    return f"""Type de candidature : {kind}
Entreprise : {opp["company"]} ({opp.get("location") or opp.get("company_city") or "lieu inconnu"})
Secteur : {opp.get("company_sector") or "inconnu"} · Effectif : {opp.get("company_size") or "inconnu"}
{"Offre" if opp["kind"] == "offre" else "Actualité"} : {opp["title"]}
Détail : {opp.get("summary") or ""}
Source : {opp.get("url") or "—"}
Destinataire : {(contact or {}).get("name") or "inconnu"} ({(contact or {}).get("role") or "rôle inconnu"})

Profil du candidat : {profile.get("profil", {}).get("resume", "").strip()}
Faits autorisés : {dumps(profile.get("profil", {}).get("faits", []))}
Pitch : {profile.get("profil", {}).get("pitch", "")}
Ton : {profile.get("redaction", {}).get("ton", "")}"""


def tailor_cv(llm: LLM, base: BaseCV, profile: dict, opp: dict) -> TailoredCV:
    prompt = f"""{_context(profile, opp, None)}

CV actuel :
{base.full_text}

Réécris uniquement le haut du CV pour cette entreprise, pour qu'il se lise en quelques secondes :
- titre (actuel : « {base.title} ») ;
- accroche de deux phrases maximum, qui dit pourquoi cette entreprise précisément ;
- puces : liste vide (aucun résultat chiffré de client en haut du CV) ;
- compétences : 8 à 12, recopiées mot pour mot dans cette liste, les plus utiles pour ce poste d'abord :
{dumps(base.skills)}
Ne change aucun chiffre. Ne dis jamais que le candidat dirige un département ou encadre une équipe."""
    cv = llm.structured(SYSTEM, prompt, TailoredCV)
    norm = {_norm(s): s for s in base.skills}
    cv.competences = [norm[_norm(c)] for c in cv.competences if _norm(c) in norm] or base.skills
    cv.puces = []
    return cv


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).strip().lower()


def write_email(llm: LLM, profile: dict, opp: dict, contact: dict | None, cv: TailoredCV) -> EmailDraft:
    rules = "\n".join(f"- {r}" for r in profile.get("redaction", {}).get("regles", []))
    prompt = f"""{_context(profile, opp, contact)}

Haut du CV envoyé en pièce jointe :
{cv.titre}
{cv.accroche}
{dumps(cv.puces)}

Écris l'email d'accompagnement du CV.
{rules}
- Salutation : « Bonjour Madame X, » ou « Bonjour Monsieur X, » si le nom est connu, sinon « Bonjour, ».
- Si c'est une réponse à une offre, cite l'intitulé exact dans l'objet.
- Si c'est une candidature spontanée liée à une actualité, parle de cette actualité avec tact, sans flatterie.
- Pas de signature (elle est ajoutée automatiquement)."""
    return llm.structured(SYSTEM, prompt, EmailDraft)


def check_numbers(base: BaseCV, profile: dict, opp: dict, *texts: str) -> list[str]:
    allowed = [base.full_text, dumps(profile.get("profil", {})), opp.get("summary") or "", opp.get("title") or "",
               opp.get("company") or "", profile.get("redaction", {}).get("signature", "")]
    warnings = []
    for t in texts:
        bad = unknown_numbers(t, *allowed)
        if bad:
            warnings.append("Chiffres absents du CV et du profil, à vérifier : " + ", ".join(sorted(set(bad))))
    return warnings


# ---------- Fichiers ----------

def safe_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:40] or "Entreprise"


def render_cv(base_path: str | Path, cv: TailoredCV, out_dir: Path, filename: str) -> Path:
    base = BaseCV(base_path)
    p = base.doc.paragraphs
    _set_text(p[base.title_idx], cv.titre)
    _set_text(p[base.hook_idx], cv.accroche)
    if cv.puces:
        for idx, text in zip(base.bullet_idxs, cv.puces):
            _set_text(p[idx], text)
    else:
        for idx in base.bullet_idxs:
            el = p[idx]._element
            el.getparent().remove(el)
    _set_text(p[base.skills_text_idx], " · ".join(cv.competences))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{filename}.docx"
    base.doc.save(str(out))
    return out


def to_pdf(docx_path: Path) -> Optional[Path]:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    try:
        subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", str(docx_path.parent),
                        str(docx_path)], check=True, capture_output=True, timeout=120)
    except (subprocess.SubprocessError, OSError):
        return None
    pdf = docx_path.with_suffix(".pdf")
    return pdf if pdf.exists() else None
