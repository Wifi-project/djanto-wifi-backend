# Audit sécurité et production — DjantoWifi

**Version du 16/12/2026 (8e passage)**, branche `gdms_1`, modifications non commitées comprises.

Ce fichier ne contient **que les problèmes encore ouverts**.

**Retirés à ce passage, car corrigés :**
- `config/production.py` : `DATABASE_URL` obligatoire et `SECURE_REDIRECT_EXEMPT` pour `/health/` ;
- schéma du webhook : `DataSchemas.paidAmount` est optionnel (un webhook `FAILED` ou `PENDING` sans montant n'est plus rejeté en 422), et un `SUCCESS` sans `paidAmount` est rejeté par `webhook_task` ;
- `config/production.py` : `DEBUG = False` en dur (le reste du point « configuration de production » reste ouvert et passe en 🟠).

**Retirés aux passages précédents :**
- liens d'activation et de réinitialisation : salt par usage, usage unique (`app/users/tokens.py`) ;
- relivraison admin : permission `DEPOSIT_RETRY_ALL` ;
- `PermissionsChecker` : listes obligatoires ;
- `User.is_superuser` / `is_staff` à `False` par défaut ;
- webhook : `acks_late` et `reject_on_worker_lost`, puis 5 essais au lieu de 3 ;
- profil cherché dans le réseau à l'achat ;
- webhook : `reserve_voucher` appelé avec le profil ;
- migration `clients 0007` (`Client.profil`, `Client.code` unique) ;
- `print` des codes de vouchers supprimés ;
- tests réparés (114 tests verts sur SQLite) ;
- `create_ssid` exige un portail captif ;
- réinitialisation du mot de passe d'un autre utilisateur réservée à `USER_RESET_PASSWORD` ;
- retraits sans `payOut` automatique (plus de double paiement) ;
- stock de vouchers séparé par profil ;
- signature HMAC des webhooks ;
- contrôle `paidAmount` ;
- idempotence du webhook ;
- `SECRET_KEY` obligatoire en prod ;
- `ALLOWED_HOSTS`, CORS et HTTPS dans `production.py` ;
- mot de passe Gmail retiré du code ;
- verrou de génération des vouchers ;
- SSID cloné configuré avec son portail ;
- `webhook_task` est une vraie tâche Celery ;
- `model_dump(mode="json")` ;
- création d'utilisateurs exigeant `USER_CREATE` ;
- routes des transactions et des moyens de paiement protégées ;
- JWT de 30 minutes, refresh de 1 jour.

Chaque point indique :
- **Constat** : ce qui est dans le code aujourd'hui ;
- **Risque** : ce que ça peut provoquer ;
- **À faire** : la correction ;
- **Vérifier** : comment s'assurer que c'est corrigé.

Priorités :
- 🔴 **Critique** : à corriger avant d'avoir de vrais clients ou de l'argent réel.
- 🟠 **Important** : nécessaire pour tenir la charge et pour une app qui gère de l'argent.
- 🟡 **À prévoir** : un SaaS fintech « sérieux ».

---

## Sommaire

| # | Priorité | Sujet |
|---|---|---|
| 1 | 🔴 | Secrets dans l'historique git : clé JWT et mot de passe Gmail |
| 2 | 🟠 | Configuration de production : le serveur doit charger `config.production` |
| 3 | 🟠 | Retraits manuels : aucune preuve de paiement, ni séparation des tâches |
| 4 | 🟠 | Traitement asynchrone du webhook : rattrapage des paiements perdus |
| 5 | 🟠 | Aucune limite de requêtes (rate limiting) |
| 6 | 🟠 | `create_voucher_service` : profil inconnu = erreur 500 |
| 7 | 🟠 | Cache mémoire par processus |
| 8 | 🟠 | Mots de passe envoyés en clair par email |
| 9 | 🟠 | Gestion des gérants : aucun contrôle de rôle, suppression cassée |
| 10 | 🟠 | Achat public : numéro non validé, pas de référence marchand |
| 11 | 🟡 | Suppression ou blocage de compte : erreur 500, perte d'historique, réactivation |
| 12 | 🟡 | Identifiants GDMS non vérifiés côté app |
| 13 | 🟡 | Code mort qui pourrait être réutilisé par erreur |
| 14 | 🟡 | Journal d'audit, rapprochement Djomy, supervision, sauvegardes, conformité |
| — | — | À vérifier en sandbox Djomy |

---

## 🔴 1. Secrets dans l'historique git : clé JWT et mot de passe Gmail

**Fait le 15/12/2026**
- Nouvelle paire de clés JWT générée **en local** (`jwt-signing.pem` / `.pub`). Les anciennes sont compromises.
- `.gitignore` ignore maintenant `*.pem`, `*.key`, `keys/`, `.env.*` (sauf `exemple.env`) et `migration_*.py`.
- `jwt-signing.pem`, `jwt-signing.pub` et `migration_1.py` sont retirés de l'index (le fichier reste sur le disque).
- Un historique nettoyé est prêt dans une copie à part : les 4 branches (`main`, `gdms_1`, `feature/v_1`, `save_version`) n'ont plus les clés, ni `migration_1.py`, ni le mot de passe Gmail (remplacé par `***GMAIL_PASSWORD_REMOVED***`).

**Reste à faire**
1. **Révoquer le mot de passe d'application Gmail** (compte Google → Sécurité → Mots de passe des applications) et en créer un nouveau, uniquement dans le `.env` du serveur. Nettoyer l'historique ne suffit pas : il a pu être copié.
2. **Pousser l'historique nettoyé** (`push --force` des 4 branches). Ensuite, chaque collaborateur doit **recloner** le dépôt. Sinon, un simple `push` de son ancienne copie remet les secrets en ligne.
3. **Commiter** le retrait des fichiers et le nouveau `.gitignore`.
4. **Serveur** : générer une nouvelle clé JWT, dossier `keys/` en `chmod 700`, clé privée en `chmod 600`. Tous les utilisateurs devront se reconnecter.
5. Demander à GitHub de purger les anciennes vues en cache, si le dépôt a déjà été public ou forké.

**Vérifier**
- `git log --all --oneline -- jwt-signing.pem migration_1.py` ne renvoie rien après le push.
- Un ancien jeton JWT est refusé.
- L'ancien mot de passe Gmail ne fonctionne plus.

---

## 🟠 2. Configuration de production : le serveur doit charger `config.production`

**Constat** (vérifié avec `manage.py check --deploy` en `config.production`)
- ✅ `config/production.py` : `DATABASE_URL` obligatoire (la prod refuse de démarrer sans, au lieu de tomber sur SQLite), `SECURE_REDIRECT_EXEMPT = [r"^health/$"]`, `DEBUG = False`, `SECRET_KEY` obligatoire et non « django-insecure ».
- `manage.py`, `asgi.py`, `wsgi.py`, `celery.py` et `exemple.env` utilisent `config.settings` par défaut. Si le `.env` du serveur n'a pas `DJANGO_SETTINGS_MODULE=config.production`, aucune de ces protections ne s'applique, et le serveur tourne avec les réglages de dev :
  - `config/settings.py:31` : `DEBUG = os.getenv('DEBUG')` est une **chaîne** : `DEBUG=False` donne `"False"`, qui est vrai ;
  - `SECRET_KEY` de dev par défaut, `ALLOWED_HOSTS = ["*"]`, SQLite si `DATABASE_URL` manque.
- `SECURE_HSTS_SECONDS` vaut 0 par défaut : seul avertissement restant de `check --deploy` (`security.W004`).
- Détail : `production.py` ne remet pas `OPTIONS = {'connect_timeout': 10}` sur la base, contrairement à `settings.py`.

**À faire**
1. Dans le `.env` **du serveur** : `DJANGO_SETTINGS_MODULE=config.production`, puis `SECURE_HSTS_SECONDS=31536000` une fois le HTTPS confirmé.
2. Dans `config/settings.py` : `DEBUG = os.getenv("DEBUG", "False").strip().lower() in ("1", "true", "yes")`, pour qu'une erreur de module ne mette pas la prod en DEBUG.

**Vérifier sur le serveur**
`docker compose exec web python -c "from django.conf import settings; print(settings.SETTINGS_MODULE, settings.DEBUG, settings.DATABASES['default']['ENGINE'])"` doit afficher `config.production False django.db.backends.postgresql`.

---

## 🟠 3. Retraits manuels : aucune preuve de paiement, ni séparation des tâches

**Constat**
- Le wallet est débité à la demande. L'admin envoie l'argent **en dehors de l'application**, puis `approve` passe le retrait en `completed`. Aucune référence de paiement n'est enregistrée : `payout_id` reste vide.
- `approve_withdrawal` et `reject_withdrawal` vérifient seulement que l'utilisateur est ADMIN ou OWNERSYSTEME. Un admin qui est aussi propriétaire d'un réseau peut **prendre en charge et accepter son propre retrait**.
- La même personne peut prendre en charge **et** accepter le retrait : il n'y a pas de double validation.
- `cancel_withdrawal` (`app/finances/services.py:296`) teste le statut **avant** le propriétaire et répond 404 « Annulation impossible ». Un autre utilisateur apprend ainsi que le retrait existe. De plus, le bon code serait 409.
- `initial_group.json` ne donne aucune permission `finance:*` aux groupes propriétaire et gérant : les propriétaires reçoivent 403 sur toutes les routes de retrait.

**Risque**
- Un retrait marqué `completed` sans avoir été payé, par erreur ou par fraude : on n'a aucune trace pour le prouver ou le contester.
- Un admin peut se verser de l'argent sans contrôle.

**À faire**
1. Exiger une **référence de paiement** à l'acceptation (numéro de transaction Orange Money ou MTN), stockée dans `payout_id`.
2. Interdire de traiter son propre retrait : `if withdrawal.user_id == admin.pk: raise HttpError(403, ...)`.
3. Au-delà d'un montant donné, exiger que l'admin qui accepte soit différent de celui qui a pris en charge.
4. Dans `cancel_withdrawal`, vérifier le propriétaire en premier, puis répondre 409 sur un mauvais statut.
5. Ajouter `FINANCE_REQUEST_WITHDRAW`, `FINANCE_READ_WITHDRAW` et `FINANCE_CANCEL_WITHDRAW` au groupe `proprietaire-network`.

---

## 🟠 4. Traitement asynchrone du webhook : rattrapage des paiements perdus

**Constat** (vérifié dans `app/transactions/tasks.py`, `config/celery.py`, `app/api_extern/djomy.py`)
- ✅ `acks_late=True` et `reject_on_worker_lost=True` : une tâche interrompue (coupure, redémarrage, worker tué) est redonnée par RabbitMQ.
- ✅ `max_retries: 5` et `retry_backoff=8` (lignes 113-114) : essais espacés de 8, 16, 32, 64 et 128 s au plus, soit environ 4 minutes de panne couvertes.
- À l'abandon définitif (après le 5e essai), rien n'est journalisé : personne n'est prévenu.
- Aucune tâche ne revérifie les transactions restées `PENDING` : le `beat_schedule` ne contient que la tâche des abonnements, et aucun code ne cherche les `PENDING` anciennes.
- `djomy.py` n'a pas de méthode pour lire le statut d'un paiement entrant (seulement `payout_status` pour les retraits).

**À faire**
1. Journaliser en ERROR l'abandon définitif (`on_failure` sur une classe de base de la tâche), avec l'identifiant de la transaction.
2. Tâche Celery Beat de rattrapage, toutes les 15 à 30 minutes : les transactions `PENDING` créées il y a plus de 15 minutes et moins de 48 h (50 au plus par passage) sont vérifiées via l'endpoint de statut Djomy, puis traitées comme un webhook. Au-delà de 48 h : `FAILED` ou signalement manuel. Index sur `(status, created_at)`.
3. Sur un petit VPS : limiter le worker (`--concurrency=2 --max-memory-per-child=200000`). C'est le nombre de processus qui consomme la RAM, pas cette tâche.
4. Ne jamais entourer `.delay()` d'un `try/except` qui avale l'erreur : sans 200, Djomy relance.

---

## 🟠 5. Aucune limite de requêtes (rate limiting)

**Constat**
Aucun throttling sur l'API : connexion, inscription, « mot de passe oublié », achat public.

**Risque**
Force brute sur les mots de passe, envoi massif d'emails ou de SMS à tes frais, création massive de transactions `PENDING`.

**À faire**
`ninja.throttling` (`AnonRateThrottle`, `AuthRateThrottle`) sur ces routes, avec un cache partagé (Redis). Ajouter aussi une limite par IP au niveau de Nginx.

---

## 🟠 6. `create_voucher_service` : profil inconnu = erreur 500

**Constat**
`app/clients/services.py:306-319` :
- ✅ limite abaissée à 200 codes, avec le bon message ;
- `profil.name` est toujours lu (ligne 308) **avant** `if not profil` (ligne 316). Avec un slug de profil inconnu, `profil` vaut `None` : `AttributeError`, donc une erreur 500 ; le message prévu n'est jamais renvoyé.

**À faire**
Déplacer la ligne `name = ...` après `if not profil`, et renvoyer 404.

---

## 🟠 7. Cache mémoire par processus

**Constat**
`CACHES` n'est pas configuré, donc Django utilise `LocMemCache`, propre à chaque processus. `redeliver` s'en sert comme verrou, et le futur throttling en dépendra. En prod, il y a 3 workers uvicorn plus Celery.

**À faire**
Ajouter Redis : `CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": os.environ["REDIS_URL"]}}`.

---

## 🟠 8. Mots de passe envoyés en clair par email

**Constat**
- `app/users/services.py:60` : `send_mail_creation(..., pwd=password, ...)`, à la création d'un compte par un admin.
- `app/users/services.py:229` : `send_mail_password_update(..., new_pwd=password)`, utilisé par la réinitialisation admin et par `/me/reset_password/`.

**Risque**
Les emails restent dans les boîtes, sont transférés et synchronisés : le mot de passe est exposé durablement.

**À faire**
Envoyer seulement un lien avec lequel l'utilisateur **choisit** son mot de passe, comme le fait déjà `send_mail_migrated_account`. Pour `/me/reset_password/`, l'utilisateur vient de choisir son mot de passe : un simple avis « mot de passe modifié » suffit.

---

## 🟠 9. Gestion des gérants : aucun contrôle de rôle, suppression cassée

**Constat**
- `app/gdms/urls.py:118, 392, 442, 463, 474, 518` : `PermissionsChecker(permissions=[], ...)`. N'importe quel owner ou gérant du réseau y a accès.
- `remove_owner_service` (`app/gdms/services.py:458`) fait `.first().delete()` sans vérifier que le lien existe.

**Risque**
Un gérant peut ajouter ou retirer d'autres gérants, y compris le propriétaire. Un `remove_owner` sur un utilisateur non lié provoque une erreur 500.

**À faire**
- Réserver ces routes au propriétaire du réseau (`NETWORK_ADD_OWNER`, `NETWORK_REMOVE_OWNER`…).
- Corriger `remove_owner_service` : 404 si absent, interdire de retirer le dernier propriétaire.

---

## 🟠 10. Achat public : numéro non validé, pas de référence marchand

**Constat**
- `app/clients/schemas.py:26` : `phone_number: str`, sans aucun contrôle de format.
- `app/clients/services.py:90` : la transaction est créée avec `reference=""`.

**Risque**
- Des SMS partent vers des numéros invalides, et ce sont des coûts perdus.
- Sans référence marchand unique, le rapprochement avec Djomy est difficile en cas de litige.

**À faire**
- Valider et normaliser le numéro (format guinéen, par exemple `^(\+224|00224)?6\d{8}$`).
- Générer une référence unique (`uuid4().hex`) envoyée comme `merchantPaymentReference`, puis la comparer dans le webhook.

---

## 🟡 11. Suppression ou blocage de compte : erreur 500, perte d'historique, réactivation

**Constat**
`app/users/urls.py:77` (`/me/delete/`) et la suppression par un admin (`profile/users/{slug}/`) font `user.delete()`. Or `Withdrawal.user`, `Withdrawal.approve_by` et d'autres liens sont en `on_delete=PROTECT`.

Aucun moyen propre de **bloquer** un compte : `is_active=False` sert aussi à « pas encore activé », et `set_new_password` remet `is_active=True`. Un compte désactivé par un admin peut donc se réactiver seul avec « mot de passe oublié ».

**Risque**
Erreur 500 dès qu'un utilisateur a fait ou traité un retrait.

**À faire**
Désactiver et anonymiser le compte (`is_active=False`, email remplacé) au lieu de le supprimer.

Ajouter un champ distinct (par exemple `blocked_by_admin`), refusé par le login, le `PermissionsChecker` et `set_new_password`.

---

## 🟡 12. Identifiants GDMS non vérifiés côté app

**Constat**
Les routes owner qui agissent sur des vouchers, des clients ou des bornes transmettent à GWN des identifiants (`voucher_id`, `client_id`, MAC) reçus du client, sans vérifier qu'ils appartiennent au réseau de l'owner.

**À faire**
Vérifier, avec deux réseaux de test, qu'un `voucher_id` du réseau B envoyé avec le `networkId` de A est refusé par GWN. S'il est accepté, vérifier l'appartenance côté app. Les bornes sont maintenant en base (`Gdms`) : on peut contrôler les MAC.

---

## 🟡 13. Code mort qui pourrait être réutilisé par erreur

**Constat**
- `provision_gdms` (`app/gdms/api_gdms.py:823`) n'est pas branché.
- `HmacGen.hmac_compare` (`app/api_extern/djomy.py:19`), l'ancienne vérification de signature, est toujours présente.

**Risque**
Si on réutilise `hmac_compare`, on accepte de faux webhooks.

**À faire**
Supprimer `hmac_compare` et `provision_gdms`.

---

## 🟡 14. Journal d'audit, rapprochement Djomy, supervision, sauvegardes, conformité

- **Journal d'audit** : une table `AuditLog` (qui, quoi, quand, IP, avant/après), en ajout seulement. Elle couvre les retraits (prise en charge, acceptation, refus), les changements de commission et de prix, les owners, les réinitialisations de mot de passe par un admin et les connexions échouées.
- **Rapprochement quotidien** : comparer les paiements Djomy de la veille avec les `Transaction` en base, et les retraits `completed` avec les relevés Mobile Money.
- **Supervision** : Sentry (`send_default_pii=False`) et des alertes sur les tâches webhook en échec, `VoucherGenerationError`, les SMS en échec, les `PENDING` anciens, les retraits `pending` depuis plus de 24 h et les rejets pour écart de montant.
- **Sauvegardes** : un `pg_dump` quotidien chiffré, stocké hors du serveur, avec une restauration testée chaque mois.
- **Conformité** : à voir avec Djomy et un juriste. Fonds détenus pour les owners, KYC avant le premier retrait, données personnelles (emails importés de GWN), durée de conservation.

---

## À vérifier en sandbox Djomy

Ce sont des hypothèses du code à confirmer avec de vrais webhooks.
1. `paidAmount` est bien le **montant brut** payé par le client. Si c'était le montant net, tous les paiements seraient rejetés.
2. La signature `X-Webhook-Signature: v1:<hex>` correspond bien à `HMAC-SHA256(clientSecret, corps brut)`.
3. Statuts réellement envoyés : `SUCCESS`, `PENDING`, `FAILED`, et peut-être d'autres, aujourd'hui ignorés.
4. Présence de `paidAmount` dans les webhooks `PENDING` et `FAILED` (le schéma l'accepte absent ; un `SUCCESS` sans `paidAmount` est rejeté).
5. `payerIdentifier` tient en 20 caractères.

---

---

---

---

---

## Ordre de correction conseillé

1. **Secrets** : révoquer le mot de passe Gmail, pousser l'historique nettoyé, nouvelle clé JWT sur le serveur.
2. **Configuration de prod** : `DJANGO_SETTINGS_MODULE=config.production` dans le `.env` du serveur, `DEBUG` booléen dans `settings.py`.
3. **Retraits manuels** : référence de paiement, interdiction de traiter son propre retrait, permissions du groupe propriétaire.
4. **Rattrapage des `PENDING`** (endpoint de statut Djomy).
5. **Gestion des gérants** et **limite de requêtes**.
6. Les autres points 🟠, puis 🟡.
