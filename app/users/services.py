import string
import secrets
from app.users.models import User
from ninja.errors import HttpError
from django.contrib.auth.hashers import make_password
from app.utils.password_check import check_security_password
from app.commone.email import (
    send_mail_creation,
    send_mail_password_update,
    send_password_reset_mail,
    send_mail_registration,
    )
from urllib.parse import unquote
from app.users.tokens import ACTIVATION, RESET, make_token, read_token



def user_creation(data:dict=[str,str | bool] ):
    from app.permissions.models import PermissionGroup
    from app.gdms.utils import PermissionGroupEnum

    type_user = data.get('user_type','')

    if User.objects.filter(email=data['email']).exists():
        raise HttpError(
            status_code=404,
            message="Un utilisateur avec ce mail exist"
        )

    result = {}
    password=data.pop('password')
    if password:
        result = check_security_password(password=password)
    else:
        password = secrets.token_urlsafe(9)

    if result.get("status") is False:
        return result
    
    user = User.objects.create_user(
        **data,
        password=password,
        is_active=False
    )

    group = None
    if type_user == User.OWNERMICROTIK:
        group = PermissionGroup.objects.filter(slug=PermissionGroupEnum.INIT_PROPRIETAIRE_NETWORK.value).first()
    if type_user == User.ADMIN:
        group = PermissionGroup.objects.filter(slug = PermissionGroupEnum.ADMINISTRATION.value).first()

    if group:
        group.users.add(user)
    username = f'{user.first_name} {user.last_name}'

    token = make_token(user, ACTIVATION)
    

    send_mail_creation(username=username,email=user.email,pwd=password,activation_token=token)
    return user


def register_owner_service(data: dict) -> User:
    """
    Inscription libre : le type de compte est imposé (propriétaire de réseau),
    jamais choisi par l'utilisateur. Le compte reste inactif jusqu'à l'activation par mail.
    """
    from django.db import IntegrityError, transaction
    from app.permissions.models import PermissionGroup
    from app.gdms.utils import PermissionGroupEnum

    email = User.objects.normalize_email(data['email']).strip()
    password = data['password']

    if data.get('password_confirm') is not None and data['password_confirm'] != password:
        raise HttpError(400, "Les mots de passe ne correspondent pas.")

    security_check = check_security_password(password=password)
    if security_check.get("status") is False:
        raise HttpError(400, security_check["message"])

    if User.objects.filter(email__iexact=email).exists():
        raise HttpError(409, "Un utilisateur avec ce mail existe déjà.")

    try:
        with transaction.atomic():
            user = User.objects.create_user(
                email=email,
                password=password,
                first_name=data['first_name'].strip(),
                last_name=data['last_name'].strip(),
                phone_number=data['phone_number'].strip(),
                address=data.get('address'),
                user_type=User.OWNERMICROTIK,
                is_active=False,
                is_staff=False,
                is_superuser=False,
            )
            group = PermissionGroup.objects.filter(slug=PermissionGroupEnum.INIT_PROPRIETAIRE_NETWORK.value).first()
            if group:
                group.users.add(user)
    except IntegrityError:
        raise HttpError(409, "Un utilisateur avec ce mail existe déjà.")

    token = make_token(user, ACTIVATION)
    send_mail_registration(
        username=f"{user.first_name} {user.last_name}",
        email=user.email,
        activation_token=token,
    )
    return user


def user_activation_service(token):
    # Lien à usage unique : une fois le compte activé, le même lien est refusé.
    user = read_token(unquote(token), ACTIVATION)

    if user.is_active:
        raise HttpError(400, "Ce compte est déjà activé.")

    user.is_active = True
    user.save(update_fields=['is_active'])

    return {"status": "success", "message": "Compte activé avec succès !"}



def forgot_password_service(email):
    try:
        user = User.objects.get(email=email)
    except User.DoesNotExist:
        return {"status": "success", "message": "Un lien de réinitialisation a été envoyé."}

    reset_token = make_token(user, RESET)

    username = f"{user.first_name} {user.last_name}".strip() or "Utilisateur"

    send_password_reset_mail(
        username=username,
        email=user.email,
        reset_token=reset_token
    )

    return {"status": "success", "message": "Un lien de réinitialisation a été envoyé."}



def set_new_password(token,new_password1,new_password2):
    # Lien à usage unique : une fois le mot de passe changé, le même lien est refusé.
    user = read_token(token, RESET)

    if new_password1 != new_password2:
        raise HttpError(
            status_code=404,
            message="les mots de passes ne se correspondent pas."
        )

    security_check = check_security_password(password=new_password1)
    if security_check.get("status") is False:
        return security_check

    user.set_password(new_password1)
    user.is_active = True
    user.save()

    return {"status": "success", "message": "Votre mot de passe a été réinitialisé avec succès !"}



def update_user_service(user:User,data:dict=[str,str | bool]):
    
    for attr, value in data.items():
        setattr(user, attr, value)
    user.save()

    return user


def retrive_user_service(slug:str):
    user = User.objects.filter(slug=slug).first()

    if not user:
        raise HttpError(
            status_code=404,
            message="Aucun utilisateur correspondant à ce slug."
        )
    
    return user



def reset_password(user:User,password:str):
    # try:
    #     user = User.objects.get(slug=slug)
    # except User.DoesNotExist:
    #     return HttpError(
    #         status_code=400,
    #         message="Aucun utilisateur existant pour ce slug."
    #     )
    user.password=make_password(password)
    user.save()
    username = f'{user.first_name} {user.last_name}'

    send_mail_password_update(username=username, email=user.email,new_pwd=password)
    
    return True


