from app.api_extern.nimba_sms import send_sms
from asgiref.sync import async_to_sync


def send_to():
    async_to_sync(send_sms.send)(
        number="620857822",
        message="Bonjour, votre reseau a ete bloquer pour faut de reactivation d'abonnement."
    )


send_to()
