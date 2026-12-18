from django.db import models
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin

from app.users.managers import UserManager
from app.commone.models import Base
from django.utils import timezone

class User(AbstractBaseUser,PermissionsMixin,Base):

    OWNERSYSTEME = "ownersysteme"
    ADMIN = "admin"
    OWNERMICROTIK = "ownermicrotik"

    users_choices = (
        (ADMIN, "admin",),
        (OWNERMICROTIK, "owner microtik",),
    )

    first_name = models.CharField(max_length=50)
    last_name = models.CharField(max_length=50)
    email = models.EmailField(unique=True,null=False)
    phone_number = models.CharField(max_length=10)
    address = models.CharField(max_length=50,null=True)
    username = None
    user_type = models.CharField(max_length=20, default=OWNERMICROTIK, choices=users_choices)
    is_active = models.BooleanField(default=True)
    is_superuser = models.BooleanField(default=False)   # jamais superuser par accident (create, admin, fixture)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name","phone_number"]

    objects = UserManager()

    @property
    def get_username(self):
        return f"{self.first_name} {self.last_name}"

    def __str__(self):
        return self.email

    def clean(self):
        # On valide le modèle sans exécuter le clean() de AbstractBaseUser
        super(AbstractBaseUser, self).clean()





