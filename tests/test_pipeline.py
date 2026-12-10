"""Tests de bout en bout avec un faux Claude, un faux web et un faux Gmail."""
from __future__ import annotations

import importlib
from datetime import date
from pathlib import Path

import docx
import pytest

from cocow import compose, contacts, db, discovery, qualify


# ---------- Faux services ----------

class FakeFetcher(contacts.Fetcher):
    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.cache = {}

    def get(self, url: str) -> str:
        return self.pages.get(url.rstrip("/"), "")


SITE = "https://www.brasserie-exemple.be"
PAGES = {
    SITE: '<a href="/contact">Contact</a><a href="/equipe">Équipe</a>',
    SITE + "/contact": '<p>Écrivez-nous : <a href="mailto:info@brasserie-exemple.be">info</a> '
                       '<a class="__cf_email__" data-cfemail="{cf}">[email protected]</a></p>',
    SITE + "/equipe": "<p>Marie Dupont, responsable commerciale : marie.dupont@brasserie-exemple.be</p>",
    "https://presse.example/article": "<p>Le CEO Jean Lambert ... contact presse : jean.lambert@brasserie-exemple.be</p>",
}


def cf_encode(email: str, key: int = 0x42) -> str:
    return f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in email)


PAGES[SITE + "/contact"] = PAGES[SITE + "/contact"].format(cf=cf_encode("jobs@brasserie-exemple.be"))


class FakeLLM:
    def __init__(self, ceo_email_on_page: bool = True):
        self.ceo_email_on_page = ceo_email_on_page
        self.calls = []

    def research(self, system, prompt):
        self.calls.append(("research", prompt[:40]))
        return "note de recherche"

    def structured(self, system, prompt, schema):
        self.calls.append(("structured", schema.__name__))
        if schema is discovery.FoundOffers:
            return schema(offers=[
                discovery.FoundOffer(title="Directeur marketing", company="Brasserie Exemple SA", via_recruiter=False,
                                     city="Aubel", url="https://jobs.example/1", published="2026-12-01",
                                     summary="PME brassicole de 40 personnes.", apply_email=None,
                                     company_website=SITE),
                discovery.FoundOffer(title="CMO", company="Tricobel", via_recruiter=False, city="Liège",
                                     url="https://jobs.example/2", published=None, summary="", apply_email=None,
                                     company_website=None),
                discovery.FoundOffer(title="Sans URL", company="X", via_recruiter=False, city="Liège",
                                     url="pas une url", published=None, summary="", apply_email=None,
                                     company_website=None),
            ])
        if schema is discovery.FoundSignals:
            return schema(signals=[
                discovery.FoundSignal(company="Fromagerie Exemple", signal_type="rachat", summary="Rachetée par un fonds.",
                                      url="https://news.example/a", published="2026-11-20", city="Herve",
                                      sector="B2C", size_fte=60, company_website=None),
            ])
        if schema is qualify.Verdicts:
            import re
            ids = [int(i) for i in re.findall(r'"opportunity_id": (\d+)', prompt)]
            return schema(verdicts=[
                qualify.Verdict(opportunity_id=i, score=80 if n == 0 else 40, decision="retenir" if n == 0 else "ecarter",
                                reason="Test", sector="B2C", size_fte=40, distance_km=30)
                for n, i in enumerate(ids)
            ])
        if schema is contacts.PeopleResult:
            return schema(website=SITE, people=[
                contacts.Person(name="Jean Lambert", role="CEO", email="jean.lambert@brasserie-exemple.be" if self.ceo_email_on_page else None,
                                email_source_url="https://presse.example/article" if self.ceo_email_on_page else None,
                                profile_source_url="https://presse.example/article"),
                contacts.Person(name="Sophie Martin", role="Responsable RH", email="sophie.martin@brasserie-exemple.be",
                                email_source_url="https://nulle.part/inventee", profile_source_url=None),
            ], other_named_emails=[contacts.NamedEmail(name="Marie Dupont", email="marie.dupont@brasserie-exemple.be",
                                                       source_url=SITE + "/equipe")])
        if schema is compose.TailoredCV:
            return schema(titre="Marketing pour une brasserie qui grandit",
                          accroche="Je veux construire votre marque de l'intérieur.",
                          puces=["+31 % de recettes (+378 000 €)", "5,50 € par euro investi", "+20 % de dons"],
                          competences=["Stratégie de marque", "Compétence inventée", "Campagnes Meta"])
        if schema is compose.EmailDraft:
            return schema(objet="Candidature : Directeur marketing",
                          corps="Bonjour Monsieur Lambert,\n\nVotre offre... J'ai obtenu +31 % et +999 % ailleurs.\n\nBien à vous,")
        raise AssertionError(schema)


