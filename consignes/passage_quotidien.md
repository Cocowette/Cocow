# Passage quotidien sans clé API (tâche planifiée Claude)

Ces consignes servent à une tâche planifiée Claude qui fait tout le travail elle-même, avec l'abonnement
Claude du candidat : pas de clé API, pas de serveur. Les règles sont les mêmes que dans le code de `cocow/`.

## Fichiers (dossier partagé du projet)
- Profil et règles : `outil/profil.toml` (critères, faits autorisés, règles de rédaction, exclusions).
- CV de base : le plus récent de `candidatures/` (aujourd'hui `CV_Loic_Legrand_FR_2026-12-09.docx`).
- Déjà vu : `veille/offres_vues.md` (offres) et `outil/deja_traitees.md` (entreprises préparées ou contactées).
- Sorties : `candidatures/AAAA-MM-JJ/` (CV Word + PDF par entreprise).

## Étapes
1. **Repérer** (recherche web) : offres des 30 derniers jours, et entreprises à signaux des 6 derniers mois
   (rachat, levée de fonds, croissance des effectifs, expansion, nouveau dirigeant), dans le rayon et les
   secteurs du profil. Toujours l'URL exacte de la source.
2. **Écarter** : exclusions et entreprises déjà contactées du profil, `deja_traitees.md`, l'onglet
   *Candidatures* du Google Sheet, agences, moins de 10 personnes, hors rayon.
3. **Noter** chaque opportunité de 0 à 100 avec une raison ; garder les 5 meilleures à 65 ou plus.
4. **Contact** (CEO ou RH) : consulter d'abord le fichier privé `outil/contacts/Dirigeants_Liege_*.xlsx` et la colonne Notes de l'onglet Entreprises cibles. Plusieurs adresses possibles : la plus sûre en destinataire, les autres en Cci (règle du 23/12).  une adresse n'est « vérifiée » que si elle a été lue sur une page récupérée
   (site, offre, presse), avec l'URL. Sinon, format déduit d'au moins une autre adresse nominative vérifiée
   du domaine, signalé comme « déduit ». `jobs@`/`rh@` ensuite. `info@` en dernier recours seulement.
   Ne jamais inventer une adresse.
5. **CV** : écrire un JSON `{"titre", "accroche", "puces": [], "competences" (recopiées du CV)}` (pas de puces chiffrées depuis le 10/12 : `render` retire celles du CV de base ; 1re phrase de l'accroche fixe, voir profil.toml) puis
   `python -m cocow render cv.json <CV de base> candidatures/AAAA-MM-JJ CV_Loic_Legrand_<Entreprise>`.
   Corriger tout avertissement « chiffres absents ».
6. **Constat** (règle de Loïc du 23/12) : pas d'information facile à trouver (une langue manquante, pas d'avis...). Chercher en profondeur :
   chiffres du secteur (fédération, presse spécialisée), habitudes d'achat des clients, concurrents, nouveaux marchés, puis le lien précis (un levier marketing qui peut augmenter leur chiffre d'affaires, pas une certification ou de la RSE)
   avec l'entreprise. Pas d'angle qui demande le néerlandais ou l'allemand (Loïc ne les parle pas, règle du 24/12). Modèle : l'email Deltatec (caméras thermiques, satellites anti-incendie, budget de l'ESA). Mieux vaut moins de candidatures que des banalités.
7. **Email** : modèle validé par Loïc le 22/12 (constat, ce que Loïc ferait en interne, puis « aujourd'hui en externe chez Moustic », voir profil.toml) et règles de `[redaction]` ; offre = citer l'intitulé ; spontanée = citer l'actualité.
   Signature du profil. Aucun résultat chiffré de client, ni dans l'email ni en haut du CV.
8. **Gmail** : créer un brouillon par candidature (destinataire, objet = un constat marketing vérifié que l'entreprise ignore (règle du 22/12, voir profil.toml), expliqué dans le 1er paragraphe, corps, CV PDF en pièce jointe si
   possible). Le connecteur Gmail ne joint que les fichiers de /home/claude : copier d'abord le PDF
   dans /home/claude/cv/. Ne rien envoyer sans l'accord écrit du candidat, sauf s'il a activé l'envoi direct.
9. **Suivi** : ajouter chaque candidature dans l'onglet *Candidatures* (colonnes A à H, jamais I, statut
   « À envoyer ») et l'entreprise dans `outil/deja_traitees.md`.
10. **Compte rendu** court dans le fil : entreprises, pourquoi, destinataire et niveau de confiance de l'adresse.
