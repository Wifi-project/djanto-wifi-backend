from ninja import NinjaAPI
from ninja_simple_jwt.auth.views.api import mobile_auth_router, web_auth_router
from app.users.urls import user_router
from app.gdms.urls import gdms
from app.finances.urls import finances_router
from app.dashboard.urls import dashboard_router
from app.reports.urls import reports_router
from app.clients.urls import client_router
from app.subscriptions.urls import subscription
from app.permissions.urls import permissions
from app.transactions.urls import transactions

api = NinjaAPI(
    title="DjantoWifi",
    version="1.0.0",
    description="Une application pour la gestion des wifiZone."
)

api.add_router("/auth/mobile/", mobile_auth_router, tags=["Auth"])
api.add_router("/auth/web/", web_auth_router, tags=["Auth"])
api.add_router("/users/", user_router)
api.add_router("/gdms/", gdms)
api.add_router("/client/", client_router)
api.add_router("/transactions/", transactions)
api.add_router("/subscription/", subscription)
api.add_router("/permissions/",permissions)
api.add_router("/finances/", finances_router)
api.add_router("/dashboard/", dashboard_router)
api.add_router("/reports/", reports_router)
