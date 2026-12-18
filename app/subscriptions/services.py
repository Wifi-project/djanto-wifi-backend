from __future__ import annotations
from ninja.errors import HttpError
from http import HTTPStatus
from django.db.models import Q
from typing import TYPE_CHECKING
from app.api_extern.adapterPayement import AdapterPayement
from app.subscriptions.models import (
    SubscriptionCategorie, 
    SubscriptioPriceBase,

    )
from asgiref.sync import sync_to_async, async_to_sync
from decimal import Decimal
# from app.subscriptions.tasks import subscription_webhook_task
from app.transactions.models import Transaction,TransactionStatus,TransactionType,PaymentMethod
from app.subscriptions.models import ConfigurationPrice
from app.gdms.models import Network
from django.utils import timezone
from datetime import timedelta
from app.subscriptions.models import SubscriptionCategorie
import time



#--------------- Prix de base ----------------------~#

def create_price_base_service(data:dict):
    if SubscriptioPriceBase.objects.all().exists():
        raise HttpError(
            status_code = 404,
            message = "Un prix de base existe deja veillez modifier celui ci."
        )
    return SubscriptioPriceBase.objects.create(**data)


def update_price_base_service(slug: str, data: dict) -> SubscriptioPriceBase:
    try:
        instance = SubscriptioPriceBase.objects.get(slug=slug)
    except SubscriptioPriceBase.DoesNotExist:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Aucun prix ne correspond à ce slug"
        )

    for attr, value in data.items():
        setattr(instance, attr, value)
    
    instance.save()
    return instance


#--------------- Categories abonnement ---------------#

def _naturalize_days(days: int = 0, months: int = 0) -> int:
    """Convertit les mois en jours (1 mois = 30 jours)"""
    return days + (months * 30)


def _calcul_price(total_days:int,discount:int):

    if total_days <= 0:
        raise HttpError(
            status_code=400,
            message="La durée totale doit être supérieure à 0"
        )

    if discount < 0 or discount > 100:
        raise HttpError(
            status_code=400,
            message="La remise doit être comprise entre 0 et 100%"
        )

    price_base = SubscriptioPriceBase.objects.filter(is_active=True).first()
    if not price_base:
        raise HttpError(
            status_code=404,
            message="Aucun prix de base actif trouvé"
        )

    discount_decimal = Decimal(str(discount))
    price_base_decimal = price_base.price

    price = price_base_decimal * (Decimal('1') - discount_decimal / Decimal('100'))
    
    return price.quantize(Decimal('0.01')) * total_days



def create_categorie_abonnement(data: dict) -> SubscriptionCategorie:
    days = data.get("days", 0)
    months = data.get("months", 0)
    name = data.get("name", "").strip()
    discount = data.get("discount", 0.0)

    total_days = _naturalize_days(days=days, months=months)
    
    price = _calcul_price(total_days=total_days, discount=discount)

    return SubscriptionCategorie.objects.create(
        name=name,
        days=total_days,
        price=price,
        discount=discount
    )




def update_categorie_abonnement(slug: str, data: dict) -> SubscriptionCategorie:
    instance = SubscriptionCategorie.objects.filter(slug=slug).first()
    if not instance:
        raise HttpError(
            status_code=404,
            message="Aucune subscription existante avec ce slug."
        )

    days = data.pop("days", None)
    months = data.pop("months", None)
    discount = data.pop("discount", None)
    name = data.pop("name", None)

    if days is None and months is None and discount is None and name is None:
        raise HttpError(
            status_code=400,
            message="Il faut au moins un champ à modifier (days, months, discount, name)."
        )

    if name is not None and not name.strip():
        raise HttpError(status_code=400, message="Le nom ne peut pas être vide.")
    if discount is not None and not (0 <= discount <= 100):
        raise HttpError(status_code=400, message="La remise doit être entre 0 et 100.")

    update_data = {}

    total_days = None
    if days is not None or months is not None:
        total_days = _naturalize_days(days=days or 0, months=months or 0)
        if total_days <= 0:
            raise HttpError(
                status_code=400,
                message="La durée totale doit être supérieure à 0."
            )
        update_data["days"] = total_days

    if name is not None:
        update_data["name"] = name

    if discount is not None:
        update_data["discount"] = discount

    if total_days is not None or discount is not None:
        effective_days = total_days if total_days is not None else instance.days
        effective_discount = discount if discount is not None else instance.discount
        update_data["price"] = _calcul_price(
            total_days=effective_days,
            discount=effective_discount,
        )

    for key, value in update_data.items():
        setattr(instance, key, value)
    instance.save()

    return instance

#------------- La suscription aux abonement --------------- #

