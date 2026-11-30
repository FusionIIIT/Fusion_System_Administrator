"""Add Faculty / Add Staff must email the new account's login credentials.

The account used to be created with a random password that was hashed and then
thrown away: it was not emailed, not shown and not returned, so nobody could log
in until an operator also ran Reset Password. The account is now created in one
transaction and the credentials are emailed to <username>@iiitdmj.ac.in, the
same way Fusion emails credentials to an upcoming batch. All data below is
synthetic.
"""
import re
import smtplib
from unittest import mock

from django.contrib.auth.hashers import check_password
from django.contrib.auth.models import User
from django.core import mail
from django.urls import reverse
from django.utils.html import escape
from rest_framework import status
from rest_framework.test import APITestCase

from ..models import (
    AuthUser,
    GlobalsDepartmentinfo,
    GlobalsDesignation,
    GlobalsExtrainfo,
    GlobalsFaculty,
    GlobalsHoldsdesignation,
    Staff,
)


def _password_in(body):
    match = re.search(r"Password\s*:\s*(\S+)", body)
    assert match, body
    return match.group(1)


class CredentialsEmailTests(APITestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        operator = User.objects.create_user(
            username="operator", password="console-test-password", is_staff=True
        )
        self.client.force_authenticate(user=operator)
        GlobalsDepartmentinfo.objects.create(name="CSE")
        self.designation = GlobalsDesignation.objects.create(
            name="TEST ROLE", full_name="Test Role", type="academic"
        )

    def _create(self, kind, username="zzfac01", **overrides):
        payload = {
            "username": username,
            "first_name": "Test",
            "last_name": "Person",
            "sex": "Female",
            "designation": self.designation.id,
        }
        payload.update(overrides)
        return self.client.post(reverse(f"add_individual_{kind}"), payload, format="json")

    def _assert_emailed_working_credentials(self, username):
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [f"{username}@iiitdmj.ac.in"])
        self.assertIn(username, message.subject)
        self.assertIn(f"Username : {username}\n", message.body)

        password = _password_in(message.body)
        stored = AuthUser.objects.get(username=username).password
        self.assertTrue(check_password(password, stored))

        # Same content as an HTML part, like Fusion's upcoming-batch email.
        html, mimetype = message.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn(escape(password), html)
        self.assertIn(username, html)
        return password

    def test_add_faculty_emails_working_credentials(self):
        response = self._create("faculty", username="zzfac01")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        password = self._assert_emailed_working_credentials("zzfac01")
        body = response.json()
        self.assertTrue(body["email_sent"])
        self.assertEqual(body["email_sent_to"], "zzfac01@iiitdmj.ac.in")
        self.assertNotIn(password, response.content.decode())

    def test_add_staff_emails_working_credentials(self):
        response = self._create("staff", username="zzstf01")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        password = self._assert_emailed_working_credentials("zzstf01")
        self.assertTrue(response.json()["email_sent"])
        self.assertNotIn(password, response.content.decode())

    def test_a_failed_email_keeps_the_account_and_says_so(self):
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send",
            side_effect=smtplib.SMTPException("relay refused"),
        ):
            response = self._create("faculty", username="zzfac02")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        body = response.json()
        self.assertFalse(body["email_sent"])
        self.assertIn("Reset Password", body["message"])
        self.assertNotIn("relay refused", response.content.decode())
        self.assertTrue(GlobalsFaculty.objects.filter(id="zzfac02").exists())

    def test_a_failed_step_leaves_no_half_made_account(self):
        response = self._create("faculty", username="zzfac03", designation=999999)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(AuthUser.objects.filter(username="zzfac03").exists())
        self.assertFalse(GlobalsExtrainfo.objects.filter(id="zzfac03").exists())
        self.assertFalse(GlobalsHoldsdesignation.objects.filter(working__username="zzfac03").exists())
        self.assertEqual(mail.outbox, [])

        # Nothing was left behind, so the operator can simply try again.
        retry = self._create("faculty", username="zzfac03")
        self.assertEqual(retry.status_code, status.HTTP_201_CREATED, retry.content)
        self.assertEqual(len(mail.outbox), 1)

    def test_a_staff_failure_also_rolls_back(self):
        response = self._create("staff", username="zzstf02", designation=999999)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(AuthUser.objects.filter(username="zzstf02").exists())
        self.assertFalse(Staff.objects.filter(id="zzstf02").exists())
        self.assertEqual(mail.outbox, [])

    def test_a_duplicate_username_sends_nothing(self):
        self._create("faculty", username="zzfac04")
        mail.outbox.clear()
        original_hash = AuthUser.objects.get(username="zzfac04").password

        response = self._create("faculty", username="zzfac04")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(AuthUser.objects.get(username="zzfac04").password, original_hash)
