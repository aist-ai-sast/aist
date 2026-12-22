"""
Password sign-in is locked per account across every channel, and no API accepts a password per request.

Each failed attempt comes from a different address, as a distributed guess would, so the per-address
login throttle never decides the outcome.
"""
from __future__ import annotations

import base64

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import Client, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from aist.utils.cache import QUEUE_CACHE_ALIAS

User = get_user_model()

RIGHT_PHRASE = "Corr3ct!Horse-Battery"
FAILURE_LIMIT = 10


class PasswordLockoutTests(TestCase):
    def setUp(self):
        caches[QUEUE_CACHE_ALIAS].clear()
        self.user = User.objects.create_user("lockout-target", "lockout-target@example.com", RIGHT_PHRASE)
        self._address = 0

    def _next_address(self) -> str:
        self._address += 1
        return f"198.51.100.{self._address}"

    def _api_login(self, password: str, identifier: str | None = None):
        return APIClient().post(
            reverse("aist_api:auth_login"),
            {"username": identifier or self.user.username, "password": password},
            format="json",
            REMOTE_ADDR=self._next_address(),
        )

    def _admin_login(self, password: str):
        return Client().post(
            reverse("login"),
            {"username": self.user.username, "password": password},
            REMOTE_ADDR=self._next_address(),
        )

    def test_the_correct_password_is_refused_after_ten_wrong_ones(self):
        self.assertEqual(self._api_login(RIGHT_PHRASE).status_code, 204)

        for _attempt in range(FAILURE_LIMIT):
            self._api_login("wrong-password")
        locked = self._api_login(RIGHT_PHRASE)

        self.assertNotEqual(locked.status_code, 204)
        self.assertNotIn("sessionid", locked.cookies)

    def test_failures_on_the_administrator_sign_in_count_toward_the_same_lockout(self):
        for attempt in range(FAILURE_LIMIT):
            if attempt % 2:
                self._admin_login("wrong-password")
            else:
                self._api_login("wrong-password")

        self.assertNotEqual(self._api_login(RIGHT_PHRASE).status_code, 204)

    def test_every_spelling_of_the_account_counts_toward_one_lockout(self):
        spellings = (
            "lockout-target", "lockout-target@example.com", "Lockout-Target@Example.com", "LOCKOUT-TARGET@EXAMPLE.COM",
            " lockout-target@example.com ",
        )
        for attempt in range(FAILURE_LIMIT):
            self._api_login("wrong-password", identifier=spellings[attempt % len(spellings)])

        self.assertNotEqual(self._api_login(RIGHT_PHRASE, identifier="lockout-target@example.com").status_code, 204)
        self.assertNotEqual(self._api_login(RIGHT_PHRASE).status_code, 204)

    def test_fewer_failures_than_the_limit_do_not_lock(self):
        for _attempt in range(FAILURE_LIMIT - 1):
            self._api_login("wrong-password")

        self.assertEqual(self._api_login(RIGHT_PHRASE).status_code, 204)


class LoginThrottleKeyTests(TestCase):
    def setUp(self):
        caches[QUEUE_CACHE_ALIAS].clear()

    def test_a_forged_forwarded_for_header_does_not_buy_more_login_attempts(self):
        allowed = int(settings.AIST_AUTH_LOGIN_THROTTLE_RATE.split("/")[0])
        statuses = [
            APIClient().post(
                reverse("aist_api:auth_login"),
                {"username": f"nobody-{attempt}", "password": "wrong-password"},
                format="json",
                REMOTE_ADDR="203.0.113.7",
                HTTP_X_FORWARDED_FOR=f"192.0.2.{attempt}",
            ).status_code
            for attempt in range(allowed + 1)
        ]

        self.assertNotIn(429, statuses[:-1])
        self.assertEqual(statuses[-1], 429)


class HttpBasicIsNotAcceptedTests(TestCase):
    def test_the_correct_password_over_http_basic_authenticates_nothing(self):
        user = User.objects.create_user("basic-user", "basic-user@example.com", RIGHT_PHRASE)
        credentials = base64.b64encode(f"{user.username}:{RIGHT_PHRASE}".encode()).decode()
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Basic {credentials}")

        response = client.get(reverse("aist_api:me"))

        self.assertIn(response.status_code, {401, 403})
