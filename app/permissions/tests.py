from datetime import timedelta
from types import SimpleNamespace

from django.test import RequestFactory, TestCase
from django.utils import timezone
from ninja.errors import HttpError
from ninja_simple_jwt.jwt.key_creation import make_keys
from ninja_simple_jwt.jwt.key_retrieval import InMemoryJwtKeyPair
from ninja_simple_jwt.jwt.token_operations import get_access_token_for_user, get_refresh_token_for_user

from app.gdms.models import Network, NetworkOwner
from app.permissions.checker import PermissionsChecker
from app.permissions.enum_permissions import PermissionsEnum
from app.permissions.models import PermissionGroup, Permissions
from app.users.models import User

PERM = PermissionsEnum.CLIENT_GROUP_READ


class JwtKeysMixin:
    """Clés JWT générées pour les tests : ne dépend pas de jwt-signing.pem."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        InMemoryJwtKeyPair._private_key, InMemoryJwtKeyPair._public_key = make_keys()

    @classmethod
    def tearDownClass(cls):
        InMemoryJwtKeyPair.clear()
        super().tearDownClass()


class PermissionsCheckerTests(JwtKeysMixin, TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = self.make_user("owner@test.com")
        self.network = Network.objects.create(
            name="Zone A",
            configuration_paid=True,
            subscription_expire_at=timezone.now().date() + timedelta(days=10),
        )
        self.permission = Permissions.objects.create(name="lire", code=PERM.value)

    # ---------- helpers ----------
    def make_user(self, email, **extra):
        return User.objects.create_user(
            email=email, password="x", first_name="A", last_name="B", phone_number="620000000", **extra
        )

    def make_group(self, *permissions):
        group = PermissionGroup.objects.create(name="groupe")
        group.permissions.add(*permissions)
        return group

    def make_owner(self, user=None, with_permission=False):
        owner = NetworkOwner.objects.create(network=self.network, user=user or self.user)
        if with_permission:
            owner.group_permissions.add(self.make_group(self.permission))
        return owner

    def request(self, network_slug=None):
        request = self.factory.get("/")
        kwargs = {"network_slug": network_slug} if network_slug is not None else {}
        request.resolver_match = SimpleNamespace(kwargs=kwargs)
        return request

    def authenticate(self, checker, user=None, network_slug=None, token=None):
        request = self.request(network_slug)
        if token is None:
            token, _ = get_access_token_for_user(user or self.user)
        return request, checker.authenticate(request, token)

    def assert_http_error(self, status, checker, **kwargs):
        with self.assertRaises(HttpError) as ctx:
            self.authenticate(checker, **kwargs)
        self.assertEqual(ctx.exception.status_code, status)

    # ---------- authentification ----------
    def test_valid_token_returns_user(self):
        request, user = self.authenticate(PermissionsChecker())
        self.assertEqual(user, self.user)
        self.assertEqual(request.user, self.user)

    def test_empty_token_returns_none(self):
        self.assertIsNone(PermissionsChecker().authenticate(self.request(), ""))

    def test_invalid_token_is_401(self):
        self.assert_http_error(401, PermissionsChecker(), token="pas.un.jwt")

    def test_refresh_token_cannot_be_used_as_access_token(self):
        refresh, _ = get_refresh_token_for_user(self.user)
        self.assert_http_error(401, PermissionsChecker(), token=refresh)

    def test_inactive_user_is_401(self):
        self.user.is_active = False
        self.user.save()
        self.assert_http_error(401, PermissionsChecker())

    def test_deleted_user_is_401(self):
        token, _ = get_access_token_for_user(self.user)
        self.user.delete()
        self.assert_http_error(401, PermissionsChecker(), token=token)

    # ---------- permissions ----------
    def test_missing_permission_is_403(self):
        self.assert_http_error(403, PermissionsChecker(permissions=[PERM]))

    def test_global_group_permission_grants_access(self):
        self.make_group(self.permission).users.add(self.user)
        _, user = self.authenticate(PermissionsChecker(permissions=[PERM]))
        self.assertEqual(user, self.user)

    def test_all_required_permissions_are_needed(self):
        self.make_group(self.permission).users.add(self.user)
        checker = PermissionsChecker(permissions=[PERM, PermissionsEnum.USER_DELETE])
        self.assert_http_error(403, checker)

    def test_network_group_permission_grants_access_on_that_network(self):
        self.make_owner(with_permission=True)
        checker = PermissionsChecker(permissions=[PERM], owner=True)
        request, _ = self.authenticate(checker, network_slug=self.network.slug)
        self.assertEqual(request.network, self.network)

    def test_network_permission_does_not_leak_to_other_network(self):
        self.make_owner(with_permission=True)
        other = Network.objects.create(name="Zone B")
        NetworkOwner.objects.create(network=other, user=self.user)
        checker = PermissionsChecker(permissions=[PERM], owner=True)
        self.assert_http_error(403, checker, network_slug=other.slug)

    def test_superuser_bypasses_permissions(self):
        superuser = self.make_user("root@test.com", is_superuser=True)
        _, user = self.authenticate(PermissionsChecker(permissions=[PERM]), user=superuser)
        self.assertEqual(user, superuser)

    # ---------- propriétaire du réseau ----------
    def test_owner_check_requires_network_slug(self):
        self.assert_http_error(400, PermissionsChecker(owner=True))

    def test_non_owner_gets_404(self):
        self.assert_http_error(404, PermissionsChecker(owner=True), network_slug=self.network.slug)

    def test_unknown_network_gets_404(self):
        self.make_owner()
        self.assert_http_error(404, PermissionsChecker(owner=True), network_slug="inconnu")

    def test_owner_gets_network_on_request(self):
        self.make_owner()
        request, _ = self.authenticate(PermissionsChecker(owner=True), network_slug=self.network.slug)
        self.assertEqual(request.network, self.network)

    def test_admin_and_system_owner_access_any_network(self):
        for user_type in (User.ADMIN, User.OWNERSYSTEME):
            admin = self.make_user(f"{user_type}@test.com", user_type=user_type)
            request, _ = self.authenticate(PermissionsChecker(owner=True), user=admin, network_slug=self.network.slug)
            self.assertEqual(request.network, self.network)

    # ---------- abonnement ----------
    def subscription_checker(self):
        return PermissionsChecker(owner=True, has_subscription=True)

    def test_valid_subscription_passes(self):
        self.make_owner()
        _, user = self.authenticate(self.subscription_checker(), network_slug=self.network.slug)
        self.assertEqual(user, self.user)

    def test_no_subscription_is_403(self):
        self.network.subscription_expire_at = None
        self.network.save()
        self.make_owner()
        self.assert_http_error(403, self.subscription_checker(), network_slug=self.network.slug)

    def test_configuration_not_paid_is_403(self):
        self.network.configuration_paid = False
        self.network.save()
        self.make_owner()
        self.assert_http_error(403, self.subscription_checker(), network_slug=self.network.slug)

    def test_expired_subscription_is_403(self):
        self.network.subscription_expire_at = timezone.now().date() - timedelta(days=1)
        self.network.save()
        self.make_owner()
        self.assert_http_error(403, self.subscription_checker(), network_slug=self.network.slug)

    def test_admin_bypasses_subscription(self):
        self.network.subscription_expire_at = None
        self.network.save()
        admin = self.make_user("admin@test.com", user_type=User.ADMIN)
        _, user = self.authenticate(self.subscription_checker(), user=admin, network_slug=self.network.slug)
        self.assertEqual(user, admin)


class ProtectedEndpointTests(JwtKeysMixin, TestCase):
    def test_me_requires_token(self):
        self.assertEqual(self.client.get("/api/users/me").status_code, 401)

    def test_me_with_token(self):
        user = User.objects.create_user(
            email="me@test.com", password="x", first_name="A", last_name="B", phone_number="620000000"
        )
        token, _ = get_access_token_for_user(user)
        response = self.client.get("/api/users/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 200)


class MyNetworkPermissionsTests(JwtKeysMixin, TestCase):
    """GET /gdms/{network_slug}/me/permissions/ : codes effectifs pour le front."""

    def setUp(self):
        self.factory = RequestFactory()
        self.network = Network.objects.create(name="Zone P")
        self.other = Network.objects.create(name="Zone Q")
        self.user = User.objects.create_user(
            email="p@test.com", password="x", first_name="A", last_name="B", phone_number="6"
        )
        self.read = Permissions.objects.create(name="lire", code="client:read")
        self.write = Permissions.objects.create(name="ecrire", code="client:create")
        self.glob = Permissions.objects.create(name="global", code="user:read")

    def call(self, network):
        from app.gdms.urls import my_network_permissions

        request = self.factory.get("/")
        request.resolver_match = SimpleNamespace(kwargs={"network_slug": network.slug})
        token, _ = get_access_token_for_user(self.user)
        PermissionsChecker(owner=True).authenticate(request, token)
        return my_network_permissions(request, network.slug)

    def test_merges_network_and_global_groups(self):
        owner = NetworkOwner.objects.create(network=self.network, user=self.user)
        net_group = PermissionGroup.objects.create(name="gerant")
        net_group.permissions.add(self.read, self.write)
        owner.group_permissions.add(net_group)
        glob_group = PermissionGroup.objects.create(name="global")
        glob_group.permissions.add(self.glob)
        glob_group.users.add(self.user)

        data = self.call(self.network)
        self.assertTrue(data["is_network_owner"])
        self.assertEqual(data["permissions"], ["client:create", "client:read", "user:read"])
        self.assertEqual([g.name for g in data["network_groups"]], ["gerant"])

    def test_permissions_are_scoped_to_the_network(self):
        owner = NetworkOwner.objects.create(network=self.network, user=self.user)
        group = PermissionGroup.objects.create(name="gerant")
        group.permissions.add(self.read)
        owner.group_permissions.add(group)
        NetworkOwner.objects.create(network=self.other, user=self.user)  # sans groupe

        self.assertEqual(self.call(self.other)["permissions"], [])

    def test_not_owner_gets_404(self):
        with self.assertRaises(HttpError) as ctx:
            self.call(self.network)
        self.assertEqual(ctx.exception.status_code, 404)

    def test_superuser_gets_all_active_permissions(self):
        self.user.is_superuser = True
        self.user.save()
        NetworkOwner.objects.create(network=self.network, user=self.user)
        self.assertEqual(len(self.call(self.network)["permissions"]), 3)


class PermissionsCheckerArgumentTests(TestCase):
    def test_single_permission_without_list_is_refused(self):
        with self.assertRaises(TypeError):
            PermissionsChecker(PermissionsEnum.PERMISSION_CREATE)
        with self.assertRaises(TypeError):
            PermissionsChecker(permissions="users:read")
        self.assertEqual(PermissionsChecker(permissions=[PermissionsEnum.USER_READ]).permissions, [PermissionsEnum.USER_READ])


class AdminRedeliverPermissionTests(JwtKeysMixin, TestCase):
    def test_owner_with_deposit_retry_cannot_use_admin_redeliver(self):
        owner = User.objects.create_user(email="o@test.com", password="x", first_name="A", last_name="B",
                                         phone_number="620000000")
        group = PermissionGroup.objects.create(name="g")
        group.permissions.add(Permissions.objects.create(code=PermissionsEnum.DEPOSIT_RETRY.value, name="r"))
        group.users.add(owner)
        token = get_access_token_for_user(owner)[0]
        r = self.client.post("/api/dashboard/admin/failures/inconnu/redeliver", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(r.status_code, 403)
