from __future__ import annotations
from typing import TYPE_CHECKING
import secrets
from ninja import Router
from ninja_simple_jwt.auth.ninja_auth import HttpJwtAuth
from ninja.pagination import paginate, LimitOffsetPagination 
from app.users.models import User
from typing import List
from http import HTTPStatus
from ninja.errors import HttpError
from app.users.schemas import (
    UserInSchema,UserOutSchema, 
    UserUpdate, 
    UserPasswordUpdate, 
    UserPasswordUpdateMe,
    UserRetrieveScheama,
    CurrentUserSchema,
    ActivationSchema,
    ForgotPassWord,
    ResponseMessage,
    NewPassWord,
    RegisterSchema,
    UserAdminUpdate,
    )

from app.users.services import (
    user_creation, update_user_service,
    reset_password,retrive_user_service,
    user_activation_service,
    set_new_password,
    forgot_password_service,
    register_owner_service,
    )

from django.contrib.auth.hashers import check_password
from app.utils.password_check import check_security_password

from app.permissions.checker import PermissionsChecker
from app.permissions.enum_permissions import PermissionsEnum


user_router = Router(tags=['Users'])

@user_router.get('/me', response=CurrentUserSchema,auth=[PermissionsChecker()])
def get_current_user(request):
    user_id = request.user
    return user_id


@user_router.patch('/me', response=CurrentUserSchema, auth=PermissionsChecker())
def update_current_user(request, user_info:UserUpdate) -> CurrentUserSchema:
    user = request.user

    return update_user_service(
        user=user, 
        data=user_info.model_dump(exclude_unset=True)
        )


@user_router.post('/me/reset_password/', auth=PermissionsChecker())
def current_user_reset_password(request,data:UserPasswordUpdateMe) -> dict[int,str]:
    user = request.user

    if not check_password(data.password, user.password):
        raise HttpError(400, "L'ancien mot de passe est incorrect")

    if data.password == data.new_password:
        raise HttpError(400, "Le nouveau mot de passe doit être différent de l'ancien")

    reset_password(user=user,password=data.new_password)
    return {200:"Mot de pass modifier avec success"}

    
@user_router.delete('/me/delete/', auth=PermissionsChecker())
def current_user_delete(request):
    user = request.user
    user.delete()
    return {'message':"Compte supprimer avec success"}


@user_router.get(
        '/profile/users', 
        response=List[UserOutSchema], 
        auth=PermissionsChecker(permissions=[PermissionsEnum.USER_READ_ALL_USERS])
        )  
@paginate(LimitOffsetPagination, page_size=10)  
def user_list(request):
    return User.objects.all()


@user_router.get(
        '/profile/users/{slug}',
        auth=PermissionsChecker(permissions=[PermissionsEnum.USER_READ]), 
        response=UserRetrieveScheama,
        )  
def user_retrieve(request, slug:str)-> UserRetrieveScheama:
    return retrive_user_service(slug=slug)


@user_router.post(
        '/profile/users/', 
        auth=PermissionsChecker(permissions=[PermissionsEnum.USER_CREATE]),
        response=UserOutSchema,
        summary="[Admin] Créer un utilisateur (administrateur ou gérant de réseau)",
        description=(
            "Réservée à l'administration (permission `user:create`). "
            "`user_type` = `admin` crée un administrateur (groupe « administration ») ; "
            "`user_type` = `ownermicrotik` crée un gérant de réseau (groupe « init-proprietaire-network »). "
            "Le compte est inactif jusqu'à l'activation par le lien envoyé par mail."
        ),
        )
def create_user(request,user:UserInSchema) -> UserOutSchema:
    return user_creation(data=user.model_dump())


@user_router.post(
        '/register/',
        response={201: UserOutSchema},
        summary="Inscription publique d'un gérant de réseau",
        description=(
            "Inscription publique. Le type de compte est toujours « propriétaire de réseau » ; "
            "le compte est inactif jusqu'à l'activation via le lien reçu par mail "
            "(POST /users/profile/activate/)."
        ),
        )
def register(request, data: RegisterSchema):
    return 201, register_owner_service(data=data.model_dump())


@user_router.post(
        '/profile/activate/', 
        response=ResponseMessage
        )
def activate_user_account(request, payload: ActivationSchema):
    return user_activation_service(token=payload.token)


@user_router.patch(
        'profile/forgot/password/',
        response=ResponseMessage,
        description="reinitialiser un mot de passe oublier"
        )
def forgot_password(request,data:ForgotPassWord) -> ResponseMessage:
    return forgot_password_service(data.email)


@user_router.patch(
        'profile/reset/password/{token}/',
        response=ResponseMessage,
        description="Saisir le nouveau mot de pass"
        )
def new_password(request,token:str,data:NewPassWord) -> ResponseMessage:
    return set_new_password(
        token=token, 
        new_password1=data.password_1,
        new_password2=data.password_2
        )


@user_router.patch(
        '/profile/users/{slug}',
        response=UserOutSchema, 
        auth=PermissionsChecker(permissions=[PermissionsEnum.USER_UPDATE])
        )
def update_user(request,slug,data:UserAdminUpdate)-> UserOutSchema:
    user = User.objects.filter(slug=slug).first()
    return update_user_service(
                user=user,
                data=data.model_dump(exclude_unset=True)
                )


@user_router.post(
        'profile/users/reset_password/',
        auth=PermissionsChecker(permissions=[PermissionsEnum.USER_RESET_PASSWORD]),
        description="permettre a un admin de reinitialiser le mot de passe d'un user"
        )
def user_reset_password(request,data:UserPasswordUpdate) -> dict[int,str]:
    password = secrets.token_urlsafe(9)
    
    try:
        user = User.objects.get(email=data.email)
    except User.DoesNotExist:
        raise HttpError(
            status_code=404,
            message="Aucun utilisateur trouver avec ce mail"
        )
    check_pass = check_security_password(password=password)
    if check_pass['status'] is False:
        return check_pass
    
    reset_password(user=user,password=password)

    return {200:"Le mot de passe modifier avec success.\n Veillez consulter votre mail."}


@user_router.delete(
        'profile/users/{slug}/',
        auth=PermissionsChecker(permissions=[PermissionsEnum.USER_DELETE])
        )
def delete_user(request,slug):
    try:
        user = User.objects.get(slug=slug)
    except Exception as e:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Utilisateur avec ce slug nexiste pas"
        )
    user.delete()

    return {'message':"Utilisateur supprimer avec success."}

