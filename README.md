# DjantoWifi : migration des réseaux GWN

Ces commandes chargent en base les réseaux du compte GWN Cloud (GDMS), leurs propriétaires et leurs bornes.

Chaque commande est donnée deux fois :

- **Local** : à lancer depuis la racine du projet ;
- **Docker** : à lancer depuis la racine du projet, avec les conteneurs démarrés (`docker compose up -d`).

En Docker, le projet est monté dans `/app` : les fichiers générés (`migration_2.py`) apparaissent aussi sur ta machine.

> ⚠️ `config/settings.py` utilise actuellement SQLite (`db.sqlite3`). Les données vont dans cette base tant que le bloc Postgres n'est pas réactivé.

---

## 0. Prérequis (une seule fois)

Variables nécessaires dans `.env` :

- les accès GWN (`GWN_SECRET_KEY`, etc.) ;
- `TEMPLATE_NETWORK_ID` : le réseau modèle, qui n'est pas importé ;
- `DJANTO_DOMAINE` : le domaine utilisé dans les liens des emails ;
- `CELERY_BROKER_URL` : RabbitMQ, pour l'envoi des emails.

Appliquer les migrations, dont les nouvelles migrations des retraits `finances 0005` et `0006` :

```sh
# Local
python manage.py migrate

# Docker
docker compose exec web python manage.py migrate
```

Créer les groupes de permissions. Sans eux, les propriétaires sont liés sans groupe :

```sh
# Local
python manage.py loaddata app/permissions/initial_group.json
python manage.py add_permissions

# Docker
docker compose exec web python manage.py loaddata app/permissions/initial_group.json
docker compose exec web python manage.py add_permissions
```

---

## 1. Récupérer les réseaux depuis GWN

En **lecture seule** : rien n'est modifié sur GWN. La commande écrit `migration_2.py` en quelques minutes.

```sh
# Local
python export_gdms_networks.py

# Docker
docker compose exec web python export_gdms_networks.py
```

- Ordre et emails des propriétaires : repris de `migration_1.py`.
- Nouveaux réseaux : ajoutés à la fin, avec des emails à `None`. Complète `owner_mail_1` / `owner_mail_2` à la main si besoin.
- Bornes de chaque réseau : dans la clé `"devices"`.
- Autre fichier de sortie : `-o autre.py`. Autre fichier de référence pour l'ordre et les emails : `-r migration_2.py`.

---

## 2. Vérifier l'import sans rien écrire

```sh
# Local
python manage.py import_gdms_networks --create-users --dry-run

# Docker
docker compose exec web python manage.py import_gdms_networks --create-users --dry-run
```

Le résumé final indique :

- les réseaux créés, mis à jour ou ignorés ;
- les comptes qui seraient créés ;
- les bornes.

Rien n'est enregistré et aucun email ne part.

---

## 3. Importer en base

```sh
# Local
python manage.py import_gdms_networks --create-users

# Docker
docker compose exec web python manage.py import_gdms_networks --create-users
```

Ce que fait l'import :

- **Réseaux** : créés, ou mis à jour (nom, SSID, isolation). Le wallet, la commission et l'abonnement ne sont jamais modifiés.
- **Propriétaires** : `owner_mail_1` et `owner_mail_2` sont liés au réseau avec le groupe `proprietaire-network`. Pour changer de groupe, modifie `OWNER_GROUPS` en haut de `app/gdms/management/commands/import_gdms_networks.py`.
- **Comptes manquants** (`--create-users`) :
  - le compte est créé en `OWNERMICROTIK`, inactif et sans mot de passe ;
  - la personne reçoit un email avec un lien « définir votre mot de passe », qui active aussi son compte ;
  - le lien est valable **2 heures** ; après, elle utilise « Mot de passe oublié ».
- **Bornes** : créées ou mises à jour, et rattachées au bon réseau si elles ont été déplacées sur GWN. Rien n'est jamais supprimé.
- **Réseaux ignorés** : le réseau modèle et les réseaux sans propriétaire.

Le worker Celery doit tourner pour que les emails partent :

```sh
# Local (autre terminal)
celery -A config worker --loglevel=info

# Docker : le service celery_worker démarre avec docker compose up
docker compose ps
```

---

## 4. Plus tard : nouveaux réseaux

Les deux étapes se relancent sans risque, et l'import ne crée jamais de doublon :

```sh
# Local
python export_gdms_networks.py -r migration_2.py
python manage.py import_gdms_networks --create-users --dry-run
python manage.py import_gdms_networks --create-users

# Docker
docker compose exec web python export_gdms_networks.py -r migration_2.py
docker compose exec web python manage.py import_gdms_networks --create-users --dry-run
docker compose exec web python manage.py import_gdms_networks --create-users
```

`-r migration_2.py` garde l'ordre et les emails que tu as complétés dans `migration_2.py`.

---

## Options de l'import

| Option | Effet |
|---|---|
| `--dry-run` | tout exécuter puis tout annuler : rien n'est écrit, aucun email ne part |
| `--create-users` | créer les comptes des emails inconnus et leur envoyer le lien de mot de passe |
| `--no-email` | avec `--create-users` : créer les comptes sans envoyer d'email |
| `--include-without-owner` | importer aussi les réseaux sans propriétaire (réseaux de test) |
| `fichier.py` | lire un autre fichier que `migration_2.py` |

---

## À savoir

- Les réseaux importés n'ont **ni abonnement ni frais de configuration payés**. Les routes protégées par `has_subscription=True` leur sont refusées tant que ce n'est pas renseigné.
- `migration_1.py` et `migration_2.py` contiennent les emails des gérants : **ne pas les commiter**.


cd ~/back
rm -rf jwt-signing.pem jwt-signing.pub
touch jwt-signing.pem jwt-signing.pub
ls -la jwt-signing.pem jwt-signing.pub