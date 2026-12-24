# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

import datetime
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from django.core.cache import cache
from django.core import mail
from django.db import close_old_connections, connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from taiga.auth import services as auth_services
from taiga.auth.tasks import send_verification_email as send_verification_task
from taiga.base.api.throttling import SimpleRateThrottle
from taiga.users.models import AuthData, User

from .. import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clear_cache_between_tests():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def controlled_clock(monkeypatch):
    now = [1700000000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(SimpleRateThrottle, "timer", staticmethod(lambda: now[0]))
    return now


@pytest.fixture
def register_form():
    return {"username": "username",
            "password": "password",
            "full_name": "fname",
            "email": "user@email.com",
            "accepted_terms": True,
            "type": "public"}

#################
# registration
#################

def test_respond_201_when_public_registration_is_enabled(client, settings, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 201


@pytest.mark.parametrize(("password_length", "status_code"), [(128, 201), (129, 400)])
def test_register_password_max_length(client, settings, register_form, password_length, status_code):
    settings.PUBLIC_REGISTER_ENABLED = True
    register_form["password"] = "p" * password_length

    response = client.post(reverse("auth-register"), register_form)

    assert response.status_code == status_code
    if status_code == 400:
        assert "password" in response.data


def test_respond_400_when_public_registration_is_disabled(client, register_form, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400


def test_respond_400_when_the_email_domain_isnt_in_allowed_domains(client, register_form, settings):
    settings.PUBLIC_REGISTER_ENABLED = True
    settings.USER_EMAIL_ALLOWED_DOMAINS = ['other-domain.com']
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400


def test_respond_201_when_the_email_domain_is_in_allowed_domains(client, settings, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True
    settings.USER_EMAIL_ALLOWED_DOMAINS = ['email.com']
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 201


def test_response_200_in_public_registration(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = True
    form = {
        "type": "public",
        "username": "mmcfly",
        "full_name": "martin seamus mcfly",
        "email": "mmcfly@bttf.com",
        "password": "password",
        "accepted_terms": True,
    }

    response = client.post(reverse("auth-register"), form)
    assert response.status_code == 201
    assert response.data["username"] == "mmcfly"
    assert response.data["email"] == "mmcfly@bttf.com"
    assert response.data["full_name"] == "martin seamus mcfly"
    assert response.data["auth_token"]
    assert response.data["refresh"]
    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == "You've been Taigatized!"


def test_respond_400_if_username_is_invalid(client, settings, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True

    register_form.update({"username": "User Examp:/e"})
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400

    register_form.update({"username": 300*"a"})
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400


def test_respond_400_if_username_or_email_is_duplicate(client, settings, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True

    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 201

    register_form["username"] = "username"
    register_form["email"] = "ff@dd.com"
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400


def test_register_success_throttling(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = True
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["register-success"] = "1/minute"

    register_form = {"username": "valid_username_register_success",
                     "password": "valid_password",
                     "full_name": "fullname",
                     "email": "",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400

    register_form = {"username": "valid_username_register_success",
                     "password": "valid_password",
                     "full_name": "fullname",
                     "email": "valid_username_register_success@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 201

    register_form = {"username": "valid_username_register_success2",
                     "password": "valid_password2",
                     "full_name": "fullname",
                     "email": "valid_username_register_success2@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 429

    register_form = {"username": "valid_username_register_success2",
                     "password": "valid_password2",
                     "full_name": "fullname",
                     "email": "",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 429

    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["register-success"] = None


INVALID_NAMES = [
    "Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod",
    "an <script>evil()</script> example",
    "http://testdomain.com",
    "https://testdomain.com",
    "Visit http://testdomain.com",
]

@pytest.mark.parametrize("full_name", INVALID_NAMES)
def test_register_sanitize_invalid_user_full_name(client, settings, full_name, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True
    register_form["full_name"] = full_name
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400

VALID_NAMES = [
    "martin seamus mcfly"
]

@pytest.mark.parametrize("full_name", VALID_NAMES)
def test_register_sanitize_valid_user_full_name(client, settings, full_name, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True
    register_form["full_name"] = full_name
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 201


def test_registration_case_insensitive_for_username_and_password(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = True

    register_form = {"username": "Username",
                     "password": "password",
                     "full_name": "fname",
                     "email": "User@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 201

    # Email is case insensitive in the register process
    register_form = {"username": "username2",
                     "password": "password",
                     "full_name": "fname",
                     "email": "user@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400

    # Username is case insensitive in the register process too
    register_form = {"username": "username",
                     "password": "password",
                     "full_name": "fname",
                     "email": "user2@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400


#################
# autehtication
#################

def test_get_auth_token_with_username(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory()

    auth_data = {
        "username": user.username,
        "password": user.username,
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 200, response.data
    assert "auth_token" in response.data and response.data["auth_token"]
    assert "refresh" in response.data and response.data["refresh"]


def test_get_auth_token_with_username_case_insensitive(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory()

    auth_data = {
        "username": user.username.upper(),
        "password": user.username,
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 200, response.data
    assert "auth_token" in response.data and response.data["auth_token"]
    assert "refresh" in response.data and response.data["refresh"]


def test_get_auth_token_with_email(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory()

    auth_data = {
        "username": user.email,
        "password": user.username,
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 200, response.data
    assert "auth_token" in response.data and response.data["auth_token"]
    assert "refresh" in response.data and response.data["refresh"]


def test_get_auth_token_with_email_case_insensitive(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory()

    auth_data = {
        "username": user.email.upper(),
        "password": user.username,
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 200, response.data
    assert "auth_token" in response.data and response.data["auth_token"]
    assert "refresh" in response.data and response.data["refresh"]


def test_get_auth_token_with_project_invitation(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory()
    membership = factories.MembershipFactory(user=None)

    auth_data = {
        "username": user.username,
        "password": user.username,
        "type": "normal",
        "invitation_token": membership.token,
    }

    assert membership.user == None

    response = client.post(reverse("auth-list"), auth_data)
    membership.refresh_from_db()

    assert response.status_code == 200, response.data
    assert "auth_token" in response.data and response.data["auth_token"]
    assert "refresh" in response.data and response.data["refresh"]
    assert membership.user == user


def test_get_auth_token_with_expired_project_invitation(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory()
    membership = factories.MembershipFactory(
        user=None,
        token_expires_at=timezone.now() - datetime.timedelta(days=1),
    )

    auth_data = {
        "username": user.username,
        "password": user.username,
        "type": "normal",
        "invitation_token": membership.token,
    }

    response = client.post(reverse("auth-list"), auth_data)
    membership.refresh_from_db()

    assert response.status_code == 404, response.data
    assert membership.user == None


def test_reuse_accepted_invitation_token_is_rejected(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory()
    membership = factories.MembershipFactory(user=None)

    # The invited user accepts the invitation
    auth_data = {
        "username": user.username,
        "password": user.username,
        "type": "normal",
        "invitation_token": membership.token,
    }
    response = client.post(reverse("auth-list"), auth_data)
    assert response.status_code == 200, response.data

    # The invitation token can not be reused to assign the
    # membership to a different user
    attacker = factories.UserFactory()
    auth_data = {
        "username": attacker.username,
        "password": attacker.username,
        "type": "normal",
        "invitation_token": membership.token,
    }
    response = client.post(reverse("auth-list"), auth_data)
    membership.refresh_from_db()

    assert response.status_code == 404, response.data
    assert membership.user == user


def test_get_auth_token_error_invalid_credentials(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory()

    auth_data = {
        "username": "bad username",
        "password": user.username,
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 401, response.data

    auth_data = {
        "username": user.username,
        "password": "invalid password",
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 401, response.data


def test_get_auth_token_error_inactive_user(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory(is_active=False)

    auth_data = {
        "username": user.username,
        "password": user.username,
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 401, response.data


def test_get_auth_token_error_inactive_user(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory(is_active=False)

    auth_data = {
        "username": user.username,
        "password": user.username,
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 401, response.data

def test_get_auth_token_error_system_user(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = False
    user = factories.UserFactory(is_system=True)

    auth_data = {
        "username": user.username,
        "password": user.username,
        "type": "normal",
    }

    response = client.post(reverse("auth-list"), auth_data)

    assert response.status_code == 401, response.data


def test_auth_uppercase_ignore(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = True

    register_form = {"username": "Username",
                     "password": "password",
                     "full_name": "fname",
                     "email": "User@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 201

    #Only exists one user with the same lowercase version of username/password
    login_form = {"type": "normal",
                  "username": "Username",
                  "password": "password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 200

    login_form = {"type": "normal",
                  "username": "User@email.com",
                  "password": "password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 200

    # Email is case insensitive in the register process
    register_form = {"username": "username2",
                     "password": "password",
                     "full_name": "fname",
                     "email": "user@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400

    # Username is case insensitive in the register process too
    register_form = {"username": "username",
                     "password": "password",
                     "full_name": "fname",
                     "email": "user2@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 400

    #Now we create a legacy user so we have two users with the same lowercase version of username/email
    legacy_user = factories.UserFactory(
            username="username",
            full_name="fname",
            email="user@email.com")
    legacy_user.set_password("password")


    login_form = {"type": "normal",
                  "username": "Username",
                  "password": "password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 200

    login_form = {"type": "normal",
                  "username": "User@email.com",
                  "password": "password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 200

    # 2.- If we capitalize a new version it doesn't work with username
    login_form = {"type": "normal",
                  "username": "uSername",
                  "password": "password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 401

    # neither with the email
    login_form = {"type": "normal",
                  "username": "uSer@email.com",
                  "password": "password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 401


def test_login_fail_throttling(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = True
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["login-fail"] = "1/minute"

    register_form = {"username": "valid_username_login_fail",
                     "password": "valid_password",
                     "full_name": "fullname",
                     "email": "valid_username_login_fail@email.com",
                     "accepted_terms": True,
                     "type": "public"}
    response = client.post(reverse("auth-register"), register_form)

    login_form = {"type": "normal",
                  "username": "valid_username_login_fail",
                  "password": "valid_password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 200, response.data

    login_form = {"type": "normal",
                  "username": "invalid_username_login_fail",
                  "password": "invalid_password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 401, response.data

    login_form = {"type": "normal",
                  "username": "invalid_username_login_fail",
                  "password": "invalid_password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 429, response.data

    login_form = {"type": "normal",
                  "username": "valid_username_login_fail",
                  "password": "valid_password"}

    response = client.post(reverse("auth-list"), login_form)
    assert response.status_code == 429, response.data

    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["login-fail"] = None


#################
# resend registration
#################

RESEND_URL = "auth-resend-registration"


@pytest.fixture
def resend_email_limits(settings, monkeypatch):
    rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    monkeypatch.setitem(rates, "resend-registration-email", ["1/minute", "5/hour"])


@pytest.fixture
def post_resend(client, django_capture_on_commit_callbacks):
    def post(email):
        with django_capture_on_commit_callbacks(execute=True):
            return client.post(reverse(RESEND_URL), {"email": email})

    return post


@pytest.fixture
def legacy_throttle_rates(settings, monkeypatch):
    rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    for scope in ("resend-registration", "resend-registration-email", "change-email"):
        monkeypatch.delitem(rates, scope)


def test_login_and_refresh_with_legacy_throttle_rates(client, legacy_throttle_rates):
    user = factories.UserFactory.create()
    login = client.post(reverse("auth-list"), {
        "type": "normal", "username": user.username, "password": user.username,
    })
    assert login.status_code == 200

    refresh = client.post(reverse("auth-refresh"), {"refresh": login.data["refresh"]})

    assert refresh.status_code == 200
    assert refresh.data["auth_token"]


def test_users_me_with_legacy_throttle_rates(client, legacy_throttle_rates):
    user = factories.UserFactory.create()
    client.login(user)

    response = client.get(reverse("users-me"))

    assert response.status_code == 200
    assert response.data["id"] == user.id


def test_resend_with_legacy_throttle_rates_keeps_email_limit(settings, post_resend, legacy_throttle_rates):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(verified_email=False)

    assert post_resend(user.email).status_code == 202
    assert post_resend(user.email).status_code == 202

    user.refresh_from_db()
    assert len(mail.outbox) == 1
    assert user.email_token in mail.outbox[0].body


@pytest.mark.parametrize("route, expected", [(RESEND_URL, 202), ("users-change-email", 400)])
def test_legacy_throttle_rates_keep_ip_limits(client, legacy_throttle_rates, route, expected):
    url = reverse(route)
    for _ in range(30):
        assert client.post(url, {}).status_code == expected

    assert client.post(url, {}).status_code == 429


def test_explicit_none_disables_resend_limits(settings, monkeypatch, post_resend):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    monkeypatch.setitem(rates, "resend-registration", None)
    monkeypatch.setitem(rates, "resend-registration-email", None)
    user = factories.UserFactory.create(verified_email=False)
    for _ in range(29):
        assert post_resend("unknown@example.com").status_code == 202

    assert post_resend(user.email).status_code == 202
    assert post_resend(user.email).status_code == 202
    assert len(mail.outbox) == 2


def test_resend_prefers_exact_email_for_legacy_accounts(settings, post_resend):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    other = factories.UserFactory.create(username="aaa", email="case@example.com", verified_email=False)
    target = factories.UserFactory.create(username="zzz", email="Case@example.com", verified_email=False)

    result = post_resend(" Case@example.com ")

    assert result.status_code == 202
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [target.email]
    target.refresh_from_db()
    other.refresh_from_db()
    assert target.email_token in mail.outbox[0].body
    assert other.email_token is None


def test_resend_ignores_ambiguous_email_for_legacy_accounts(settings, post_resend):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    first = factories.UserFactory.create(email="case@example.com", verified_email=False)
    second = factories.UserFactory.create(email="Case@example.com", verified_email=False)

    result = post_resend("CASE@example.com")

    assert result.status_code == 202
    assert not mail.outbox
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.email_token is None
    assert second.email_token is None


def test_resend_registration_returns_uniform_202_for_unknown_email(client, settings):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True

    response = client.post(reverse(RESEND_URL), {"email": "unknown@email.com"})

    assert response.status_code == 202
    assert response.data is None
    assert len(mail.outbox) == 0


def test_resend_registration_returns_uniform_202_for_missing_email(client, settings):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True

    response = client.post(reverse(RESEND_URL), {})

    assert response.status_code == 202
    assert response.data is None
    assert len(mail.outbox) == 0


@pytest.mark.parametrize("payload", [
    {"email": "not-an-email"},
    {"email": 123},
    {"email": ["not-an-email"]},
])
def test_resend_registration_returns_uniform_202_and_no_changes_for_malformed_email(client, settings, payload):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True

    response = client.post(reverse(RESEND_URL), payload)

    assert response.status_code == 202
    assert response.data is None
    assert len(mail.outbox) == 0


def test_resend_registration_uses_default_action_path(client, settings):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    assert reverse(RESEND_URL) == "/api/v1/auth/resend_registration"

    response = client.post("/api/v1/auth/resend_registration", {"email": "unknown@email.com"})

    assert response.status_code == 202
    assert response.data is None
    assert len(mail.outbox) == 0


def test_resend_registration_does_not_change_verified_account(client, settings):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="verified@email.com",
        email_token="existing-token",
        new_email="verified@email.com",
        verified_email=True,
    )

    response = client.post(reverse(RESEND_URL), {"email": "verified@email.com"})

    assert response.status_code == 202
    assert response.data is None
    assert len(mail.outbox) == 0
    user.refresh_from_db()
    assert user.email_token == "existing-token"
    assert user.new_email == "verified@email.com"
    assert user.verified_email is True


def test_resend_registration_does_not_overwrite_pending_email_change(client, settings):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="pending@email.com",
        email_token="pending-token",
        verified_email=False,
    )

    response = client.post(reverse(RESEND_URL), {"email": "current@email.com"})

    assert response.status_code == 202
    assert response.data is None
    assert len(mail.outbox) == 0
    user.refresh_from_db()
    assert user.email == "current@email.com"
    assert user.new_email == "pending@email.com"
    assert user.email_token == "pending-token"
    assert user.verified_email is False


@pytest.mark.parametrize("option_state", ["absent", False])
def test_resend_registration_does_nothing_when_option_is_disabled(client, settings, monkeypatch, option_state):
    mail.outbox = []
    if option_state == "absent":
        monkeypatch.delattr(settings, "EMAIL_VERIFICATION_REQUIRED", raising=False)
    else:
        monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", False, raising=False)
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="existing-token",
        verified_email=False,
    )

    response = client.post(reverse(RESEND_URL), {"email": "current@email.com"})

    assert response.status_code == 202
    assert response.data is None
    assert len(mail.outbox) == 0
    user.refresh_from_db()
    assert user.email_token == "existing-token"
    assert user.new_email == "current@email.com"
    assert user.verified_email is False


def test_resend_registration_issues_token_and_sends_email_for_eligible_account(
    client, settings, django_capture_on_commit_callbacks
):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="previous-token",
        verified_email=False,
    )

    with django_capture_on_commit_callbacks() as callbacks:
        response = client.post(reverse(RESEND_URL), {"email": "current@email.com"})

    assert mail.outbox == []
    assert len(callbacks) == 1
    callbacks[0]()
    assert response.status_code == 202
    assert response.data is None
    user.refresh_from_db()
    assert user.email_token != "previous-token"
    assert user.email_token
    assert user.new_email == "current@email.com"
    assert user.verified_email is False
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["current@email.com"]
    assert user.email_token in mail.outbox[0].body


def test_resend_registration_async_sends_to_old_account_without_token_and_allows_confirmation(
    client, settings, django_capture_on_commit_callbacks
):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    settings.CELERY_ENABLED = True
    user = factories.UserFactory.create(
        email="old@email.com",
        new_email=None,
        email_token=None,
        verified_email=False,
    )

    with patch.object(send_verification_task, "delay", wraps=send_verification_task.delay) as delay:
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(reverse(RESEND_URL), {"email": "OLD@email.com"})

    assert response.status_code == 202
    assert response.data is None
    delay.assert_called_once()
    user.refresh_from_db()
    assert user.email_token
    assert user.new_email == "old@email.com"
    assert user.verified_email is False
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["old@email.com"]
    assert f"/verify-email/{user.email_token}" in mail.outbox[0].body

    confirm = client.post(
        reverse("users-change-email"),
        json.dumps({"email_token": user.email_token}),
        content_type="application/json",
    )

    assert confirm.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.email_token is None


def test_resend_registration_replaces_previous_link(client, settings, post_resend):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="previous-token",
        verified_email=False,
    )

    response = post_resend("current@email.com")

    assert response.status_code == 202
    user.refresh_from_db()
    assert user.email_token != "previous-token"
    new_token = user.email_token
    assert len(mail.outbox) == 1
    assert new_token in mail.outbox[0].body

    old_confirm = client.post(
        reverse("users-change-email"),
        json.dumps({"email_token": "previous-token"}),
        content_type="application/json",
    )
    assert old_confirm.status_code == 400
    user.refresh_from_db()
    assert user.verified_email is False

    new_confirm = client.post(
        reverse("users-change-email"),
        json.dumps({"email_token": new_token}),
        content_type="application/json",
    )
    assert new_confirm.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True


@pytest.mark.usefixtures("resend_email_limits")
def test_resend_registration_delivery_failure_keeps_user_unverified_and_retryable(
    client, settings, post_resend, controlled_clock
):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="previous-token",
        verified_email=False,
    )

    with patch("taiga.auth.services.logger.exception") as log_exception, \
            patch("taiga.auth.tasks.mail_builder.send_verification", side_effect=RuntimeError("SMTP down")):
        failed = post_resend("current@email.com")

    assert failed.status_code == 202
    assert failed.data is None
    assert mail.outbox == []
    log_exception.assert_called_once()
    user.refresh_from_db()
    assert user.verified_email is False
    assert user.email_token != "previous-token"

    controlled_clock[0] += 61
    retried = post_resend("current@email.com")

    assert retried.status_code == 202
    user.refresh_from_db()
    assert user.verified_email is False
    assert len(mail.outbox) == 1
    assert user.email_token in mail.outbox[0].body


@pytest.mark.parametrize("change", ["token", "verified"])
def test_resend_registration_stale_async_task_sends_nothing_and_changes_nothing(
    client, settings, django_capture_on_commit_callbacks, change
):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    settings.CELERY_ENABLED = True
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="previous-token",
        verified_email=False,
    )

    with patch.object(send_verification_task, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(reverse(RESEND_URL), {"email": "current@email.com"})

    assert response.status_code == 202
    delay.assert_called_once()
    task_args = delay.call_args.args
    user.refresh_from_db()
    assert task_args == (user.id, user.email_token, user.email)

    if change == "token":
        user.email_token = "newer-token"
        user.save(update_fields=["email_token"])
    else:
        user.verified_email = True
        user.new_email = None
        user.email_token = None
        user.save(update_fields=["verified_email", "new_email", "email_token"])

    send_verification_task.run(*task_args)

    assert mail.outbox == []
    user.refresh_from_db()
    if change == "token":
        assert user.email_token == "newer-token"
        assert user.verified_email is False
    else:
        assert user.verified_email is True
        assert user.email_token is None


@pytest.mark.django_db(transaction=True)
def test_resend_registration_serializes_with_confirmation(client, settings, monkeypatch):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    settings.CELERY_ENABLED = False
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="old-token",
        verified_email=False,
    )
    confirming = threading.Event()
    locked = threading.Event()
    release = threading.Event()
    original_issue_token = auth_services.issue_email_verification_token

    def issue_token_while_holding_lock(user_obj):
        locked.set()
        assert release.wait(timeout=5)
        return original_issue_token(user_obj)

    monkeypatch.setattr(auth_services, "issue_email_verification_token", issue_token_while_holding_lock)
    resend_url = reverse(RESEND_URL)
    confirm_url = reverse("users-change-email")
    confirm_payload = json.dumps({"email_token": "old-token"})

    def submit_resend():
        close_old_connections()
        try:
            return Client().post(resend_url, {"email": user.email}).status_code
        finally:
            close_old_connections()

    def signal_confirmation_query(execute, sql, params, many, context):
        if 'FOR UPDATE' in sql and 'email_token' in sql:
            confirming.set()
        return execute(sql, params, many, context)

    def post_confirm():
        close_old_connections()
        try:
            with connection.execute_wrapper(signal_confirmation_query):
                return Client().post(confirm_url, confirm_payload, content_type="application/json").status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        resend_future = executor.submit(submit_resend)
        assert locked.wait(timeout=5)
        confirm_future = executor.submit(post_confirm)
        try:
            assert confirming.wait(timeout=5)
        finally:
            release.set()
        resend_status = resend_future.result(timeout=10)
        confirm_status = confirm_future.result(timeout=10)

    assert resend_status == 202
    assert confirm_status == 400
    user.refresh_from_db()
    assert user.verified_email is False
    assert user.email_token not in (None, "old-token")
    assert len(mail.outbox) == 1
    assert user.email_token in mail.outbox[0].body

    new_confirm = client.post(
        confirm_url,
        json.dumps({"email_token": user.email_token}),
        content_type="application/json",
    )
    assert new_confirm.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True


@pytest.mark.usefixtures("resend_email_limits")
def test_resend_registration_email_minute_quota_normalizes_address_and_preserves_link(
    client, settings, post_resend, controlled_clock
):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="previous-token",
        verified_email=False,
    )

    first = post_resend(" Current@Email.com ")
    assert first.status_code == 202
    user.refresh_from_db()
    first_token = user.email_token
    assert first_token != "previous-token"
    assert len(mail.outbox) == 1
    assert first_token in mail.outbox[0].body

    denied = post_resend("CURRENT@EMAIL.COM")
    assert denied.status_code == 202
    assert denied.data is None
    assert len(mail.outbox) == 1
    user.refresh_from_db()
    assert user.email_token == first_token

    confirm = client.post(
        reverse("users-change-email"),
        json.dumps({"email_token": first_token}),
        content_type="application/json",
    )
    assert confirm.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True


@pytest.mark.usefixtures("resend_email_limits")
def test_resend_registration_email_hour_quota_and_controlled_clock_reset(
    client, settings, post_resend, controlled_clock
):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="previous-token",
        verified_email=False,
    )
    base = controlled_clock[0]
    tokens = []

    for i in range(5):
        controlled_clock[0] = base + i * 61
        response = post_resend("current@email.com")
        assert response.status_code == 202
        user.refresh_from_db()
        tokens.append(user.email_token)
        assert len(mail.outbox) == i + 1
    assert len(set(tokens)) == 5

    controlled_clock[0] = base + 4 * 61 + 61
    denied = post_resend("current@email.com")
    assert denied.status_code == 202
    assert denied.data is None
    assert len(mail.outbox) == 5
    user.refresh_from_db()
    assert user.email_token == tokens[-1]

    controlled_clock[0] = base + 3600
    allowed = post_resend("current@email.com")
    assert allowed.status_code == 202
    user.refresh_from_db()
    assert user.email_token not in tokens
    assert len(mail.outbox) == 6


def test_resend_registration_ip_quota_returns_429_before_account_lookup(
    client, settings, post_resend, controlled_clock, monkeypatch
):
    monkeypatch.setitem(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], "resend-registration", "30/hour")
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = False
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="existing-token",
        verified_email=False,
    )
    base = controlled_clock[0]
    payloads = [
        {"email": "current@email.com"},
        {"email": "unknown@email.com"},
        {},
        {"email": "not-an-email"},
        {"email": 123},
        {"email": ["not-an-email"]},
    ]
    for i in range(30):
        response = client.post(reverse(RESEND_URL), payloads[i % len(payloads)])
        assert response.status_code == 202
    user.refresh_from_db()
    assert user.email_token == "existing-token"
    assert mail.outbox == []

    settings.EMAIL_VERIFICATION_REQUIRED = True
    with patch("taiga.auth.api.resend_registration_email", side_effect=AssertionError("account lookup")):
        limited = post_resend(user.email)
        assert limited.status_code == 429
        assert int(limited["Retry-After"]) == 3600
        user.refresh_from_db()
        assert user.email_token == "existing-token"
        assert mail.outbox == []

        controlled_clock[0] = base + 100
        still_limited = post_resend(user.email)
        assert still_limited.status_code == 429
        assert int(still_limited["Retry-After"]) == 3500

    controlled_clock[0] = base + 3600
    allowed = post_resend(user.email)
    assert allowed.status_code == 202
    user.refresh_from_db()
    assert user.email_token != "existing-token"
    assert len(mail.outbox) == 1
    assert user.email_token in mail.outbox[0].body


#################
# email verification policy
#################

@pytest.mark.parametrize("option_state", ["absent", False, True])
@pytest.mark.parametrize("public_enabled", [False, True])
def test_email_verification_option_is_independent_from_public_registration(
    client, settings, monkeypatch, option_state, public_enabled, register_form
):
    if option_state == "absent":
        monkeypatch.delattr(settings, "EMAIL_VERIFICATION_REQUIRED", raising=False)
    else:
        monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", option_state, raising=False)
    monkeypatch.setattr(settings, "PUBLIC_REGISTER_ENABLED", public_enabled, raising=False)
    mail.outbox = []

    response = client.post(reverse("auth-register"), register_form)

    if not public_enabled:
        assert response.status_code == 400
    elif option_state is True:
        assert response.status_code == 201
        assert response.data == {"status": "email_verification_required"}
        assert "auth_token" not in response.data
        assert "refresh" not in response.data
    else:
        assert response.status_code == 201
        assert response.data["auth_token"]
        assert response.data["refresh"]


def test_public_registration_pending_sends_one_email(client, settings, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True
    settings.EMAIL_VERIFICATION_REQUIRED = True
    mail.outbox = []

    response = client.post(reverse("auth-register"), register_form)

    assert response.status_code == 201
    assert response.data == {"status": "email_verification_required"}
    assert "sessionid" not in response.cookies
    user = User.objects.get(username=register_form["username"])
    assert user.verified_email is False
    assert user.new_email == register_form["email"]
    uuid.UUID(user.email_token)
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == [register_form["email"]]
    assert message.subject == "You've been Taigatized!"
    assert f"/verify-email/{user.email_token}" in message.body
    assert len(message.alternatives) == 1
    assert f"/verify-email/{user.email_token}" in message.alternatives[0][0]


def test_private_registration_pending_consumes_single_use_invitation(client, settings, register_form):
    settings.PUBLIC_REGISTER_ENABLED = False
    settings.EMAIL_VERIFICATION_REQUIRED = True
    mail.outbox = []
    membership = factories.MembershipFactory(user=None)
    invitation_token = membership.token
    form = dict(register_form, type="private", token=invitation_token)

    response = client.post(reverse("auth-register"), form)

    assert response.status_code == 201
    assert response.data == {"status": "email_verification_required"}
    assert "sessionid" not in response.cookies
    user = User.objects.get(username=form["username"])
    assert user.verified_email is False
    assert user.new_email == form["email"]
    uuid.UUID(user.email_token)
    membership.refresh_from_db()
    assert membership.user_id == user.id
    assert membership.token is None
    assert membership.token_expires_at is None
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [form["email"]]
    assert f"/verify-email/{user.email_token}" in mail.outbox[0].body

    retry_form = dict(form, username="username2", email="user2@email.com")
    retry = client.post(reverse("auth-register"), retry_form)
    assert retry.status_code == 404
    assert not User.objects.filter(username="username2").exists()
    assert len(mail.outbox) == 1


def test_registration_rolls_back_on_email_error(client, settings, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True
    settings.EMAIL_VERIFICATION_REQUIRED = True

    with patch.object(auth_services, "send_register_email", side_effect=RuntimeError("SMTP down")):
        with pytest.raises(RuntimeError, match="SMTP down"):
            client.post(reverse("auth-register"), register_form)

    assert not User.objects.filter(username=register_form["username"]).exists()


def test_private_registration_preserves_invitation_on_email_error(client, settings, register_form):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    membership = factories.MembershipFactory(user=None)
    form = dict(register_form, type="private", token=membership.token)

    with patch.object(auth_services, "send_register_email", side_effect=RuntimeError("SMTP down")):
        with pytest.raises(RuntimeError, match="SMTP down"):
            client.post(reverse("auth-register"), form)

    membership.refresh_from_db()
    assert membership.user_id is None
    assert membership.token == form["token"]
    assert not User.objects.filter(username=form["username"]).exists()


@pytest.mark.usefixtures("resend_email_limits")
def test_new_account_email_verification_flow(client, settings, post_resend, register_form):
    settings.PUBLIC_REGISTER_ENABLED = True
    settings.EMAIL_VERIFICATION_REQUIRED = True
    mail.outbox = []
    response = client.post(reverse("auth-register"), register_form)
    assert response.status_code == 201
    assert response.data == {"status": "email_verification_required"}
    user = User.objects.get(username=register_form["username"])
    first_token = user.email_token
    uuid.UUID(first_token)

    login = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": register_form["password"],
    })
    assert login.status_code == 403
    assert login.data["code"] == "email_verification_required"
    assert "auth_token" not in login.data

    resend = post_resend(user.email)
    assert resend.status_code == 202
    user.refresh_from_db()
    token = user.email_token
    assert token != first_token
    uuid.UUID(token)
    assert len(mail.outbox) == 2
    assert mail.outbox[-1].to == [user.email]
    assert f"/verify-email/{token}" in mail.outbox[-1].body

    throttled = post_resend(user.email)
    assert throttled.status_code == 202
    user.refresh_from_db()
    assert user.email_token == token
    assert len(mail.outbox) == 2

    confirm = client.post(
        reverse("users-change-email"),
        json.dumps({"email_token": token}),
        content_type="application/json",
    )
    assert confirm.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.email_token is None

    login = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": register_form["password"],
    })
    assert login.status_code == 200
    assert login.data["auth_token"]
    assert login.data["refresh"]


def test_old_unverified_account_email_verification_flow(client, settings, post_resend):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    mail.outbox = []
    user = factories.UserFactory.create(
        email="old@email.com",
        verified_email=False,
        email_token=None,
        new_email=None,
    )

    login = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })
    assert login.status_code == 403
    assert login.data["code"] == "email_verification_required"
    assert "auth_token" not in login.data

    resend = post_resend("OLD@email.com")
    assert resend.status_code == 202
    user.refresh_from_db()
    token = user.email_token
    uuid.UUID(token)
    assert user.new_email == user.email
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [user.email]
    assert f"/verify-email/{token}" in mail.outbox[0].body

    confirm = client.post(
        reverse("users-change-email"),
        json.dumps({"email_token": token}),
        content_type="application/json",
    )
    assert confirm.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.email_token is None

    login = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })
    assert login.status_code == 200
    assert login.data["auth_token"]
    assert login.data["refresh"]


@pytest.mark.parametrize("verification_data", [None, "verification-token"])
def test_login_rejects_unverified_user_when_policy_enabled(
    client, settings, verification_data
):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        verified_email=False,
        email_token=verification_data,
        new_email="user@email.com" if verification_data else None,
    )

    response = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })

    assert response.status_code == 403
    assert response.data["code"] == "email_verification_required"
    assert "auth_token" not in response.data
    assert "refresh" not in response.data


def test_login_wrong_password_for_unverified_returns_normal_error(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(verified_email=False)

    response = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": "wrong-password",
    })

    assert response.status_code == 401
    assert response.data["code"] == "invalid_credentials"


def test_login_verified_user_when_policy_enabled(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(verified_email=True)

    response = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })

    assert response.status_code == 200
    assert response.data["auth_token"]
    assert response.data["refresh"]


@pytest.mark.parametrize("option_state", ["absent", False])
def test_login_unverified_allowed_when_policy_disabled(
    client, settings, monkeypatch, option_state
):
    if option_state == "absent":
        monkeypatch.delattr(settings, "EMAIL_VERIFICATION_REQUIRED", raising=False)
    else:
        monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", False, raising=False)
    user = factories.UserFactory.create(verified_email=False)

    response = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })

    assert response.status_code == 200
    assert response.data["auth_token"]
    assert response.data["refresh"]


def test_refresh_skips_user_query_when_verification_disabled(settings):
    settings.EMAIL_VERIFICATION_REQUIRED = False
    user = factories.UserFactory.create(verified_email=False)
    refresh = auth_services.make_auth_response_data(user)["refresh"]

    with CaptureQueriesContext(connection) as queries:
        result = auth_services.refresh_token(refresh)

    assert result["auth_token"]
    assert not any(User._meta.db_table in query["sql"] for query in queries)


def test_refresh_rejects_unverified_user_when_policy_enabled(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = False
    user = factories.UserFactory.create(verified_email=False)
    login = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })
    assert login.status_code == 200

    settings.EMAIL_VERIFICATION_REQUIRED = True
    response = client.post(reverse("auth-refresh"), {"refresh": login.data["refresh"]})

    assert response.status_code == 403
    assert response.data["code"] == "email_verification_required"
    assert "auth_token" not in response.data


def test_open_session_is_blocked_after_enabling_policy(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = False
    user = factories.UserFactory.create(verified_email=False)
    client.login(user)
    assert client.get(reverse("users-me")).status_code == 200

    settings.EMAIL_VERIFICATION_REQUIRED = True
    response = client.get(reverse("users-me"))

    assert response.status_code == 403
    assert response.data["code"] == "email_verification_required"


def test_open_jwt_session_is_blocked_after_enabling_policy(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = False
    user = factories.UserFactory.create(verified_email=False)
    login = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })
    assert login.status_code == 200

    settings.EMAIL_VERIFICATION_REQUIRED = True
    response = client.get(
        reverse("users-me"),
        HTTP_AUTHORIZATION="Bearer {}".format(login.data["auth_token"]),
    )

    assert response.status_code == 403
    assert response.data["code"] == "email_verification_required"


def test_public_resend_works_with_pending_session_when_policy_enabled(client, settings, post_resend):
    mail.outbox = []
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="previous-token",
        verified_email=False,
    )
    client.login(user)

    response = post_resend(user.email)

    assert response.status_code == 202
    user.refresh_from_db()
    assert user.email_token != "previous-token"
    assert len(mail.outbox) == 1


@pytest.mark.parametrize("emit_credentials", [False, True])
def test_plugin_login_rejects_pending_account_and_rolls_back_binding(
    client, settings, monkeypatch, emit_credentials
):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(
        email="pending@email.com",
        verified_email=False,
        email_token=None,
    )
    membership = factories.MembershipFactory(user=None)
    invitation_token = membership.token

    def login_func(request):
        AuthData.objects.create(user=user, key="github", value="12345", extra={})
        if emit_credentials:
            return auth_services.make_auth_response_data(user)
        return {"id": user.id}

    monkeypatch.setitem(auth_services.auth_plugins, "test_provider", {"login_func": login_func})
    response = client.post(reverse("auth-list"), {
        "type": "test_provider",
        "invitation_token": invitation_token,
    })

    assert response.status_code == 403
    assert response.data["code"] == "email_verification_required"
    assert not AuthData.objects.filter(user=user, key="github").exists()
    membership.refresh_from_db()
    assert membership.user is None
    assert membership.token == invitation_token


def test_valid_plugin_login_creates_external_account_and_accepts_invitation(
    client, settings, monkeypatch
):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    membership = factories.MembershipFactory(user=None)
    invitation_token = membership.token
    created = {}

    def login_func(request):
        user = factories.UserFactory.create(
            username="external_user",
            email="external@email.com",
            full_name="External User",
        )
        AuthData.objects.create(user=user, key="github", value="98765", extra={})
        created["user"] = user
        return auth_services.make_auth_response_data(user)

    monkeypatch.setitem(auth_services.auth_plugins, "test_provider", {"login_func": login_func})
    response = client.post(reverse("auth-list"), {
        "type": "test_provider",
        "invitation_token": invitation_token,
    })

    assert response.status_code == 200
    assert response.data["auth_token"]
    assert response.data["refresh"]
    assert AuthData.objects.filter(user=created["user"], key="github").exists()
    membership.refresh_from_db()
    assert membership.user == created["user"]
    assert membership.token is None


def test_policy_toggle_blocks_allows_and_reblocks_without_changing_account(client, settings):
    user = factories.UserFactory.create(
        verified_email=False,
        email_token="pending-token",
        new_email="pending@email.com",
        is_active=True,
    )
    credentials = {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    }
    state = (user.verified_email, user.is_active, user.email_token, user.new_email)

    settings.EMAIL_VERIFICATION_REQUIRED = True
    blocked = client.post(reverse("auth-list"), credentials)
    assert blocked.status_code == 403
    assert blocked.data["code"] == "email_verification_required"
    assert "auth_token" not in blocked.data
    user.refresh_from_db()
    assert (user.verified_email, user.is_active, user.email_token, user.new_email) == state

    settings.EMAIL_VERIFICATION_REQUIRED = False
    allowed = client.post(reverse("auth-list"), credentials)
    assert allowed.status_code == 200
    assert allowed.data["auth_token"]
    assert allowed.data["refresh"]
    me = client.get(
        reverse("users-me"),
        HTTP_AUTHORIZATION="Bearer {}".format(allowed.data["auth_token"]),
    )
    assert me.status_code == 200
    user.refresh_from_db()
    assert (user.verified_email, user.is_active, user.email_token, user.new_email) == state

    settings.EMAIL_VERIFICATION_REQUIRED = True
    reblocked = client.post(reverse("auth-list"), credentials)
    assert reblocked.status_code == 403
    assert reblocked.data["code"] == "email_verification_required"
    assert "auth_token" not in reblocked.data
    assert "refresh" not in reblocked.data
    me = client.get(
        reverse("users-me"),
        HTTP_AUTHORIZATION="Bearer {}".format(allowed.data["auth_token"]),
    )
    assert me.status_code == 403
    assert me.data["code"] == "email_verification_required"
    refreshed = client.post(
        reverse("auth-refresh"),
        {"refresh": allowed.data["refresh"]},
    )
    assert refreshed.status_code == 403
    assert refreshed.data["code"] == "email_verification_required"
    assert "auth_token" not in refreshed.data
    user.refresh_from_db()
    assert (user.verified_email, user.is_active, user.email_token, user.new_email) == state


@pytest.mark.parametrize("policy_enabled", [False, True])
def test_suspension_remains_in_effect_with_email_policy(client, settings, policy_enabled):
    settings.EMAIL_VERIFICATION_REQUIRED = policy_enabled
    user = factories.UserFactory.create(
        verified_email=True,
        is_active=False,
    )

    response = client.post(reverse("auth-list"), {
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })

    assert response.status_code == 401
    assert response.data["code"] == "invalid_credentials"
    assert "auth_token" not in response.data
    assert "refresh" not in response.data
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.is_active is False


@pytest.mark.parametrize('payload', [[], None, 'user@example.com', 42])
def test_resend_ignores_non_object_json(client, settings, payload):
    settings.EMAIL_VERIFICATION_REQUIRED = True

    with patch('taiga.auth.api.resend_registration_email') as resend:
        result = client.post(reverse(RESEND_URL), json.dumps(payload), content_type='application/json')

    assert result.status_code == 202
    assert result.data is None
    resend.assert_not_called()


def test_resend_ip_limit_is_configurable_and_per_ip(client, settings, monkeypatch):
    settings.EMAIL_VERIFICATION_REQUIRED = False
    monkeypatch.setitem(settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES'], 'resend-registration', '1/minute')
    url = reverse(RESEND_URL)
    assert client.post(url, {}).status_code == 202
    assert client.post(url, {}, REMOTE_ADDR="192.0.2.1").status_code == 202

    limited = client.post(url, {})

    assert limited.status_code == 429
    assert 0 < int(limited['Retry-After']) <= 60
    assert limited['X-Throttle-Wait-Seconds'] == limited['Retry-After']
    assert limited.data['_error_type'] == 'taiga.base.exceptions.Throttled'


@pytest.mark.usefixtures("resend_email_limits")
def test_resend_email_limit_applies_across_ips(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(email='pending@example.com', verified_email=False)
    url = reverse(RESEND_URL)
    assert client.post(url, {'email': user.email}).status_code == 202
    user.refresh_from_db()
    token = user.email_token
    assert token

    result = client.post(url, {'email': user.email}, REMOTE_ADDR='192.0.2.1')

    assert result.status_code == 202
    user.refresh_from_db()
    assert user.email_token == token


def test_resend_accepts_existing_address_outside_registration_rules(settings, post_resend):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(email="legacy@intranet", verified_email=False)

    result = post_resend(" LEGACY@INTRANET ")

    assert result.status_code == 202
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [user.email]


@pytest.mark.parametrize("email", [123, ["name@example.org"], "   ", "a\x00b@example.org", "x" * 250 + "@example.org"])
def test_resend_ignores_invalid_email_input(client, settings, email):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    with patch("taiga.auth.api.resend_registration_email") as resend:
        result = client.post(reverse(RESEND_URL), json.dumps({"email": email}), content_type="application/json")

    assert result.status_code == 202
    resend.assert_not_called()


@pytest.mark.usefixtures("resend_email_limits")
def test_resend_minute_limit_survives_hour_rollover(settings, controlled_clock, post_resend):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = factories.UserFactory.create(verified_email=False)
    post_resend(user.email)
    controlled_clock[0] += 3590
    post_resend(user.email)
    user.refresh_from_db()
    token = user.email_token
    assert len(mail.outbox) == 2

    controlled_clock[0] += 10
    result = post_resend(user.email)

    assert result.status_code == 202
    user.refresh_from_db()
    assert user.email_token == token
    assert len(mail.outbox) == 2


def test_application_token_is_blocked_after_enabling_policy(client, settings):
    user = factories.UserFactory.create(verified_email=False)
    token = factories.ApplicationTokenFactory(user=user, token='application-token')
    headers = {'HTTP_AUTHORIZATION': 'Application ' + token.token}
    settings.EMAIL_VERIFICATION_REQUIRED = False
    assert client.get(reverse('users-me'), **headers).status_code == 200

    settings.EMAIL_VERIFICATION_REQUIRED = True
    result = client.get(reverse('users-me'), **headers)

    assert result.status_code == 403
    assert result.data['code'] == 'email_verification_required'
