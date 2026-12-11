# Pilotes gratuits — résultats (11 décembre 2026)

Zéro appel API. Tout se regénère : `fetch_data.sh` puis, depuis la racine du repo,
`python benchmarks/paper/exec_all.py` (≈ 30 min sur 3 cœurs), `pilot_a_scan.py`, `versions_check.py`,
`priority1.py`, `pilot_a.py`, `pilot_b.py`. Sorties dans `results/`. Versions et hash : `VERSIONS.md`.

## Étape 0 — Données
BIRD dev officiel (`dev_20240627`, celui scanné par sql-sanity), SALUS, Jin et al. et Mini-Dev téléchargés, hash notés.

## Priorité 1 — Classement selon la version de BIRD
**Vérifications (point 1).** La version « frontier » de SALUS n'est *pas* exactement le dev.json officiel :
elle est identique au `sqld_dev.json` (version utilisée par SQLDriller) et diffère du dev.zip officiel sur 70 tâches
(44 SQL, 30 questions). `bird_dev_nov_4agent` correspond bien à la révision de novembre 2025 (1 534/1 534).
La révision n'a **pas** de nouvelles bases : le lien « complete package » de sa fiche renvoie au paquet Mini-Dev
(bases tronquées), et les résultats gold enregistrés par SALUS se reproduisent sur les bases officielles, pas sur
celles de Mini-Dev. « Ancienne » et « nouvelle » version diffèrent donc par le gold et les questions, pas par les bases.

**Systèmes (point 2).** 20 systèmes avec des prédictions sur les 1 534 tâches : 4 frontier + 3 legacy de SALUS
(`legacy:gpt4o_old` contient exactement les mêmes SQL que `frontier:gpt4o`, compté une fois), les 4 mêmes modèles
relancés par SALUS sur les questions de novembre (`nov:*`), et 9 fichiers de prédictions complets présents dans le
repo de Jin et al. (CSC-SQL 32B/7B, RSL-SQL GPT-4o/DeepSeek, GSR, CodeS 15B/7B, TA-SQL, DAIL-SQL). Les 16 agents
réévalués par Jin et al. eux-mêmes ne couvrent que 100 tâches.

**Résultats (point 3)**, `results/ranking_versions.csv`, bootstrap 2 000 tirages sur les tâches :

| Systèmes comparés | Tâches | τ de Kendall ancien→nov. [IC 95 %] | Inversions de paires | dont sûres des deux côtés (≥ 95 %) |
|:--|--:|:--|--:|--:|
| 16 systèmes à prompt fixe (questions anciennes) | 1 534 | **0,91** [0,85 ; 0,97] | 5 | 0 |
| mêmes, sans les 89 questions remplacées | 1 445 | **0,88** [0,82 ; 0,95] | 7 | 0 |
| 20 systèmes (avec `nov:*` relancés sur les nouvelles questions) | 1 534 | 0,75 [0,68 ; 0,80] | 23 | 12 |
| mêmes, sans les 89 | 1 445 | 0,82 [0,75 ; 0,89] | 17 | 1 |

À prédictions fixes, la révision fait perdre 0,6 à 4,0 points à tous les systèmes (le gold change sous eux), mais
le classement bouge à peine : τ ≈ 0,9, aucune inversion confirmée par le bootstrap. Sans les 89 questions remplacées,
la plupart gagnent jusqu'à 4 points (CodeS : −0,3 et −0,6). Les inversions nettes viennent seulement des modèles relancés sur les nouvelles questions
(`nov:*`), qui gagnent 4 à 7 points : à comparer avec prudence, car ils ne voient pas les mêmes questions.
La version officielle du dev.zip (« off24 ») donne presque le même classement que « frontier » (τ = 0,98).

**Tâche 1280 (point 4).** Gold de novembre inchangé ; il renvoie toujours **1 924** (bases officielles et Mini-Dev).
`COUNT(DISTINCT T1.ID)` donne **45**. Confirmé.

## Pilote A — sql-sanity sur le SQL prédit (7 modèles distincts × 1 534)
Fausse = EX 0 contre le gold de la version vue par les modèles (frontier). Alerte = au moins un HIGH.

