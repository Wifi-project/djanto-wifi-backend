import os 
from decimal import Decimal
import hmac
import hashlib
from ninja.errors import HttpError
from app.utils.get_api import get_data, post_data
from app.api_extern.auth_manager import auth
from app.api_extern.baseService import BaseService
from django.core.mail import send_mail
from config import settings

class HmacGen:
    @staticmethod
    async def hmac_generate(secret_key:str,api_key:str) -> str:

        return hmac.new(key=secret_key.encode(),msg=api_key.encode(),digestmod=hashlib.sha256).hexdigest()

    @staticmethod
    async def hmac_compare(secrete_key:str,payload:dict,signature:str) -> bool:
        new_signare = await HmacGen.hmac_generate(secret_key=secrete_key, api_key=payload)
        
        if not hmac.compare_digest(new_signare, signature):
            raise HttpError(
                status_code=404,
                message="Incorrect webhook hmac."
            )

        return True

    @staticmethod
    def verify_webhook_signature(secret_key: str, raw_body: bytes, signature_header: str) -> bool:
        version, sep, received = signature_header.partition(":")
        if not sep or version != "v1":
            return False  
        if not secret_key:
            return False   

        expected = hmac.new(secret_key.encode(), raw_body, hashlib.sha256).hexdigest()

        return hmac.compare_digest(expected, received.strip().lower())

class DjomyClient(BaseService):

    def __init__(self):
        self.api_key = os.getenv('DJOMY_API_KEY',)
        self.secret_key = os.getenv('DJOMY_SECRET_KEY',)
        self.base_url = os.getenv("BASE_URL",)
        self.code = "djomy"
        self.return_url = "https://www.test.com"

    
    def urls(self,url:str) -> str:
        url_data = {
            "auth":f"{self.base_url}auth",
            "cashin":f"{self.base_url}payments",
            "cashout":f"{self.base_url}payout-orders"
        }
        return url_data.get(url)


    async def authentication(self):
        url = self.urls(url="auth")
        x_api_key = await self.signature()

        headers = {
            'Content-Type': 'application/json',
            'X-API-KEY': x_api_key,
        }

        response = await post_data(
            url=url,
            payload={},
            headers=headers
        )

        if response.get('status') == "success": 
            message = response.get('message',{})
            data = message.get('data')
            if "accessToken" in data:
                return data.get("accessToken")

        send_mail(
            subject="Erreur d'authentification djomy",
            message=f"une erreur d'authentification s'est produit {response}",
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[settings.ADMIN_EMAIL],
            fail_silently=True,  
        )
        return None


    async def get_token(self):
        token = await auth(
            call_aut=self.authentication,
            code=self.code,
            expire_time_init=3000
        )
        return token


    async def signature(self):
        hmac_signature = await HmacGen.hmac_generate(
            secret_key = self.secret_key,
            api_key = self.api_key
            )
                
        return f"{self.api_key}:{hmac_signature}"


    async def send_request(self,url:str, payload:dict |None = None):
        signature = await self.signature()
        token = await self.get_token()

        if not token:
            raise HttpError(
                status_code=500,
                message="erreur un soucis avec le paiement veillez reesayer plustard."
            )

        headers = {
            'Content-Type': 'application/json',
            'Authorization': f"Bearer {token}",
            'X-API-KEY': signature
        }

        response = await post_data(url=url,payload=payload,headers=headers)

        if response.get('status'):
            message = response.get('message')
            data = message.get('data')
            if data:
                return data
            
        send_mail(
            subject="Erreur de payement",
            message=f"une erreur s'est produit pendant le paiement {response}",
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[settings.ADMIN_EMAIL],
            fail_silently=True,  
        )
        return None


    async def payeIn(self,amount:Decimal,method:str,number:str,reference:str, description:str):
        url = self.urls(url='cashin')

        payload = {
                "paymentMethod": method,
                "payerIdentifier": number,
                "amount": int(amount),
                "countryCode": "GN",
                "description": description,
                "merchantPaymentReference": reference,
                "returnUrl": self.return_url,
            }

        return await self.send_request(url=url,payload=payload)
        


    async def payOut(self,message:str,amount:Decimal,beneficiary_name:str,number:str,provider:str):
        url = self.urls(url='cashout')

        items = {
            "message": message,
            "amount": int(amount),
            "beneficiary":{
                "name": beneficiary_name
            },
            "destination": {
                "type": "WALLET",
                "countryCode": "GN",
                "currencyCode": "GNF",
                "account": {
                    "accountNumber":number,
                    "providerCode": provider
                }
            }
        }

        payload = {
            'description': message,
            'items': [items]
        }

        return await self.send_request(url=url,payload=payload)


    async def payout_status(self, payout_id: str) -> str | None:
        """
        Statut d'un ordre de paiement (SUCCESS, FAILED, PENDING...), ou None si inconnu.

        ⚠️ Endpoint NON VÉRIFIÉ : la documentation Djomy n'est pas publique. On suppose
        GET {base_url}/payout-orders/{id} avec la même authentification que les POST.
        Surcharger le chemin avec DJOMY_PAYOUT_STATUS_PATH (ex. "/payout-orders/{id}").
        """
        path = os.getenv("DJOMY_PAYOUT_STATUS_PATH", "/payout-orders/{id}").format(id=payout_id)
        token = await self.get_token()
        if not token:
            return None

        headers = {
            'Content-Type': 'application/json',
            'Authorization': f"Bearer {token}",
            'X-API-KEY': await self.signature(),
        }
        response = await get_data(url=f"{self.base_url}{path}", headers=headers)
        if response.get("status") != "success":
            return None

        body = response.get("message") or {}
        data = body.get("data", body) if isinstance(body, dict) else {}
        if isinstance(data, dict):
            status = data.get("status")
            items = data.get("items") or []
            if not status and items and isinstance(items[0], dict):
                status = items[0].get("status")
            return str(status).upper() if status else None
        return None


    def webhook_signature_check(self, raw_body: bytes, signature_header: str) -> bool:
        return HmacGen.verify_webhook_signature(
            secret_key=self.secret_key,
            raw_body=raw_body,
            signature_header=signature_header,
        )


djomy_client = DjomyClient()