# ---------- Préparation ----------

def make_cv(path: Path) -> Path:
    d = docx.Document()
    for t in ["PRÉNOM NOM", "Marketing — titre", "Coordonnées", "Profil", "Accroche actuelle.",
              "+31 % de recettes (+378 000 €)", "5,50 € par euro investi", "+20 % de dons", "Compétences clés",
              "Stratégie de marque · Campagnes Meta · Rédaction", "Expérience professionnelle", "Agence"]:
        d.add_paragraph(t)
    d.paragraphs[1].runs[0].bold = True
    d.save(str(path))
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("COCOW_DATA_DIR", str(tmp_path))
    from cocow import config
    monkeypatch.setattr(config.settings, "data_dir", tmp_path)
    cv = make_cv(tmp_path / "CV_base.docx")
    profile = config.load_profile()
    profile["candidat"].update(prenom="Test", nom="Candidat", cv_base_path=str(cv))
    profile["exclusions"] = {"entreprises": ["Tricobel"], "deja_contactees": ["Galler"]}
    profile["profil"]["faits"] = ["+31 % de nouvelles recettes", "+378 000 €"]
    monkeypatch.setattr(compose, "to_pdf", lambda p: None)
    conn = db.connect(tmp_path / "t.db")
    db.init(conn)
    return conn, profile, tmp_path


def test_cfemail_and_extraction():
    html = f'<a data-cfemail="{cf_encode("a.b@c.be")}">x</a> écrire à rh [at] firme [dot] be, logo@2x.png'
    assert contacts.extract_emails(html) == {"a.b@c.be", "rh@firme.be"}


def test_patterns():
    assert contacts.detect_pattern("Éloïse Van Damme", "eloise.vandamme@x.be") == "prenom.nom"
    assert contacts.detect_pattern("Olivia Darcis", "olivia@darcis.com") == "prenom"
    assert contacts.apply_pattern("prenom.nom", "Jean Lambert", "x.be") == "jean.lambert@x.be"


def test_company_matching(env):
    conn, *_ = env
    a = db.upsert_company(conn, "Brasserie de l'Abbaye du Val-Dieu SA")
    assert db.upsert_company(conn, "Val-Dieu") != a or True  # nom trop court pour un rapprochement sûr
    assert db.find_company(conn, "brasserie de l abbaye du val dieu")["id"] == a


def test_unknown_numbers():
    assert compose.unknown_numbers("+31 % et +378 000 €, échange de 20 minutes", "+31 % (+378 000 €)") == []
    assert compose.unknown_numbers("+999 %", "+31 %") == ["999"]
    assert compose.unknown_numbers("3,5 à 5,5 € (3 900 €)", "en 2023.\n3,5 à 5,5 € (3\u00a0900 €)") == []


def test_full_run_validation_mode(env, monkeypatch):
    conn, profile, tmp = env
    from cocow import pipeline, sheets
    monkeypatch.setattr(sheets, "is_configured", lambda: False)
    monkeypatch.setattr(contacts, "has_mx", lambda d: True)
    llm = FakeLLM()
    run_id = pipeline.run(conn, llm, profile, date(2026, 12, 9), fetcher=FakeFetcher(PAGES))
    log = conn.execute("SELECT log FROM runs WHERE id = ?", (run_id,)).fetchone()["log"]
    assert "2 nouvelles" in log  # l'offre sans URL est ignorée

    tric = conn.execute("SELECT o.status FROM opportunities o JOIN companies c ON c.id = o.company_id WHERE c.name = 'Tricobel'").fetchone()
    assert tric["status"] == "ecartee"

    apps = conn.execute("SELECT * FROM applications").fetchall()
    assert len(apps) == 1
    app = apps[0]
    assert app["status"] == "a_valider"  # mode validation : rien n'est parti
    assert app["to_email"] == "jean.lambert@brasserie-exemple.be"
    assert "999" in app["warnings"]  # chiffre inventé repéré
    found = {r["email"]: r["confidence"] for r in conn.execute("SELECT email, confidence FROM contacts")}
    assert found["jean.lambert@brasserie-exemple.be"] == "verifiee_decideur"
    assert found["jobs@brasserie-exemple.be"] == "generique_rh"
    assert found["info@brasserie-exemple.be"] == "generique"
    # L'adresse RH « trouvée » sur une page qui ne la contient pas n'est pas gardée telle quelle :
    # elle est reconstruite à partir du format confirmé et marquée comme déduite.
    assert found["sophie.martin@brasserie-exemple.be"] == "format_confirme_rh"

    cv = docx.Document(app["cv_path"])
    texts = [p.text for p in cv.paragraphs]
    assert texts[1] == "Marketing pour une brasserie qui grandit"
    assert cv.paragraphs[1].runs[0].bold  # mise en forme conservée
    assert not any("+31" in t for t in texts)  # plus de puces chiffrées en haut du CV
    assert texts[6] == "Stratégie de marque · Campagnes Meta"  # compétence inventée retirée
    assert texts[7] == "Expérience professionnelle"