| Alerte | Rappel (groupé) | Précision | Modèles au seuil GO (rappel ≥ 5 %, précision ≥ 0,7) |
|:--|--:|--:|--:|
| tout HIGH | 18,8 % | 0,92 | 7/7 |
| HIGH sauf PARSE_ERROR | 16,6 % | 0,91 | 7/7 |
| *référence triviale : résultat vide, tout NULL ou erreur* | 26,6 % | 0,99 | 7/7 |
| HIGH sauf PARSE_ERROR, sur les prédictions à résultat non vide | 6,6 % | 0,80 | 6/7 (Claude Opus 4.6 : 3,3 % / 0,61) |
| HIGH ou résultat vide | 33,2 % | 0,95 | 7/7 |

**Décision pré-enregistrée : GO** (seuil franchi sur 7/7 modèles). Nuance importante : l'essentiel vient de
`VALUE_NOT_FOUND` (810 alertes, précision 0,95), dont une bonne part recoupe un simple test « résultat vide ».
Au-delà de ce test trivial, sql-sanity ajoute 6,6 % de rappel à précision 0,80, ce qui passe encore le seuil
sur 6 modèles sur 7. Codes faibles : `DATE_UPPER_BOUND` (précision 0,32), `FANOUT_AGGREGATE` (0,65). Détail : `pilot_a.csv`, `pilot_a_by_code.csv`.

**56 erreurs de gold confirmées (point 4).** Sur 21 systèmes, 40 de ces 56 tâches ont au moins un système qui
renvoie exactement le même résultat faux que le gold ; en moyenne 4,6 systèmes par tâche, jusqu'à 14. Les systèmes
entraînés sur BIRD reproduisent le plus l'erreur (CSC-SQL 32/56, CodeS 15B 27/56), les modèles prompts le moins
(GPT-5 2/56, Claude 6/56) : les erreurs du gold récompensent ceux qui ont appris les habitudes des annotateurs.

## Pilote B — Accord entre audits (exécution réelle)
110 tâches communes à BIRD-Clean-xs (SALUS) et Arcwise-Plat-SQL. Erreur côté Arcwise = le SQL corrigé donne un
résultat différent du gold original. Mêmes chiffres avec les bases officielles et Mini-Dev.

| Tâches | n | κ de Cohen [IC 95 %] | Taux d'erreur SALUS | Taux Arcwise | Désaccords (SALUS seul / Arcwise seul) |
|:--|--:|:--|--:|--:|:--|
| toutes communes | 110 | **0,59** [0,45 ; 0,73] | 57 % | 40 % | 21 / 2 |
| sans les 88 reformulées | 83 | 0,66 [0,49 ; 0,80] | 47 % | 33 % | 13 / 1 |
| échantillon aléatoire GT_RS_200 | 77 | **0,46** [0,27 ; 0,66] | 39 % | 21 % | 16 / 2 |
| GT_RS_200 sans reformulées | 63 | 0,52 [0,28 ; 0,75] | 30 % | 16 % | 10 / 1 |

**Décision : GO de justesse** (κ < 0,6 sur toutes les tâches communes et sur l'échantillon aléatoire), mais
l'intervalle déborde 0,6 et, sans les tâches reformulées, κ = 0,66. Le désaccord est presque à sens unique :
SALUS signale 21 erreurs qu'Arcwise ne corrige pas, dont 11 « Incorrect SQL », 4 « Incorrect Assumption »,
3 « Data Inconsistency », 2 « Query Ambiguity », 1 « Incorrect Evidence » ; une partie s'explique par le choix
d'Arcwise-Plat-SQL de garder les ambiguïtés des questions. Liste : `pilot_b.csv`.

## Limites
* 3 requêtes gold dépassent 30 s (tâches 518, 701, et 1131 en novembre) : 0 pour tous, comme le script officiel.
* La version « frontier » n'est pas le dev.json officiel actuel (70 tâches) ; la datation exacte n'a pas pu être vérifiée.
* Les 89 tâches remplacées sont recalculées avec difflib ; pilot/v3.py n'était pas disponible ici.

## Chiffres du papier v4 — une seule commande
`python benchmarks/paper/gold_results.py` (une fois, ≈ 15 min) puis `python benchmarks/paper/make_paper_numbers.py`
écrivent `results/paper_numbers.json`, `results/table1.tex`, `results/table2.tex`, et comparent chaque chiffre à
`PAPER_V4` (dans le script) ; ceux qui diffèrent sont listés, jamais corrigés en silence (code de sortie 1).
Deux contrôles ont une définition provisoire tant que les scripts a1–a8 ne sont pas disponibles ici :
« usage de l'evidence » et « COUNT(DISTINCT) sur les 56 ». Les golds sont exécutés avec 120 s de limite dans
`gold_results.py` (4 dépassements restent) ; l'EX garde la limite officielle de 30 s.
