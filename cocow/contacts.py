"""Trouver le bon destinataire (CEO ou RH) avec une adresse vérifiée.

Règles :
- une adresse n'est « vérifiée » que si on l'a lue nous-mêmes sur une page web (site de l'entreprise,
  offre d'emploi, article) ;
- une adresse « format confirmé » est construite à partir du nom d'une personne et du format d'adresse
  observé sur au moins une autre adresse nominative vérifiée du même domaine ;
- on évite info@, contact@... sauf en dernier recours, et jamais en envoi automatique.
"""
from __future__ import annotations

import html as htmllib
import re
import unicodedata
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from . import db
from .llm import LLM

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
OBFUSCATED_RE = re.compile(
    r"([A-Za-z0-9._%+\-]+)\s*(?:\[at\]|\(at\)|\{at\}| at |\[arobase\]|\(arobase\))\s*([A-Za-z0-9.\-]+)\s*(?:\[dot\]|\(dot\)|\.| dot | point )\s*([A-Za-z]{2,})",
    re.I,
)
PAGE_HINTS = ("contact", "mention", "legal", "about", "propos", "equipe", "team", "qui-sommes", "societe",
              "entreprise", "job", "carriere", "career", "recrut", "emploi", "impressum", "privacy", "vie-privee")
RH_PREFIXES = ("jobs", "job", "rh", "hr", "recrutement", "recruitment", "careers", "carrieres", "emploi", "talent")
DECISION_RE = re.compile(r"\b(ceo|administrat\w* d[ée]l[ée]gu|directeur g[ée]n[ée]ral|directrice g[ée]n[ée]rale|g[ée]rant|fondat\w*|founder|managing director|patron|owner|propri[ée]taire|pr[ée]sident)", re.I)
RH_RE = re.compile(r"\b(rh|hr|ressources humaines|human resources|talent|recrut\w*|people)\b", re.I)
IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")

HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
           "Accept-Language": "fr-BE,fr;q=0.9,en;q=0.6"}


# ---------- Extraction ----------

def decode_cfemail(hexstr: str) -> str:
    """Décode une adresse protégée par Cloudflare (attribut data-cfemail)."""
    key = int(hexstr[:2], 16)
    return "".join(chr(int(hexstr[i : i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))


def extract_emails(page_html: str) -> set[str]:
    found: set[str] = set()
    soup = BeautifulSoup(page_html, "html.parser")
    for el in soup.select("[data-cfemail]"):
        try:
            found.add(decode_cfemail(el["data-cfemail"]))
        except (ValueError, KeyError):
            pass
    for a in soup.select("a[href^='mailto:']"):
        addr = a["href"][7:].split("?")[0]
        found.add(htmllib.unescape(addr))
    text = soup.get_text(" ")
    found.update(EMAIL_RE.findall(text))
    for user, dom, tld in OBFUSCATED_RE.findall(text):
        found.add(f"{user}@{dom}.{tld}")
    cleaned = set()
    for e in found:
        e = e.strip().strip(".").lower()
        if EMAIL_RE.fullmatch(e) and not e.endswith(IMG_EXT) and "example" not in e:
            cleaned.add(e)
    return cleaned


def domain_of(url_or_email: str) -> str:
    if "@" in url_or_email and "//" not in url_or_email:
        return url_or_email.split("@", 1)[1].lower()
    host = urlparse(url_or_email if "//" in url_or_email else f"https://{url_or_email}").hostname or ""
    return host.lower().removeprefix("www.")


# ---------- Web ----------

class Fetcher:
    def __init__(self, timeout: float = 15.0):
        self.client = httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=True)
        self.cache: dict[str, str] = {}

    def get(self, url: str) -> str:
        if url in self.cache:
            return self.cache[url]
        try:
            r = self.client.get(url)
            text = r.text if r.status_code < 400 and "html" in r.headers.get("content-type", "html") else ""
        except httpx.HTTPError:
            text = ""
        self.cache[url] = text
        return text


def crawl_site(fetcher: Fetcher, website: str, max_pages: int = 12) -> dict[str, set[str]]:
    """Parcourt les pages utiles d'un site. Renvoie {url: adresses trouvées}."""
    if not website.startswith("http"):
        website = "https://" + website
    base = domain_of(website)
    home = fetcher.get(website)
    results: dict[str, set[str]] = {}
    if home:
        results[website] = extract_emails(home)
    candidates: list[str] = []
    if home:
        for a in BeautifulSoup(home, "html.parser").select("a[href]"):
            url = urljoin(website, a["href"]).split("#")[0]
            if domain_of(url) == base and any(h in url.lower() for h in PAGE_HINTS):
                candidates.append(url)
    sitemap = fetcher.get(urljoin(website, "/sitemap.xml"))
    for loc in re.findall(r"<loc>(.*?)</loc>", sitemap or ""):
        if domain_of(loc) == base and any(h in loc.lower() for h in PAGE_HINTS) and not loc.endswith(".xml"):
            candidates.append(loc)
    for path in ("/contact", "/mentions-legales", "/jobs", "/emploi", "/a-propos"):
        candidates.append(urljoin(website, path))
    seen = set(results)
    for url in candidates:
        if len(results) >= max_pages:
            break
        if url in seen:
            continue
        seen.add(url)
        page = fetcher.get(url)
        if page:
            results[url] = extract_emails(page)
    return results


def has_mx(domain: str) -> Optional[bool]:
    try:
        import dns.resolver

        return bool(dns.resolver.resolve(domain, "MX", lifetime=5))
    except ImportError:
        return None
    except Exception:  # noqa: BLE001 - NXDOMAIN, pas de MX, délai...
        return False


# ---------- Formats d'adresse ----------

def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z\-]", "", s.replace(" ", "-"))


