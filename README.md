# Bot de pronostics football

Le bot analyse les matchs de football des cinq grands championnats européens, de la Ligue des champions et de l’Europa League. Il examine les tirs totaux, les corners, les cartons, les tirs cadrés par équipe et les tirs cadrés par joueur. Les marchés de tirs cadrés sont actifs pour commencer à enregistrer leurs résultats.

Les probabilités et cotes affichées sont des estimations du modèle, pas des cotes de bookmaker ni une garantie de rentabilité. Les tirs cadrés joueurs sont temporairement désactivés en publication : leur calibration historique est insuffisante. Les tirs cadrés équipe nécessitent désormais au moins 10 observations et une probabilité modèle d'au moins 72 %. Tous les pronostics publiés doivent aussi atteindre une cote estimée minimale de 1,40.

## Lancer les pronostics

Dans GitHub Actions, lance uniquement le workflow **Pronostics Telegram** sur la branche `main`. Il utilise les fournisseurs en cascade : Bzzoiro, puis API-Football, puis SportAPI si les précédents ne donnent pas de sélection exploitable. Le workflow envoie les pronostics dans Telegram et enregistre automatiquement les sélections envoyées.

Secrets utilisés :

- `BZZOIRO_TOKEN` : accès à Bzzoiro;
- `API_FOOTBALL_KEY` : fournisseur de secours et validation;
- `SPORTAPI_KEY` : fournisseur de dernier recours;
- `TELEGRAM_TOKEN` et `CHAT_ID` : envoi dans Telegram.

Les clés sont à conserver dans les secrets GitHub Actions, jamais dans le code du dépôt.

## Historique et évaluation

Les sélections envoyées sont inscrites dans `data/predictions.jsonl`, dont les tirs cadrés joueurs et équipe, puis réglées lors de runs ultérieurs après la fin des matchs. Les pronostics joueurs Bzzoiro ne sont proposés que si une composition actuelle ou une dernière composition officielle est disponible et si les critères historiques du modèle sont satisfaits. Les rapports `data/market_report.json` et `data/calibration.json` suivent les résultats et la calibration par marché et par fournisseur. Le workflow de pronostics pousse automatiquement les mises à jour de `data/` sur `main`.

Une sélection identique envoyée lors de deux exécutions différentes est enregistrée pour chacune, afin de garder un historique fidèle des runs. Les pronostics récents ne sont pas réglés trop tôt.

## Nouvelles fonctionnalités d'analyse (développement récent)

- **Ensemble API‑xG** : `probability.ensemble(p_api, p_xg, w)` permet de combiner la proba du modèle API‑Football avec une estimation xG. Le poids `w` peut être ajusté via la variable d’environnement `ENSEMBLE_WEIGHT` (par défaut 0,6).
- **Calibration des probabilités** : les fonctions `fit_calibrator` et `calibrate_probability` de `probability.py` entraînent un calibrateur isotonic et l’appliquent pour réduire le gap de calibration. Le calibrateur est stocké dans `probability_calibrator.joblib` et peut être rechargé à chaque lancement.
- **Seuils optimaux** : `model_rules.optimal_threshold(y_true, probs)` retourne le seuil qui maximise le statistic de Youden (équilibre sensibilité/spécificité). Utile pour affiner la génération de tickets.
- **Seuil sensible au coût** : `model_rules.cost_aware_threshold(y_true, probs, cost_fp, cost_fn)` choisi le seuil qui minimise le coût attendu selon votre stratégie de bankroll.
- **Edge et mise Kelly** : `model_rules.edge_and_stake(prob, odd, bankroll)` calcule l’edge (probabilité × cote − 1) et propose une mise Kelly. N’utilisez que les matchs avec `edge > 0`.
- **Buffer rolling d’équipe** : la classe `RollingBuffer` conserve les dernières moyennes/variances d’une équipe ; `select_team_sot_with_buffer` l’utilise pour des prédictions plus stables en tenant compte de la forme récente.
- **Fichier `.env.example`** : référence les variables d’environnement nécessaires (clé API, poids ensemble, cote minimale).

Ces ajouts visent à rendre les pronostics plus précis, plus robustes face aux variations de forme et à mieux aligner les mises sur la valeur mathématique.

## Tests automatiques

Les tests hors ligne s’exécutent automatiquement à chaque push ou pull request vers `main`. Ils n’envoient aucun message Telegram et ne font aucun appel aux fournisseurs.

Pour les exécuter localement :

```bash
python -m pip install -r requirements-dev.txt
python -m unittest -v test_pure_functions.py test_bot_modes.py test_sportapi_bot.py test_sportapi_dry_run_preflight.py test_api_football_fallback.py test_tracking_api_football.py test_probability_model.py test_provider_cascade.py
python -m pytest -q
```
