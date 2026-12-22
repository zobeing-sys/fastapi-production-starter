# Base44 prompt: "Sélection automatique" switch (Lot 6)

Paste the text below into the Base44 builder. It adds a single switch and an
explanation screen. It reuses the signing already used for the Watchlist
calls; it adds no secret.

---

Ajoute dans l'app une carte « Sélection automatique des traders » (page Shadow Lab, en haut).

Backend : même base URL, même jeton Bearer et même signature propriétaire que les appels Watchlist existants (`/service/watchlist`). Aucune nouvelle clé.

1. Lecture : `GET /service/auto-selection?owner_id=<id de l'utilisateur connecté>`, signée comme `GET /service/watchlist` (signature v1 sans corps acceptée). Réponse : `authorized` (bool), `changed_at`, `thresholds`, `selected` (liste : `wallet`, `origin` AUTO ou OWNER_FOLLOW, `status` SELECTED ou WINDING_DOWN, `score`, `reason`), `evaluations` (liste : `wallet`, `verdict` PASS ou FAIL, `fail_reasons`, `score`, `history_days`, `pnl_30d_usd`, `pnl_90d_usd`, `return_90d_pct`, `max_drawdown_pct`, `top_trade_share_pct`, `fills_per_day`, `evaluated_at`).

2. Interrupteur : `POST /service/auto-selection`, corps JSON exact `{"owner_id": "<id>", "enabled": true|false, "explicitly_authorized": true}`, signé en v2 (hash SHA-256 du corps exact), exactement comme `POST /service/watchlist/{wallet}/request`.
   - Avant d'activer, afficher une confirmation : « J'autorise FomoCopy à choisir et surveiller automatiquement les traders qui passent ma règle de sélection, en simulation (Shadow) uniquement. Aucun argent réel n'est engagé. Je peux retirer cette autorisation à tout moment. » Boutons « J'autorise » / « Annuler ». N'envoyer `explicitly_authorized: true` qu'après le clic « J'autorise ».
   - Désactiver : confirmation « Les traders choisis automatiquement ne prendront plus de nouvelles positions simulées ; leurs positions ouvertes suivront leurs sorties, puis leur surveillance s'arrêtera. »

3. Affichage :
   - Statut : « Activée depuis le … » ou « Désactivée ».
   - Section « Traders retenus » : adresse raccourcie (0x1234…abcd), badge « Choisi automatiquement » (AUTO) ou « Trader que je suis » (OWNER_FOLLOW), score, et « En retrait » si status = WINDING_DOWN.
   - Section « Dernières évaluations » (repliable) : PASS en vert « Retenu », FAIL en gris « Écarté » avec les raisons traduites :
     - history_under_90_days → « Moins de 90 jours d'historique »
     - pnl_30d_not_positive → « Pas gagnant sur 30 jours »
     - pnl_90d_not_positive → « Pas gagnant sur 90 jours »
     - drawdown_over_35_pct → « Perte maximale au-delà de 35 % »
     - return_90d_unmeasurable → « Rendement non mesurable »
     - gains_concentrated → « Gains concentrés sur un seul trade »
     - rhythm_not_copyable → « Rythme trop rapide pour être copié »
     - fills_unmeasured / data_unavailable → « Données indisponibles, réessai prévu »
   - Afficher les nombres tels que reçus (pourcentages avec 1 décimale), « — » si la valeur est null. Ne jamais inventer de valeur.

4. Rafraîchir la carte après chaque changement et toutes les 60 secondes quand elle est visible.

Ne modifie rien d'autre dans l'app.
