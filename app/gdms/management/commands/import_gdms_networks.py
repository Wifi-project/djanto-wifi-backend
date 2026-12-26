
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app.gdms.models import Gdms, Network, NetworkOwner
from app.gdms.utils import PermissionGroupEnum
from app.permissions.models import PermissionGroup
from app.users.models import User
from app.gdms.management.commands.migration import networks as dict_networks
from django.utils import timezone
from datetime import datetime, timedelta




class Command(BaseCommand):
    help = "Importe les réseaux, propriétaires et bornes GWN depuis un fichier d'export (migration_2.py)."
    # ------------------------------------------------------------------ #
    def handle(self, *args, **opts):

        print('########################################')
        print("la migration des donnees.")

        user,_ = User.objects.get_or_create(
            email = "fode.dounoh.5@gmail.com",
            defaults={
                "first_name": "Sekou",
                "last_name": "Camara",
                "phone_number": "627205321",
                "address": "kankan",
                "user_type": User.OWNERMICROTIK
            }
            )
        
        group = PermissionGroup.objects.prefetch_related('permissions').filter(slug=PermissionGroupEnum.PROPRIETAIRE_NETWORK.value).first()
        permissions = group.permissions.values_list(flat=True)

        for data in dict_networks:
            networkId = data.get('networkId')
            name= data.get("name")
            ssidId = data.get("ssidId")
            owner_mail_1 = data.get("owner_mail_1")
            # owner_mail_2 = data.get("owner_mail_2")

            if not networkId or not name or not ssidId or not owner_mail_1:
                continue

            if Network.objects.filter(name=name).exists():
                continue

            network_data = {
                "name": name,
                "network_id": networkId,
                "site_id": ssidId,
                "configuration_paid":True,
                'subscription_at': timezone.now().date(),
                "subscription_expire_at": timezone.now() + timedelta(days=31)
            }

            devices = data.get("devices")
            add_devices = []

            with transaction.atomic():
                network = Network.objects.create(**network_data)

                if devices and len(devices)> 0:
                    add_devices = [{
                        "network": network,
                        "gdms_site_id":ssidId,
                        "mac_address":d.get("mac"),
                        "password": d.get("apType","AZErityre123"),
                        "device_add": True 
                        } for d in devices if d.get("mac") ]

                owner = NetworkOwner.objects.create(
                    network=network,
                    user=user, 
                    )

                owner.group_permissions.add(group)
                owner.permissions.add(*permissions)

                if add_devices:
                    for d in add_devices:
                        Gdms.objects.create(**d)

        print("la migration terminer avec success.")