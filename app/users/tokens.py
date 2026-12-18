"""
Jetons des liens envoyés par email : activation de compte et réinitialisation du mot de passe.

POURQUOI CE FICHIER ?
Avant, chaque lien était fabriqué avec `TimestampSigner().sign(user.email)`. Ce jeton contenait
seulement l'email + une date + une signature. Deux problèmes :

  1. Interchangeable : le même calcul servait pour l'activation ET pour la réinitialisation.
     Un lien d'activation (valable 24 h) était donc accepté par la page « nouveau mot de passe ».
  2. Réutilisable : tant qu'il n'avait pas expiré, le même lien marchait autant de fois qu'on
     voulait. Quelqu'un qui retrouve l'email (boîte partagée, transfert, historique) pouvait
     redéfinir le mot de passe après le vrai propriétaire.

LES DEUX PROTECTIONS AJOUTÉES :

  1. Un « salt » différent par usage (activation / reset). La signature dépend du salt :
     un jeton signé pour « activation » a une signature fausse quand on le vérifie pour « reset ».
  2. Une empreinte de l'état du compte, mise dans le jeton. Dès que le lien a servi
     (compte activé, mot de passe changé), l'état du compte change, l'empreinte ne correspond
     plus, et le lien est refusé, même s'il n'a pas encore expiré.
     C'est le même principe que le PasswordResetTokenGenerator de Django.

À QUOI RESSEMBLE UN JETON ?
    "awa@test.com|3f9a1c...e2:1tYxZa:Q2bF...k"
     └── email ──┘└empreinte┘└date┘└signature┘
La date et la signature sont ajoutées par TimestampSigner. Rien n'est chiffré (l'email est
lisible) : la signature garantit seulement que personne n'a modifié le jeton, et qu'il vient
bien du serveur (elle dépend de SECRET_KEY, que seul le serveur connaît).
"""
import hashlib

from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from ninja.errors import HttpError

from app.users.models import User

# Les deux usages possibles. Ce sont aussi les noms utilisés dans le salt (voir _signer).
ACTIVATION = "activation"
RESET = "reset"

# Durée de validité de chaque type de lien, en secondes.
# Vérifiée à la lecture : la date de création est dans le jeton (TimestampSigner).
MAX_AGE = {
    ACTIVATION: 24 * 3600,   # 24 heures : l'utilisateur vient de s'inscrire, on lui laisse le temps.
    RESET: 2 * 3600,         # 2 heures : un lien qui change le mot de passe doit vivre peu de temps.
}

# Messages renvoyés au front. Un seul message pour « faux » et « déjà utilisé » :
# on ne dit pas à un attaquant pourquoi son jeton est refusé.
MESSAGES = {
    ACTIVATION: {
        "expired": "Le lien d'activation a expiré. Veuillez demander un nouveau lien.",
        "invalid": "Lien d'activation invalide ou déjà utilisé.",
    },
    RESET: {
        "expired": "Le lien de réinitialisation a expiré (valable 2 heures). Veuillez refaire une demande.",
        "invalid": "Lien de réinitialisation invalide ou déjà utilisé.",
    },
}


def _signer(purpose: str) -> TimestampSigner:
    # TimestampSigner signe avec SECRET_KEY + le salt. Avec un salt différent par usage,
    # la signature d'un jeton « activation » est fausse quand on le vérifie comme « reset » :
    # les deux types de liens ne peuvent plus être échangés.
    # "djanto.users." évite toute collision avec un autre usage de TimestampSigner dans le projet.
    return TimestampSigner(salt=f"djanto.users.{purpose}")


def _state(user: User) -> str:
    """Empreinte de l'état du compte : elle change dès que le lien a servi."""
    # On assemble les champs qui changent quand le lien est utilisé :
    # - user.pk        : lie le jeton à CE compte (même si un email est réutilisé plus tard) ;
    # - user.password  : le hash du mot de passe change après une réinitialisation
    #                    -> le lien de réinitialisation devient invalide ;
    # - user.is_active : passe de 0 à 1 à l'activation -> le lien d'activation devient invalide ;
    # - user.last_login: change à chaque connexion enregistrée -> un vieux lien oublié
    #                    dans une boîte mail ne sert plus après une connexion.
    raw = f"{user.pk}|{user.password}|{int(user.is_active)}|{user.last_login}"
    # On ne met pas ces valeurs telles quelles dans le jeton (le hash du mot de passe ne doit
    # pas circuler par email) : on en garde une empreinte SHA-256, impossible à inverser.
    # 24 caractères hexadécimaux (96 bits) suffisent : on compare, on ne protège pas un secret.
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def make_token(user: User, purpose: str) -> str:
    """Fabrique le jeton à mettre dans le lien envoyé par email."""
    # Contenu : "email|empreinte". TimestampSigner y ajoute la date et la signature.
    # L'email permet de retrouver le compte à la lecture ; l'empreinte rend le lien à usage unique.
    return _signer(purpose).sign(f"{user.email}|{_state(user)}")


def read_token(token: str, purpose: str) -> User:
    """
    Vérifie un jeton reçu du front et renvoie l'utilisateur concerné.
    Lève HttpError(400) si le lien est expiré, modifié, d'un autre type, ou déjà utilisé.
    """
    messages = MESSAGES[purpose]
    try:
        # unsign() vérifie, dans cet ordre :
        #  - la signature (SECRET_KEY + salt de CET usage) : faux jeton, jeton modifié ou jeton
        #    d'un autre type -> BadSignature ;
        #  - l'âge du jeton : plus vieux que MAX_AGE -> SignatureExpired.
        # `token or ""` : un jeton absent (None) est traité comme un jeton faux, pas comme un crash.
        value = _signer(purpose).unsign(token or "", max_age=MAX_AGE[purpose])
    except SignatureExpired:
        # SignatureExpired hérite de BadSignature : il doit être attrapé EN PREMIER
        # pour afficher le bon message (« expiré » plutôt que « invalide »).
        raise HttpError(400, messages["expired"])
    except BadSignature:
        raise HttpError(400, messages["invalid"])

    # La signature est bonne : on sépare "email|empreinte".
    # rpartition coupe au DERNIER "|" : l'empreinte n'en contient jamais, donc même un email
    # inhabituel reste entier. Sans "|" (ancien format de jeton), sep est vide.
    email, sep, state = value.rpartition("|")
    user = User.objects.filter(email=email).first() if sep else None

    # Usage unique : on recalcule l'empreinte avec l'état ACTUEL du compte.
    # Si le compte a été activé, ou si son mot de passe a changé depuis l'envoi du lien,
    # l'empreinte n'est plus la même -> le lien a déjà servi -> refusé.
    if user is None or state != _state(user):
        raise HttpError(400, messages["invalid"])
    return user
