# Base44 prompt: WITHDRAW screen, read-only (Prompt 6 foundation)

Paste the text below into the Base44 builder. It adds a read-only screen:
the backend cannot move money yet, so the screen shows the state and the
reasons instead of a button that cannot work. It adds no secret.

---

Ajoute un onglet « Retirer » (icône portefeuille) dans la navigation principale.

Backend : même base URL et même en-tête `X-Service-Token` que les appels `/service/testnet` déjà présents. Aucune nouvelle clé.

1. Lecture de l'état : `GET /service/withdrawal/health`. Réponse : `state` (UNAVAILABLE, DEGRADED ou HEALTHY), `can_move_funds` (bool), `reasons` (liste), `withdrawals_requiring_review` (nombre), `owner_wallet_withdrawal`, `fiat_payout`, `providers`, `routes`.

2. Si `can_move_funds` est false (cas actuel), afficher une carte grise :
   - Titre : « Retraits bientôt disponibles »
   - Texte : « Les retraits seront activés après la validation en argent réel. Aucun retrait ne peut partir sans votre confirmation explicite. »
   - Liste des raisons traduites :
     - no_route_registered → « Aucun circuit de retrait enregistré »
     - no_production_validated_route → « Aucun circuit de retrait validé »
     - no_approved_offramp_provider → « Aucun partenaire de conversion USDC → XAF validé »
     - withdrawal_execution_not_built → « Exécution des retraits pas encore activée »
   - Aucun bouton « Retirer », aucun champ de montant, aucun formulaire de destination.

3. Section « Destinations prévues » (lecture seule, texte fixe) : « Mon portefeuille (USDC) », « Orange Money », « MTN Mobile Money », « Compte bancaire », chacune avec le badge « Bientôt ».

4. Section « Historique » : `GET /service/withdrawal/history`. Liste `withdrawals` (montant `crypto_amount` + `source_asset`, `masked_destination`, `status`, `created_at`). Statuts traduits : AWAITING_USER_CONFIRMATION → « En attente de votre confirmation », CAPITAL_HELD → « Montant réservé », COMPLETED → « Terminé », CANCELED → « Annulé », REQUIRES_REVIEW → « À vérifier », STATUS_UNKNOWN → « Statut en vérification », autres → le code tel quel. Liste vide : « Aucun retrait pour l'instant. »

5. Si `withdrawals_requiring_review` > 0 : bandeau orange « Un retrait demande une vérification. »

6. Rafraîchir l'onglet à l'ouverture et toutes les 60 secondes quand il est visible.

N'affiche jamais un numéro de téléphone ou de compte en clair, n'invente aucun montant, taux ou frais. Ne modifie rien d'autre dans l'app.
