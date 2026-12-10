# Cocow — candidatures automatiques pour un poste de directeur marketing

Cocow repère les opportunités qui valent la peine, prépare une candidature sur mesure et l'envoie depuis Gmail.

1. **Repérage** (Claude + recherche web)
   - offres d'emploi récentes qui collent aux critères (intitulé, secteur, taille, distance) ;
   - entreprises à **signaux** : rachat, levée de fonds, croissance des effectifs, expansion, nouveau dirigeant.
2. **Tri** : chaque opportunité reçoit un score de 0 à 100 et une raison. Les entreprises exclues ou déjà
   contactées sont écartées d'office.
3. **Contact** : l'outil cherche le CEO et le ou la responsable RH, puis une adresse **vérifiée** :
   - adresse lue sur une page (site, offre, presse) et relue par l'outil lui-même ;
   - sinon, adresse déduite du format confirmé du domaine (ex. `prenom.nom@`), signalée comme déduite ;
   - en dernier recours `jobs@` / `rh@` ; `info@` seulement si rien d'autre, jamais en envoi automatique.
4. **Rédaction** : le haut du CV Word (titre, accroche, 3 puces chiffrées, compétences) est réécrit pour
   l'entreprise, la mise en page est conservée, puis le CV est converti en PDF. L'email est différent pour
   une offre et pour une candidature spontanée. Un garde-fou repère tout chiffre absent du CV et du profil.
5. **Envoi** par Gmail, avec deux modes :
   - **validation** (par défaut) : chaque candidature attend ton clic dans « À valider », où tu peux tout modifier ;
   - **automatique** : seules les candidatures sûres partent (adresse vérifiée, aucun avertissement,
     score suffisant), avec un plafond d'envois par jour.
6. **Suivi** : historique, relances à faire après 7 jours, et ligne ajoutée dans l'onglet *Candidatures* du
   Google Sheet si tu le connectes.

## Mise en route (10 minutes)

```bash
git clone https://github.com/Cocowette/Cocow.git && cd Cocow
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                       # puis remplis-le
cp data/profil.example.toml data/profil.toml   # puis remplis-le (ou utilise le profil déjà préparé)
cp /chemin/vers/ton/CV.docx data/CV_base.docx
python -m cocow serve                      # http://localhost:8000
```

Pour convertir les CV en PDF, installe LibreOffice. Sans lui, le CV part en Word.

**Clé Claude** : crée une clé sur https://platform.claude.com et mets-la dans `ANTHROPIC_API_KEY`.

**Gmail** : active la validation en deux étapes sur ton compte Google, puis crée un « mot de passe
d'application » (Compte Google > Sécurité). Mets ton adresse dans `GMAIL_ADDRESS` et ce mot de passe dans
`GMAIL_APP_PASSWORD`. Les emails envoyés apparaissent dans tes « Envoyés ».

**Google Sheet (facultatif)** : crée un compte de service dans Google Cloud, télécharge son fichier JSON,
partage le Sheet avec l'adresse du compte de service (éditeur), puis renseigne `GOOGLE_SHEET_ID` et
`GOOGLE_SERVICE_ACCOUNT_FILE`. L'outil lit l'onglet *Candidatures* pour ne jamais recontacter une entreprise
et y ajoute chaque envoi (colonnes A à H ; la colonne I, formule de relance, n'est pas touchée).

## Utilisation

- **Tableau de bord** : « Lancer une recherche maintenant », journal du dernier passage, relances à faire.
- **Opportunités** : les offres et signaux triés par score. « Préparer la candidature » lance la recherche
  du contact, le CV adapté et l'email. Tu peux aussi ajouter une entreprise à la main.
- **À valider** : destinataire (avec la source de l'adresse et son niveau de confiance), objet, message,
  CV en PDF et en Word. Envoyer, enregistrer ou rejeter.
- **Réglages** : mode d'envoi, plafond par jour, score minimum, recherche quotidienne automatique,
  entreprises à ne jamais contacter.

En ligne de commande : `python -m cocow run` (une recherche complète, pratique pour un cron) et
`python -m cocow prepare <id>`.

## Mettre l'outil en ligne

L'image Docker contient tout (LibreOffice compris). Monte un volume sur `/data` et place-y `profil.toml`,
`CV_base.docx` et, si besoin, le JSON du compte de service. Définis **toujours** `APP_PASSWORD` : l'interface
est alors protégée par mot de passe.

```bash
docker build -t cocow .
docker run -p 8000:8000 --env-file .env -v $PWD/data:/data cocow
```

## Vie privée

Le dépôt est public : `.env`, `data/profil.toml`, le CV et la base `data/cocow.db` sont exclus de Git.

## Tests

```bash
pytest
```

Les tests utilisent un faux Claude, un faux web et un faux Gmail : aucun appel réel, aucun email envoyé.
