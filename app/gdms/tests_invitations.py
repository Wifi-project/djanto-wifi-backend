from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from ninja.errors import HttpError

from app.gdms.invitations import (
    cancel_invitation,
    invite_owner,
    list_network_invitations,
    my_invitations,
    respond_invitation,
)
from app.gdms.models import InvitationStatus, Network, NetworkInvitation, NetworkOwner
from app.gdms.utils import PermissionGroupEnum
from app.permissions.models import PermissionGroup
from app.users.models import User


def make_user(email):
    return User.objects.create_user(email=email, password="x", first_name="A", last_name="B", phone_number="6")


@patch("app.gdms.invitations._email")
class InvitationTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@test.com")
        self.guest = make_user("guest@test.com")
        self.network = Network.objects.create(name="Zone A")
        NetworkOwner.objects.create(network=self.network, user=self.owner)
        self.group = PermissionGroup.objects.create(name="Gérant", slug=PermissionGroupEnum.GERANT_NETWORK.value)

    def invite(self, email="guest@test.com"):
        with self.captureOnCommitCallbacks(execute=True):
            return invite_owner(self.network, self.owner, email)

    def test_invite_does_not_add_owner_directly(self, email):
        invitation, created = self.invite("GUEST@test.com")
        self.assertTrue(created)
        self.assertEqual(invitation.status, InvitationStatus.PENDING)
        self.assertFalse(NetworkOwner.objects.filter(user=self.guest).exists())
        email.assert_called_once()
        self.assertEqual(email.call_args.kwargs["to"], "guest@test.com")

    def test_second_invite_returns_pending_one(self, email):
        first, _ = self.invite()
        second, created = self.invite()
        self.assertFalse(created)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(NetworkInvitation.objects.count(), 1)

    def test_accept_adds_owner_with_manager_group_and_notifies_inviter(self, email):
        invitation, _ = self.invite()
        with self.captureOnCommitCallbacks(execute=True):
            accepted = respond_invitation(self.guest, invitation.slug, accept=True)
        respond_invitation(self.guest, invitation.slug, accept=True)  # rejeu sans effet

        self.assertEqual(accepted.status, InvitationStatus.ACCEPTED)
        owner = NetworkOwner.objects.get(network=self.network, user=self.guest)
        self.assertEqual(list(owner.group_permissions.all()), [self.group])
        self.assertEqual(email.call_args.args[2], "owner@test.com")
        self.assertEqual(my_invitations(self.guest, "pending").count(), 0)

        with self.assertRaises(HttpError):  # déjà gérant
            invite_owner(self.network, self.owner, "guest@test.com")

    def test_decline(self, email):
        invitation, _ = self.invite()
        email.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            respond_invitation(self.guest, invitation.slug, accept=False)
        email.assert_called_once()  # l'invitant est prévenu du refus
        subject, body, to = email.call_args.args
        self.assertEqual(to, "owner@test.com")
        self.assertIn("refusé", subject)
        self.assertIn("guest@test.com", body)
        self.assertFalse(NetworkOwner.objects.filter(user=self.guest).exists())
        with self.assertRaises(HttpError) as ctx:
            respond_invitation(self.guest, invitation.slug, accept=True)
        self.assertEqual(ctx.exception.status_code, 409)
        _, created = self.invite()  # une nouvelle invitation reste possible
        self.assertTrue(created)

    def test_expired_invitation_cannot_be_accepted(self, email):
        invitation, _ = self.invite()
        NetworkInvitation.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        with self.assertRaises(HttpError) as ctx:
            respond_invitation(self.guest, invitation.slug, accept=True)
        self.assertEqual(ctx.exception.status_code, 410)
        self.assertEqual(NetworkInvitation.objects.get().status, InvitationStatus.EXPIRED)
        self.assertFalse(NetworkOwner.objects.filter(user=self.guest).exists())

    def test_cancel_and_scope(self, email):
        invitation, _ = self.invite()
        intruder = make_user("intruder@test.com")
        with self.assertRaises(HttpError) as ctx:
            respond_invitation(intruder, invitation.slug, accept=True)
        self.assertEqual(ctx.exception.status_code, 404)

        cancel_invitation(self.network, invitation.slug)
        self.assertEqual(list_network_invitations(self.network, "cancelled").count(), 1)
        with self.assertRaises(HttpError):
            respond_invitation(self.guest, invitation.slug, accept=True)

    def test_unknown_email_and_self_invite(self, email):
        for target, status in (("nobody@test.com", 404), ("owner@test.com", 400)):
            with self.assertRaises(HttpError) as ctx:
                invite_owner(self.network, self.owner, target)
            self.assertEqual(ctx.exception.status_code, status)