def split_name(full: str) -> tuple[str, str]:
    parts = [p for p in re.split(r"\s+", full.strip()) if p]
    if len(parts) < 2:
        return _slug(full), ""
    return _slug(parts[0]), _slug("".join(parts[1:]))


PATTERNS = {
    "prenom.nom": lambda p, n: f"{p}.{n}",
    "prenom": lambda p, n: p,
    "p.nom": lambda p, n: f"{p[:1]}.{n}",
    "pnom": lambda p, n: f"{p[:1]}{n}",
    "prenomnom": lambda p, n: f"{p}{n}",
    "nom.prenom": lambda p, n: f"{n}.{p}",
    "nom": lambda p, n: n,
    "prenom-nom": lambda p, n: f"{p}-{n}",
    "prenom_nom": lambda p, n: f"{p}_{n}",
}


def detect_pattern(full_name: str, email: str) -> Optional[str]:
    p, n = split_name(full_name)
    if not p or not n:
        return None
    local = email.split("@")[0].lower()
    for name, fn in PATTERNS.items():
        if fn(p, n) == local or fn(p, n.replace("-", "")) == local:
            return name
    return None


def apply_pattern(pattern: str, full_name: str, domain: str) -> Optional[str]:
    p, n = split_name(full_name)
    if not p or not n or pattern not in PATTERNS:
        return None
    return f"{PATTERNS[pattern](p, n.replace('-', ''))}@{domain}"


# ---------- Recherche des personnes ----------

class Person(BaseModel):
    name: str
    role: str
    email: Optional[str] = Field(description="Adresse email trouvée telle quelle sur une page, sinon null")
    email_source_url: Optional[str] = Field(description="URL exacte de la page où l'adresse apparaît")
    profile_source_url: Optional[str] = Field(description="URL qui montre le nom et le rôle de la personne")


class NamedEmail(BaseModel):
    name: str
    email: str
    source_url: str


class PeopleResult(BaseModel):
    website: Optional[str]
    people: list[Person]
    other_named_emails: list[NamedEmail] = Field(
        description="Autres adresses nominatives du même domaine avec le nom de la personne, pour déduire le format"
    )


def research_people(llm: LLM, company: str, website: str | None, city: str | None) -> PeopleResult:
    text = llm.research(
        "Tu cherches des contacts professionnels publics. Tu ne devines jamais une adresse email : tu ne "
        "rapportes que des adresses lues sur une page, avec l'URL exacte de cette page.",
        f"""Entreprise : {company}{f" ({city})" if city else ""}. Site : {website or "inconnu, trouve-le"}.
Trouve :
1. le CEO, l'administrateur délégué, le gérant ou le directeur général (nom, rôle, source) ;
2. le ou la responsable RH ou recrutement s'il y en a un (nom, rôle, source) ;
3. pour chacun, son adresse email si elle est publiée quelque part (site, offre d'emploi PDF, communiqué,
   annuaire), avec l'URL exacte où elle apparaît ;
4. d'autres adresses nominatives du même domaine (prénom.nom@...) avec le nom de la personne et l'URL, pour
   connaître le format des adresses ;
5. le site officiel de l'entreprise.
Regarde le site (pages contact, mentions légales, équipe, jobs, sitemap), les offres d'emploi, la presse, la BCE.""",
    )
    return llm.structured(
        "Tu convertis une note de recherche en JSON sans rien ajouter. Une adresse sans URL source va à null.",
        text,
        PeopleResult,
    )


# ---------- Sélection ----------

CONF_RANK = {"offre": 0, "verifiee_decideur": 1, "verifiee_rh": 2, "verifiee": 3, "format_confirme_decideur": 4,
             "format_confirme_rh": 5, "generique_rh": 6, "verifiee_autre": 7, "generique": 9}


def classify_generic(email: str, avoid: list[str]) -> Optional[str]:
    local = email.split("@")[0].lower()
    if local.startswith(RH_PREFIXES) or local in RH_PREFIXES:
        return "generique_rh"
    if local in avoid or local.split(".")[0] in avoid:
        return "generique"
    return None


def role_kind(role: str | None) -> str:
    if role and DECISION_RE.search(role):
        return "decideur"
    if role and RH_RE.search(role):
        return "rh"
    return ""


