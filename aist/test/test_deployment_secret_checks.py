"""A deployment refuses to pass its checks while a key or password is empty or one published with AIST."""
from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

from django.conf import settings
from django.core.checks import run_checks
from django.test import SimpleTestCase, override_settings

from aist.checks import AIST_DEPLOYMENT_CHECK_TAG

_UNIQUE = {
    "SECRET_KEY": "k6Q2-unique-django-secret-for-this-test",
    "CREDENTIAL_AES_256_KEY": "unique-aes-key-for-this-test-123",
    "FIELD_ENCRYPTION_KEY": "dW5pcXVlLWZpZWxkLWtleS1mb3ItdGhpcy10ZXN0LTE=",
    "GITHUB_APP": {"APP_ID": "", "WEBHOOK_SECRET": ""},
}


@contextmanager
def _deployment(database_password: str, **settings_overrides):
    """Settings as a deployment would have them, with ``database_password`` as the database password."""
    with override_settings(**{**_UNIQUE, **settings_overrides}), patch.dict(
        settings.DATABASES["default"], {"PASSWORD": database_password},
    ):
        yield


def _deployment_errors() -> list[str]:
    return [error.id for error in run_checks(tags=[AIST_DEPLOYMENT_CHECK_TAG], include_deployment_checks=True)]


class DeploymentSecretCheckTests(SimpleTestCase):
    def test_unique_values_pass(self):
        with _deployment("unique-db-password"):
            self.assertEqual(_deployment_errors(), [])

    def test_each_published_compose_default_fails_the_deployment(self):
        for setting, published in (
            ("SECRET_KEY", "hhZCp@D28z!n@NED*yB!ROMt+WzsY*iq"),
            ("SECRET_KEY", ""),
            ("CREDENTIAL_AES_256_KEY", "&91a*agLqesc*0DJ+2*bAbsUZfR*4nLw"),
            ("CREDENTIAL_AES_256_KEY", "."),
            ("FIELD_ENCRYPTION_KEY", "8fXhDgOkQXCi2TjuPcomS0swNpj6ynTVuT3H2QrwZlk="),
            ("FIELD_ENCRYPTION_KEY", ""),
        ):
            with self.subTest(setting=setting, published=published), _deployment(
                "unique-db-password", **{setting: published},
            ):
                self.assertEqual(_deployment_errors(), ["aist.E011"])

    def test_the_published_database_password_fails_the_deployment(self):
        with _deployment("defectdojo"):
            self.assertEqual(_deployment_errors(), ["aist.E011"])

    def test_a_github_app_without_a_webhook_secret_fails_the_deployment(self):
        with _deployment("unique-db-password", GITHUB_APP={"APP_ID": "12345", "WEBHOOK_SECRET": ""}):
            self.assertEqual(_deployment_errors(), ["aist.E012"])

    def test_the_check_runs_only_for_deployments(self):
        published_values = {"SECRET_KEY": "."}
        with _deployment("defectdojo", **published_values):
            self.assertEqual([e.id for e in run_checks(tags=[AIST_DEPLOYMENT_CHECK_TAG])], [])