async def subscrition_abonnement_service(data: dict, network: Network): 
    phone_number = data.get('phone_number', "") 
    category_slug = data.get("category_slug", "") 
    paymentMethod = data.get('paymentMethod', "") 
    
    if not category_slug or not phone_number: 
        raise HttpError( 
            status_code=HTTPStatus.BAD_REQUEST, 
            message="Vous devez sélectionner le type d'abonnement et le numéro pour le paiement." 
        ) 
        
    try: 
        category = await SubscriptionCategorie.objects.aget(slug=category_slug) 
    except SubscriptionCategorie.DoesNotExist: 
        raise HttpError( 
            status_code=HTTPStatus.NOT_FOUND, 
            message="Catégorie d'abonnement non trouvée" 
        ) 

    if not network.configuration_paid:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Vous devez d'abord payer les frais de configurations."
        )
    
    transaction = await Transaction.objects.acreate( 
        phone_number=phone_number,
        amount = category.price,
        network = network,
        category=category, 
        payment_method = paymentMethod,
        status=TransactionStatus.PENDING,
        type = TransactionType.SUBSCRIPTION
    ) 
        
    adapter = AdapterPayement(code="djomy") 
    response = await adapter.payeIn( 
        amount=category.price, 
        method=paymentMethod, 
        reference=transaction.slug, 
        number=phone_number, 
        description="Abonnement access a distance." 
    ) 

    if response and response.get("transactionId"):
        transaction.transaction_id = response.get("transactionId")
        await transaction.asave(update_fields=['transaction_id'])

        network.subscription_at = timezone.now()
        network.subscription_expire_at = timezone.now() + timedelta(days=transaction.category.days)
        await network.asave(update_fields=["subscription_expire_at"])
    
        return {
            'status':'success',
            'message':'payement initier avec success.'
        }


    return {
        'status':'failled',
        'message':'initiation du payement echouer.'
    }



async def init_configuration(data:dict, network_data:dict,user):
    # from app.clients.schemas import PaymentMethod

    price = await  ConfigurationPrice.objects.afirst()
    if not price:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Aucun prix de configuration attribuer."
        )
    
    paymentMethod = data.get('paymentMethod')
    p = paymentMethod.value if not isinstance(paymentMethod, str) else paymentMethod,
    phone = data.get('phone_number')

    payement_db = PaymentMethod.objects.filter(code = p ).afirst()

    if not payement_db:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Veuillez saisir un moyen de paiement valide."
        )

    if not phone:
        raise HttpError(
            status_code=HTTPStatus.BAD_REQUEST,
            message="Veillez choisir un moyen de paiement valide et rassuerer vous de bien saisir le numero"
        )

    network_name = network_data.get("name")
    network_description = network_data.get("description")

    
    transaction = await Transaction.objects.acreate( 
        phone_number= phone,
        amount = price.price,
        network_name = network_name,
        network_description = network_description,
        payment_method = payement_db,
        status=TransactionStatus.PENDING,
        type = TransactionType.CONFIGURATION,
        user = user
    ) 
        
    adapter = AdapterPayement(code="djomy") 
    response = await adapter.payeIn( 
        amount=price.price, 
        method=paymentMethod, 
        reference=transaction.slug, 
        number=phone, 
        description="Suscription a la configuration access a distance." 
    ) 

    if response and response.get("transactionId"):
        transaction.transaction_id = response.get("transactionId")
        await transaction.asave(update_fields=['transaction_id'])

        from app.gdms.services import create_network_service
        network = await create_network_service(data=network_data,user=user)
        if network:
            network.subscription_at = timezone.now()
            network.configuration_paid = True
            network.subscription_expire_at = timezone.now() + timedelta(days=30)
            await network.asave(update_fields=["subscription_expire_at","configuration_paid"])

            return {
                'status':'success',
                'message':'Veuillez confirmer le paiement pour finaliser la creation de votre reseau.'
            }

    return {
        'status':'failled',
        'message':'initiation du payement echouer.'
    }


def return_url_config_service(transaction:Transaction):
    from app.gdms.services import create_network_service

    data = {
        'name': transaction.network_name,
        'description': transaction.network_description
    }

    network =  async_to_sync(create_network_service)(data=data,user=transaction.user)

    if network:
        network.subscription_at = timezone.now()
        network.configuration_paid = True
        network.subscription_expire_at = timezone.now() + timedelta(days=30)
        network.save(update_fields=["subscription_expire_at","configuration_paid"])

        return {
            'status':'success',
            'message':'Le reseau cree avec success'
        }
    
    return {
        'status':'failled',
        'message':'la creation du network a echoué'
    }



def return_url_subscription_service(network:Network, transaction:Transaction):
    """Callback après paiement"""

    network.subscription_at = timezone.now()
    network.subscription_expire_at = timezone.now() + timedelta(days=transaction.category.days)
    network.save(update_fields=["subscription_expire_at"])

    return {
        'status':'success',
        'message':'abonnement effectuer success.'
    }