def page_contains(fetcher: Fetcher, url: str | None, email: str) -> bool:
    if not url or not url.startswith("http"):
        return False
    page = fetcher.get(url)
    return bool(page) and email.lower() in extract_emails(page)


def find_contacts(conn, llm: LLM, company_id: int, profile: dict, apply_email: str | None = None,
                  fetcher: Fetcher | None = None) -> list[dict]:
    """Cherche et enregistre les contacts d'une entreprise. Renvoie la liste triée (meilleur d'abord)."""
    fetcher = fetcher or Fetcher()
    comp = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    avoid = [a.lower() for a in profile.get("contacts", {}).get("eviter_prefixes", [])]
    found: dict[str, dict] = {}

    def add(email, confidence, name=None, role=None, source=None, note=None):
        email = email.lower().strip()
        cur = found.get(email)
        if cur is None or CONF_RANK[confidence] < CONF_RANK[cur["confidence"]]:
            found[email] = dict(email=email, confidence=confidence, name=name or (cur or {}).get("name"),
                                role=role or (cur or {}).get("role"), source_url=source, note=note)

    if apply_email and EMAIL_RE.fullmatch(apply_email.strip()):
        add(apply_email, "offre", role="Adresse de candidature de l'offre", source=None)

    people = research_people(llm, comp["name"], comp["website"], comp["city"])
    website = comp["website"] or people.website
    if website and not comp["website"]:
        conn.execute("UPDATE companies SET website = ? WHERE id = ?", (website, company_id))
    domain = domain_of(website) if website else ""

    # 1. Adresses lues sur le site.
    site_emails: dict[str, str] = {}
    if website:
        for url, emails in crawl_site(fetcher, website).items():
            for e in emails:
                site_emails.setdefault(e, url)

    # 2. Personnes clés : on ne garde une adresse que si on la relit sur la page source (ou sur le site).
    named_pairs: list[tuple[str, str]] = []
    for p in people.people:
        kind = role_kind(p.role)
        if p.email:
            e = p.email.lower()
            src = p.email_source_url
            if e in site_emails:
                src = site_emails[e]
            if e in site_emails or page_contains(fetcher, p.email_source_url, e):
                add(e, f"verifiee_{kind}" if kind else "verifiee", p.name, p.role, src)
                named_pairs.append((p.name, e))
    for ne in people.other_named_emails:
        e = ne.email.lower()
        if e in site_emails or page_contains(fetcher, ne.source_url, e):
            named_pairs.append((ne.name, e))

    # 3. Format d'adresse confirmé -> adresse des décideurs sans email publié.
    patterns = {detect_pattern(n, e) for n, e in named_pairs if domain and e.endswith("@" + domain)}
    patterns.discard(None)
    if len(patterns) == 1 and domain and has_mx(domain) is not False:
        pattern = patterns.pop()
        for p in people.people:
            kind = role_kind(p.role)
            if not kind:
                continue
            guess = apply_pattern(pattern, p.name, domain)
            if guess and guess not in found:
                example = next(e for n, e in named_pairs if e.endswith("@" + domain))
                add(guess, f"format_confirme_{kind}", p.name, p.role, p.profile_source_url,
                    note=f"Format {pattern} confirmé par {example}")

    # 4. Adresses génériques du site (RH d'abord, info@ en dernier recours).
    for e, url in site_emails.items():
        if domain and not e.endswith("@" + domain):
            continue
        g = classify_generic(e, avoid)
        if g:
            add(e, g, role="Adresse générique", source=url)
        elif e not in found:
            add(e, "verifiee_autre", source=url, note="Adresse du site, personne non identifiée")

    ranked = sorted(found.values(), key=lambda c: CONF_RANK[c["confidence"]])
    for c in ranked:
        conn.execute(
            """INSERT INTO contacts(company_id, name, role, email, confidence, source_url, note, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(company_id, email) DO UPDATE SET confidence = excluded.confidence,
                 name = COALESCE(excluded.name, name), role = COALESCE(excluded.role, role),
                 source_url = COALESCE(excluded.source_url, source_url), note = excluded.note""",
            (company_id, c["name"], c["role"], c["email"], c["confidence"], c["source_url"], c["note"], db.now()),
        )
    conn.commit()
    return ranked


CONF_LABELS = {
    "offre": "Adresse indiquée dans l'offre",
    "verifiee_decideur": "Décideur, adresse vérifiée",
    "verifiee_rh": "RH, adresse vérifiée",
    "verifiee": "Adresse vérifiée",
    "format_confirme_decideur": "Décideur, adresse déduite d'un format confirmé",
    "format_confirme_rh": "RH, adresse déduite d'un format confirmé",
    "generique_rh": "Adresse RH générique",
    "verifiee_autre": "Adresse du site, personne non identifiée",
    "generique": "Adresse générique (à éviter)",
}


def auto_send_allowed(confidence: str, allow_pattern: bool) -> bool:
    if confidence.startswith("format_confirme"):
        return allow_pattern
    return confidence in ("offre", "verifiee_decideur", "verifiee_rh", "verifiee", "generique_rh")