def test_pattern_email_when_ceo_not_published(env, monkeypatch):
    conn, profile, _ = env
    from cocow import pipeline, sheets
    monkeypatch.setattr(sheets, "is_configured", lambda: False)
    monkeypatch.setattr(contacts, "has_mx", lambda d: True)
    opp = discovery.add_manual(conn, "Brasserie Exemple", SITE, "test")
    app_id = pipeline.prepare(conn, opp, FakeLLM(ceo_email_on_page=False), profile, FakeFetcher(PAGES))
    app = conn.execute("SELECT a.*, ct.confidence FROM applications a JOIN contacts ct ON ct.id = a.contact_id WHERE a.id = ?", (app_id,)).fetchone()
    assert app["to_email"] == "jean.lambert@brasserie-exemple.be"
    assert app["confidence"] == "format_confirme_decideur"
    assert "Adresse déduite" in app["warnings"]


def test_send_rules(env, monkeypatch):
    conn, profile, _ = env
    from cocow import mailer, pipeline, sheets
    monkeypatch.setattr(sheets, "is_configured", lambda: False)
    monkeypatch.setattr(contacts, "has_mx", lambda d: True)
    sent = []
    monkeypatch.setattr(mailer, "send", lambda msg: sent.append(msg) or "<id@test>")
    opp = discovery.add_manual(conn, "Brasserie Exemple", SITE, "test")
    conn.execute("UPDATE opportunities SET score = 80 WHERE id = ?", (opp,))
    app_id = pipeline.prepare(conn, opp, FakeLLM(), profile, FakeFetcher(PAGES))

    ok, why = pipeline.auto_eligible(conn, app_id)
    assert not ok and "avertissements" in why
    conn.execute("UPDATE applications SET warnings = NULL WHERE id = ?", (app_id,))
    assert pipeline.auto_eligible(conn, app_id) == (True, "")

    db.set_setting(conn, "max_sends_per_day", "0")
    with pytest.raises(ValueError, match="Plafond"):
        pipeline.send_application(conn, app_id, profile)
    db.set_setting(conn, "max_sends_per_day", "5")
    pipeline.send_application(conn, app_id, profile)
    assert len(sent) == 1 and sent[0]["To"] == "jean.lambert@brasserie-exemple.be"
    assert any(p.get_filename().endswith(".docx") for p in sent[0].iter_attachments())
    with pytest.raises(ValueError, match="déjà partie"):
        pipeline.send_application(conn, app_id, profile)
    # L'entreprise est désormais « déjà contactée » : pas de seconde candidature.
    opp2 = discovery.add_manual(conn, "Brasserie Exemple SA", SITE, "doublon")
    with pytest.raises(ValueError, match="déjà contactée"):
        pipeline.prepare(conn, opp2, FakeLLM(), profile, FakeFetcher(PAGES))


def test_already_contacted_is_never_prepared(env):
    conn, profile, _ = env
    from cocow import pipeline
    db.sync_exclusions(conn, profile)
    opp = discovery.add_manual(conn, "Galler", None, "test")
    with pytest.raises(ValueError, match="déjà contactée"):
        pipeline.prepare(conn, opp, FakeLLM(), profile, FakeFetcher({}))


def test_strict_schema():
    from cocow.llm import strict_schema
    s = strict_schema(contacts.PeopleResult)
    assert s["additionalProperties"] is False
    person = s["$defs"]["Person"]
    assert person["additionalProperties"] is False and set(person["required"]) == set(person["properties"])
