# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

import pytest
import datetime
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.urls import reverse
from django.db import close_old_connections
from django.test import Client
from django.core.files import File
from django.core.cache import cache as default_cache
from django.utils import timezone

from .. import factories as f
from ..utils import DUMMY_BMP_DATA

from taiga.base.utils import json
from taiga.base.utils.thumbnails import get_thumbnail_url
from taiga.base.utils.dicts import into_namedtuple
from taiga.users import models
from taiga.users.signals import user_change_email
from taiga.users.serializers import LikedObjectSerializer, VotedObjectSerializer
from taiga.auth.tokens import AccessToken, CancelToken
from taiga.permissions.choices import MEMBERS_PERMISSIONS, ANON_PERMISSIONS
from taiga.projects import choices as project_choices
from taiga.users.services import get_watched_list, get_voted_list, get_liked_list
from taiga.projects.notifications.choices import NotifyLevel
from taiga.projects.notifications.models import NotifyPolicy

from easy_thumbnails.files import generate_all_aliases, get_thumbnailer

import os

pytestmark = pytest.mark.django_db


##############################
## Create user
##############################

def test_users_create_through_standard_api(client):
    user = f.UserFactory.create(is_superuser=True)

    url = reverse('users-list')
    data = {}

    response = client.post(url, json.dumps(data), content_type="application/json")
    assert response.status_code == 405

    client.login(user)

    response = client.post(url, json.dumps(data), content_type="application/json")
    assert response.status_code == 405


##############################
## Test sanitize full name
##############################

INVALID_NAMES = [
    "Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod",
    "an <script>evil()</script> example",
    "http://testdomain.com",
    "https://testdomain.com",
    "Visit http://testdomain.com",
]

@pytest.mark.parametrize("full_name", INVALID_NAMES)
def test_sanitize_invalid_user_full_name(client, full_name):
    user = f.UserFactory.create(full_name="test_name")
    url = reverse('users-detail', kwargs={"pk": user.pk})

    client.login(user)
    data = {"full_name": full_name}
    response = client.patch(url, json.dumps(data), content_type="application/json")
    assert response.status_code == 400

VALID_NAMES = [
    "martin seamus mcfly"
]

@pytest.mark.parametrize("full_name", VALID_NAMES)
def test_sanitize_valid_user_full_name(client, full_name):
    user = f.UserFactory.create(full_name="test_name")
    url = reverse('users-detail', kwargs={"pk": user.pk})

    client.login(user)
    data = {"full_name": full_name}
    response = client.patch(url, json.dumps(data), content_type="application/json")
    assert response.status_code == 200


##############################
## Change email
##############################

def test_update_user_with_same_email(client):
    user = f.UserFactory.create(email="same@email.com")
    url = reverse('users-detail', kwargs={"pk": user.pk})
    data = {"email": "same@email.com"}

    client.login(user)
    response = client.patch(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 400
    assert response.data['_error_message'] == 'Duplicated email'

    user.refresh_from_db()
    assert user.email == "same@email.com"


def test_update_user_with_duplicated_email(client):
    f.UserFactory.create(email="one@email.com")
    user = f.UserFactory.create(email="two@email.com")
    url = reverse('users-detail', kwargs={"pk": user.pk})
    data = {"email": "one@email.com"}

    client.login(user)
    response = client.patch(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 400
    assert response.data['_error_message'] == 'Duplicated email'

    user.refresh_from_db()
    assert user.email == "two@email.com"


def test_update_user_with_invalid_email(client):
    user = f.UserFactory.create(email="my@email.com")
    url = reverse('users-detail', kwargs={"pk": user.pk})
    data = {"email": "my@email"}

    client.login(user)
    response = client.patch(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 400
    assert response.data['_error_message'] == 'Invalid email'

    user.refresh_from_db()
    assert user.email == "my@email.com"


def test_update_user_with_unallowed_domain_email(client, settings):
    settings.USER_EMAIL_ALLOWED_DOMAINS = ['email.com']
    user = f.UserFactory.create(email="my@email.com")
    url = reverse('users-detail', kwargs={"pk": user.pk})
    data = {"email": "my@invalid-email.com"}

    client.login(user)
    response = client.patch(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 400
    assert response.data['_error_message'] == 'Invalid email'

    user.refresh_from_db()
    assert user.email == "my@email.com"

def test_update_user_with_allowed_domain_email(client, settings):
    settings.USER_EMAIL_ALLOWED_DOMAINS = ['email.com']

    user = f.UserFactory.create(email="old@email.com")
    url = reverse('users-detail', kwargs={"pk": user.pk})
    data = {"email": "new@email.com"}

    client.login(user)
    response = client.patch(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 200

    user.refresh_from_db()
    assert user.email == "old@email.com"
    assert user.email_token is not None
    assert user.new_email == "new@email.com"


def test_update_user_with_valid_email(client):
    user = f.UserFactory.create(email="old@email.com")
    url = reverse('users-detail', kwargs={"pk": user.pk})
    data = {"email": "new@email.com"}

    client.login(user)
    response = client.patch(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 200
    user.refresh_from_db()
    assert user.email == "old@email.com"
    assert user.email_token is not None
    assert user.new_email == "new@email.com"


def test_change_password_invalidates_password_recovery_token(client):
    user = f.UserFactory.create()
    user.set_password("current-password")
    user.token = "recovery-token"
    user.save()

    client.login(user)
    url = reverse('users-change-password')
    data = {
        "current_password": "current-password",
        "password": "new-password",
    }

    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.check_password("new-password")
    assert user.token is None

    recovery_url = reverse('users-change-password-from-recovery')
    recovery_data = {"token": "recovery-token", "password": "another-password"}
    response = client.post(recovery_url, json.dumps(recovery_data), content_type="application/json")

    assert response.status_code == 400
    user.refresh_from_db()
    assert user.check_password("new-password")


@pytest.mark.parametrize(("password_length", "status_code"), [(128, 204), (129, 400)])
def test_change_password_max_length(client, password_length, status_code):
    user = f.UserFactory.create()
    user.set_password("current-password")
    user.save()
    client.login(user)

    response = client.post(
        reverse('users-change-password'),
        json.dumps({"current_password": "current-password", "password": "p" * password_length}),
        content_type="application/json",
    )

    assert response.status_code == status_code
    user.refresh_from_db()
    assert user.check_password("p" * password_length if status_code == 204 else "current-password")


@pytest.mark.parametrize(("password_length", "status_code"), [(128, 204), (129, 400)])
def test_recovery_password_max_length(client, password_length, status_code):
    user = f.UserFactory.create(token="recovery-token")
    user.token_expires_at = timezone.now() + datetime.timedelta(hours=1)
    user.set_password("current-password")
    user.save()

    response = client.post(
        reverse('users-change-password-from-recovery'),
        json.dumps({"token": "recovery-token", "password": "p" * password_length}),
        content_type="application/json",
    )

    assert response.status_code == status_code
    user.refresh_from_db()
    assert user.check_password("p" * password_length if status_code == 204 else "current-password")


def test_change_password_from_recovery_accepts_recent_token_and_clears_it(client):
    now = timezone.now()
    user = f.UserFactory.create(token="recent-token")
    user.token_expires_at = now + datetime.timedelta(minutes=1)
    user.set_password("current-password")
    user.save()

    with patch("django.utils.timezone.now", return_value=now):
        response = client.post(
            reverse("users-change-password-from-recovery"),
            json.dumps({"token": "recent-token", "password": "new-password"}),
            content_type="application/json",
        )

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.check_password("new-password")
    assert user.token is None
    assert user.token_expires_at is None

    response = client.post(
        reverse("users-change-password-from-recovery"),
        json.dumps({"token": "recent-token", "password": "another-password"}),
        content_type="application/json",
    )
    assert response.status_code == 400
    user.refresh_from_db()
    assert user.check_password("new-password")


@pytest.mark.parametrize("expiration_delta", [datetime.timedelta(seconds=-1), datetime.timedelta(0)])
def test_change_password_from_recovery_rejects_expired_token_without_mutation(client, expiration_delta):
    now = timezone.now()
    user = f.UserFactory.create(token="expired-token")
    user.token_expires_at = now + expiration_delta
    user.set_password("current-password")
    user.save()
    url = reverse("users-change-password-from-recovery")

    with patch("django.utils.timezone.now", return_value=now):
        response = client.post(
            url,
            json.dumps({"token": "expired-token", "password": "new-password"}),
            content_type="application/json",
        )
    unknown_response = client.post(
        url,
        json.dumps({"token": "unknown-token", "password": "new-password"}),
        content_type="application/json",
    )

    assert response.status_code == unknown_response.status_code == 400
    assert response.data["_error_message"] == unknown_response.data["_error_message"]
    user.refresh_from_db()
    assert user.check_password("current-password")
    assert user.token == "expired-token"
    assert user.token_expires_at == now + expiration_delta


def test_change_password_from_recovery_rejects_legacy_token_like_unknown_token(client):
    legacy_user = f.UserFactory.create(token="legacy-token")
    legacy_user.set_password("current-password")
    legacy_user.save()
    unknown_response = client.post(
        reverse("users-change-password-from-recovery"),
        json.dumps({"token": "unknown-token", "password": "new-password"}),
        content_type="application/json",
    )

    response = client.post(
        reverse("users-change-password-from-recovery"),
        json.dumps({"token": "legacy-token", "password": "new-password"}),
        content_type="application/json",
    )

    assert unknown_response.status_code == 400
    assert response.status_code == 400
    assert response.data["_error_message"] == unknown_response.data["_error_message"]
    legacy_user.refresh_from_db()
    assert legacy_user.token == "legacy-token"
    assert legacy_user.check_password("current-password")


def test_password_recovery_sets_configured_expiration(client):
    user = f.UserFactory.create(username="recovery-user")
    now = timezone.now()

    with patch("django.utils.timezone.now", return_value=now):
        response = client.post(
            reverse("users-password-recovery"),
            json.dumps({"username": user.username}),
            content_type="application/json",
        )

    assert response.status_code == 200
    user.refresh_from_db()
    assert user.token is not None
    assert user.token_expires_at == now + settings.PASSWORD_RECOVERY_TOKEN_LIFETIME
    assert len(mail.outbox) == 1


def test_password_recovery_replaces_token_and_expiration(client):
    user = f.UserFactory.create(username="recovery-user")
    url = reverse("users-password-recovery")
    data = json.dumps({"username": user.username})
    first_now = timezone.now()

    with patch("django.utils.timezone.now", return_value=first_now):
        assert client.post(url, data, content_type="application/json").status_code == 200
    user.refresh_from_db()
    first_token = user.token
    first_expiration = user.token_expires_at

    second_now = first_now + datetime.timedelta(seconds=1)
    with patch("django.utils.timezone.now", return_value=second_now):
        assert client.post(url, data, content_type="application/json").status_code == 200
    user.refresh_from_db()
    assert user.token != first_token
    assert user.token_expires_at != first_expiration

    response = client.post(
        reverse("users-change-password-from-recovery"),
        json.dumps({"token": first_token, "password": "new-password"}),
        content_type="application/json",
    )
    assert response.status_code == 400
    response = client.post(
        reverse("users-change-password-from-recovery"),
        json.dumps({"token": user.token, "password": "new-password"}),
        content_type="application/json",
    )
    assert response.status_code == 204


def test_password_recovery_returns_200_for_unknown_username(client):
    response = client.post(
        reverse("users-password-recovery"),
        json.dumps({"username": "unknown-user"}),
        content_type="application/json",
    )

    assert response.status_code == 200
    assert response.data == {
        "detail": "If an account exists for the given username or email, "
        "you'll receive an email with a link to set a new password."
    }
    assert len(mail.outbox) == 0


def test_password_recovery_returns_200_for_unknown_email(client):
    response = client.post(
        reverse("users-password-recovery"),
        json.dumps({"username": "unknown@email.com"}),
        content_type="application/json",
    )

    assert response.status_code == 200
    assert response.data == {
        "detail": "If an account exists for the given username or email, "
        "you'll receive an email with a link to set a new password."
    }
    assert len(mail.outbox) == 0


def test_password_recovery_without_username_returns_400(client):
    response = client.post(
        reverse("users-password-recovery"),
        json.dumps({}),
        content_type="application/json",
    )

    assert response.status_code == 400


def test_validate_requested_email_change(client):
    user = f.UserFactory.create(email="old@email.com", email_token="change_email_token", new_email="new@email.com")
    url = reverse('users-change-email')
    data = {"email_token": "change_email_token"}

    client.login(user)
    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.email_token is None
    assert user.new_email is None
    assert user.email == "new@email.com"


def test_validate_requested_email_change_invalidates_password_recovery_token(client):
    user = f.UserFactory.create(
        email="old@email.com",
        email_token="change_email_token",
        new_email="new@email.com",
        token="recovery-token",
    )
    user.set_password("current-password")
    user.save()

    client.login(user)
    url = reverse('users-change-email')
    data = {"email_token": "change_email_token"}

    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.email == "new@email.com"
    assert user.email_token is None
    assert user.token is None

    recovery_url = reverse('users-change-password-from-recovery')
    recovery_data = {"token": "recovery-token", "password": "new-password"}
    response = client.post(recovery_url, json.dumps(recovery_data), content_type="application/json")

    assert response.status_code == 400
    user.refresh_from_db()
    assert user.check_password("current-password")


def test_validate_requested_email_change_for_anonymous_user(client):
    user = f.UserFactory.create(email="old@email.com", email_token="change_email_token", new_email="new@email.com")
    url = reverse('users-change-email')
    data = {"email_token": "change_email_token"}

    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.email_token is None
    assert user.new_email is None
    assert user.email == "new@email.com"


def test_validate_requested_email_change_without_token(client):
    user = f.UserFactory.create(email_token="change_email_token", new_email="new@email.com")
    url = reverse('users-change-email')
    data = {}

    client.login(user)
    response = client.post(url, json.dumps(data), content_type="application/json")
    assert response.status_code == 400


def test_validate_requested_email_change_with_invalid_token(client):
    user = f.UserFactory.create(email_token="change_email_token", new_email="new@email.com")
    url = reverse('users-change-email')
    data = {"email_token": "invalid_email_token"}

    client.login(user)
    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 400


def test_validate_requested_email_change_for_anonymous_user_and_reset_onpremise_newsletter_form_subscriptions(client):
    user = f.UserFactory.create(email="old@email.com", email_token="change_email_token", new_email="new@email.com")
    user.storage_entries.create(key="dont_ask_premise_newsletter", value=True)

    assert user.storage_entries.count() == 1

    url = reverse('users-change-email')
    data = {"email_token": "change_email_token"}

    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.email_token is None
    assert user.new_email is None
    assert user.email == "new@email.com"
    assert user.storage_entries.count() == 0


def test_confirm_current_email_without_session(client):
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="current-email-token",
        verified_email=False,
        is_active=False,
        token="recovery-token",
    )
    url = reverse('users-change-email')

    response = client.post(url, json.dumps({"email_token": "current-email-token"}), content_type="application/json")

    assert response.status_code == 204
    assert "_auth_user_id" not in client.session
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.new_email is None
    assert user.email_token is None
    assert user.email == "current@email.com"
    assert user.token == "recovery-token"
    assert user.is_active is False


def test_current_email_token_is_single_use(client):
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="current-email-token",
        verified_email=False,
    )
    url = reverse('users-change-email')

    client.post(url, json.dumps({"email_token": "current-email-token"}), content_type="application/json")
    response = client.post(url, json.dumps({"email_token": "current-email-token"}), content_type="application/json")

    assert response.status_code == 400
    user.refresh_from_db()
    assert user.email_token is None
    assert user.verified_email is True


def test_replaced_current_email_token_is_rejected(client):
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="new-token",
        verified_email=False,
    )
    url = reverse('users-change-email')

    response = client.post(url, json.dumps({"email_token": "old-token"}), content_type="application/json")

    assert response.status_code == 400
    user.refresh_from_db()
    assert user.verified_email is False
    assert user.email_token == "new-token"


def test_token_for_another_email_is_rejected(client):
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="current-email-token",
        verified_email=False,
    )
    url = reverse('users-change-email')

    response = client.post(url, json.dumps({"email_token": "another-email-token"}), content_type="application/json")

    assert response.status_code == 400
    user.refresh_from_db()
    assert user.verified_email is False
    assert user.email_token == "current-email-token"


@pytest.mark.django_db(transaction=True)
def test_current_email_token_is_consumed_atomically():
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="current-email-token",
        verified_email=False,
    )
    url = reverse('users-change-email')
    payload = json.dumps({"email_token": "current-email-token"})
    barrier = threading.Barrier(2)

    def submit():
        close_old_connections()
        try:
            client = Client()
            barrier.wait(timeout=5)
            return client.post(url, payload, content_type="application/json").status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: submit(), range(2)))

    assert sorted(results) == [204, 400]
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.email_token is None


def test_change_email_is_limited_by_ip(client, settings):
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["change-email"] = "1/minute"
    default_cache.clear()
    first_user = f.UserFactory.create(
        email="first@email.com",
        new_email="first@email.com",
        email_token="first-token",
        verified_email=False,
    )
    second_user = f.UserFactory.create(
        email="second@email.com",
        new_email="second@email.com",
        email_token="second-token",
        verified_email=False,
    )
    url = reverse('users-change-email')

    try:
        first_response = client.post(url, json.dumps({"email_token": "first-token"}), content_type="application/json")
        second_response = client.post(url, json.dumps({"email_token": "second-token"}), content_type="application/json")
    finally:
        settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["change-email"] = None
        default_cache.clear()

    assert first_response.status_code == 204
    assert second_response.status_code == 429
    first_user.refresh_from_db()
    second_user.refresh_from_db()
    assert first_user.verified_email is True
    assert second_user.verified_email is False
    assert second_user.email_token == "second-token"


def test_get_change_email_has_no_effects(client):
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="current-email-token",
        verified_email=False,
    )
    url = reverse('users-change-email')

    response = client.get(url, {"email_token": "current-email-token"}, content_type="application/json")

    assert response.status_code == 405
    user.refresh_from_db()
    assert user.verified_email is False
    assert user.new_email == "current@email.com"
    assert user.email_token == "current-email-token"


@pytest.mark.parametrize("legacy_token", ["legacy-token", str(uuid.uuid4())])
def test_legacy_registration_link_confirms_current_email(client, legacy_token):
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token=legacy_token,
        verified_email=False,
        is_active=False,
        token="recovery-token",
    )
    user.storage_entries.create(key="dont_ask_premise_newsletter", value=True)
    url = reverse('users-change-email')

    response = client.post(url, json.dumps({"email_token": legacy_token}), content_type="application/json")

    assert response.status_code == 204
    assert "_auth_user_id" not in client.session
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.new_email is None
    assert user.email_token is None
    assert user.email == "current@email.com"
    assert user.token == "recovery-token"
    assert user.is_active is False
    assert user.storage_entries.count() == 1


@pytest.mark.parametrize("option_state", ["absent", False, True])
def test_current_email_link_validates_regardless_of_verification_option(client, monkeypatch, option_state):
    if option_state == "absent":
        monkeypatch.delattr(settings, "EMAIL_VERIFICATION_REQUIRED", raising=False)
    else:
        monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", option_state, raising=False)
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token=str(uuid.uuid4()),
        verified_email=False,
    )
    url = reverse('users-change-email')

    response = client.post(
        url,
        json.dumps({"email_token": user.email_token}),
        content_type="application/json",
    )

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.email_token is None


def test_current_email_link_confirms_with_pending_session_when_policy_enabled(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="current-email-token",
        verified_email=False,
    )
    client.login(user)
    url = reverse('users-change-email')

    response = client.post(
        url,
        json.dumps({"email_token": user.email_token}),
        content_type="application/json",
    )

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True
    assert user.email_token is None


@pytest.mark.parametrize("option_state", ["absent", False, True])
def test_change_email_link_validates_regardless_of_verification_option(client, monkeypatch, option_state):
    if option_state == "absent":
        monkeypatch.delattr(settings, "EMAIL_VERIFICATION_REQUIRED", raising=False)
    else:
        monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", option_state, raising=False)
    user = f.UserFactory.create(
        email="old@email.com",
        new_email="new@email.com",
        email_token="change-email-token",
        verified_email=True,
    )
    url = reverse('users-change-email')

    response = client.post(url, json.dumps({"email_token": "change-email-token"}), content_type="application/json")

    assert response.status_code == 204
    user.refresh_from_db()
    assert user.email == "new@email.com"
    assert user.new_email is None
    assert user.email_token is None


def test_change_email_keeps_suspended_user_inactive_and_emits_signal(client):
    user = f.UserFactory.create(
        email="old@email.com",
        new_email="new@email.com",
        email_token="change-email-token",
        is_active=False,
    )
    received = []

    def handler(sender, **kwargs):
        received.append(kwargs)

    user_change_email.connect(handler, weak=False)
    try:
        response = client.post(
            reverse('users-change-email'),
            json.dumps({"email_token": "change-email-token"}),
            content_type="application/json",
        )
    finally:
        user_change_email.disconnect(handler)

    assert response.status_code == 204
    assert len(received) == 1
    assert received[0]["user"].pk == user.pk
    assert received[0]["old_email"] == "old@email.com"
    assert received[0]["new_email"] == "new@email.com"
    user.refresh_from_db()
    assert user.email == "new@email.com"
    assert user.is_active is False


def test_send_verification_email_requires_session(client):
    mail.outbox = []
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="current-email-token",
        verified_email=False,
    )
    url = reverse('users-send-verification-email')

    response = client.post(url, content_type="application/json")

    assert response.status_code == 401
    user.refresh_from_db()
    assert user.email_token == "current-email-token"
    assert len(mail.outbox) == 0


def test_send_verification_email_resends_current_token_without_rotating_it(client):
    mail.outbox = []
    token = str(uuid.uuid4())
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token=token,
        verified_email=False,
        is_active=True,
    )
    url = reverse('users-send-verification-email')

    client.login(user)
    response = client.post(url, content_type="application/json")

    assert response.status_code == 200
    assert response.data == {"detail": "Mail sended successful!"}
    user.refresh_from_db()
    assert user.email_token == token
    assert token not in json.dumps(response.data)
    assert user.verified_email is False
    assert user.is_active is True
    assert len(mail.outbox) == 1
    assert token in mail.outbox[0].body

    confirm_response = client.post(
        reverse('users-change-email'),
        json.dumps({"email_token": token}),
        content_type="application/json",
    )
    assert confirm_response.status_code == 204
    user.refresh_from_db()
    assert user.verified_email is True


def test_send_verification_email_rejects_verified_user(client):
    mail.outbox = []
    user = f.UserFactory.create(
        email="current@email.com",
        new_email="current@email.com",
        email_token="current-email-token",
        verified_email=True,
    )
    url = reverse('users-send-verification-email')

    client.login(user)
    response = client.post(url, content_type="application/json")

    assert response.status_code == 400
    user.refresh_from_db()
    assert user.email_token == "current-email-token"
    assert len(mail.outbox) == 0


##############################
## Delete user
##############################

def test_delete_self_user(client):
    user = f.UserFactory.create()
    url = reverse('users-detail', kwargs={"pk": user.pk})

    client.login(user)
    response = client.delete(url)

    assert response.status_code == 204
    user = models.User.objects.get(pk=user.id)
    assert user.full_name == "Deleted user"


def test_delete_self_user_with_date_cancelled(client):
    user = f.UserFactory.create()
    url = reverse('users-detail', kwargs={"pk": user.pk})

    client.login(user)
    response = client.delete(url)

    assert response.status_code == 204
    user = models.User.objects.get(pk=user.id)
    assert user.full_name == "Deleted user"

    date_cancelled = datetime.date(user.date_cancelled.year, user.date_cancelled.month, user.date_cancelled.day)
    date_now = datetime.date.today()
    assert date_cancelled == date_now


def test_delete_self_user_blocking_projects(client):
    user = f.UserFactory.create()
    project = f.ProjectFactory.create(owner=user)
    url = reverse('users-detail', kwargs={"pk": user.pk})

    assert project.blocked_code == None
    client.login(user)
    response = client.delete(url)
    project = user.owned_projects.first()
    assert project.blocked_code == project_choices.BLOCKED_BY_OWNER_LEAVING


def test_delete_self_user_remove_membership_projects(client):
    project = f.ProjectFactory.create()
    user = f.UserFactory.create()
    f.create_membership(project=project, user=user)

    url = reverse('users-detail', kwargs={"pk": user.pk})

    assert project.memberships.all().count() == 1

    client.login(user)
    response = client.delete(url)

    assert project.memberships.all().count() == 0


def test_deleted_user_can_not_use_its_token(client):
    user = f.UserFactory.create()
    token = AccessToken.for_user(user)

    headers = {'HTTP_AUTHORIZATION': f'Bearer {token}'}
    url = reverse('users-me')

    response = client.get(url, **headers)
    assert response.status_code == 200, response.data

    user.cancel()

    response = client.get(url, **headers)
    assert response.status_code == 401, response.data


##############################
## Cancel account
##############################

def test_cancel_self_user_with_valid_token(client):
    user = f.UserFactory.create()
    url = reverse('users-cancel')
    cancel_token = CancelToken.for_user(user)
    data = {"cancel_token": str(cancel_token)}
    client.login(user)
    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 204
    user = models.User.objects.get(pk=user.id)
    assert user.full_name == "Deleted user"


def test_cancel_self_user_with_valid_token_but_inactive(client):
    user = f.UserFactory.create(is_active=False)
    url = reverse('users-cancel')
    cancel_token = CancelToken.for_user(user)
    data = {"cancel_token": str(cancel_token)}
    client.login(user)
    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 400

def test_cancel_self_user_with_invalid_token(client):
    user = f.UserFactory.create()
    url = reverse('users-cancel')
    data = {"cancel_token": str(CancelToken())}
    client.login(user)
    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 400

    data = {"cancel_token": "__invalid_token__"}
    client.login(user)
    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 400


def test_cancel_self_user_with_date_cancelled(client):
    user = f.UserFactory.create()
    cancel_token = CancelToken.for_user(user)
    url = reverse('users-cancel')
    data = {"cancel_token": str(cancel_token)}
    client.login(user)
    response = client.post(url, json.dumps(data), content_type="application/json")

    assert response.status_code == 204
    user = models.User.objects.get(pk=user.id)
    assert user.full_name == "Deleted user"

    date_cancelled = datetime.date(user.date_cancelled.year, user.date_cancelled.month, user.date_cancelled.day)
    date_now = datetime.date.today()
    assert date_cancelled == date_now


##############################
## Avatar
##############################

def test_change_avatar(client):
    url = reverse('users-change-avatar')

    user = f.UserFactory()
    client.login(user)

    with NamedTemporaryFile() as avatar:
        # Test no avatar send
        post_data = {}
        response = client.post(url, post_data)
        assert response.status_code == 400

        # Test invalid file send
        post_data = {
            'avatar': avatar
        }
        response = client.post(url, post_data)
        assert response.status_code == 400

        # Test empty valid avatar send
        avatar.write(DUMMY_BMP_DATA)
        avatar.seek(0)
        response = client.post(url, post_data)
        assert response.status_code == 200


def test_change_avatar_with_long_file_name(client):
    url = reverse('users-change-avatar')
    user = f.UserFactory()

    with NamedTemporaryFile(delete=False) as avatar:
        avatar.name=500*"x"+".bmp"
        avatar.write(DUMMY_BMP_DATA)
        avatar.seek(0)

        client.login(user)
        post_data = {'avatar': avatar}
        response = client.post(url, post_data)

        assert response.status_code == 200


@pytest.mark.django_db(transaction=True)
def test_change_avatar_removes_the_old_one(client):
    url = reverse('users-change-avatar')
    user = f.UserFactory()

    with NamedTemporaryFile(delete=False) as avatar:
        avatar.write(DUMMY_BMP_DATA)
        avatar.seek(0)
        user.photo = File(avatar)
        user.save()
        generate_all_aliases(user.photo, include_global=True)

    with NamedTemporaryFile(delete=False) as avatar:
        thumbnailer = get_thumbnailer(user.photo)
        original_photo_paths = [user.photo.path]
        original_photo_paths += [th.path for th in thumbnailer.get_thumbnails()]
        assert all(list(map(os.path.exists, original_photo_paths)))

        client.login(user)
        avatar.write(DUMMY_BMP_DATA)
        avatar.seek(0)
        post_data = {'avatar': avatar}
        response = client.post(url, post_data)

        assert response.status_code == 200
        assert not any(list(map(os.path.exists, original_photo_paths)))


@pytest.mark.django_db(transaction=True)
def test_remove_avatar(client):
    url = reverse('users-remove-avatar')
    user = f.UserFactory()

    with NamedTemporaryFile(delete=False) as avatar:
        avatar.write(DUMMY_BMP_DATA)
        avatar.seek(0)
        user.photo = File(avatar)
        user.save()
        generate_all_aliases(user.photo, include_global=True)

    thumbnailer = get_thumbnailer(user.photo)
    original_photo_paths = [user.photo.path]
    original_photo_paths += [th.path for th in thumbnailer.get_thumbnails()]
    assert all(list(map(os.path.exists, original_photo_paths)))

    client.login(user)
    response = client.post(url)

    assert response.status_code == 200
    assert not any(list(map(os.path.exists, original_photo_paths)))


##############################
## Contacts
##############################

def test_list_contacts_private_projects(client):
    project = f.ProjectFactory.create()
    user_1 = f.UserFactory.create()
    user_2 = f.UserFactory.create()
    role = f.RoleFactory(project=project, permissions=["view_project"])
    membership_1 = f.MembershipFactory.create(project=project, user=user_1, role=role)
    membership_2 = f.MembershipFactory.create(project=project, user=user_2, role=role)

    url = reverse('users-contacts', kwargs={"pk": user_1.pk})
    response = client.get(url, content_type="application/json")
    assert response.status_code == 200
    response_content = response.data
    assert len(response_content) == 0

    client.login(user_1)
    response = client.get(url, content_type="application/json")
    assert response.status_code == 200
    response_content = response.data
    assert len(response_content) == 1
    assert response_content[0]["id"] == user_2.id


def test_list_contacts_no_projects(client):
    user_1 = f.UserFactory.create()
    user_2 = f.UserFactory.create()
    role_1 = f.RoleFactory(permissions=["view_project"])
    role_2 = f.RoleFactory(permissions=["view_project"])
    membership_1 = f.MembershipFactory.create(project=role_1.project, user=user_1, role=role_1)
    membership_2 = f.MembershipFactory.create(project=role_2.project, user=user_2, role=role_2)

    client.login(user_1)

    url = reverse('users-contacts', kwargs={"pk": user_1.pk})
    response = client.get(url, content_type="application/json")
    assert response.status_code == 200

    response_content = response.data
    assert len(response_content) == 0


def test_list_contacts_public_projects(client):
    project = f.ProjectFactory.create(is_private=False,
            anon_permissions=list(map(lambda x: x[0], ANON_PERMISSIONS)),
            public_permissions=list(map(lambda x: x[0], ANON_PERMISSIONS)))

    user_1 = f.UserFactory.create()
    user_2 = f.UserFactory.create()
    role = f.RoleFactory(project=project)
    membership_1 = f.MembershipFactory.create(project=project, user=user_1, role=role)
    membership_2 = f.MembershipFactory.create(project=project, user=user_2, role=role)

    url = reverse('users-contacts', kwargs={"pk": user_1.pk})
    response = client.get(url, content_type="application/json")
    assert response.status_code == 200

    response_content = response.data
    assert len(response_content) == 1
    assert response_content[0]["id"] == user_2.id


def test_list_contacts_filter_exclude_project(client):
    project1 = f.ProjectFactory.create()
    project2 = f.ProjectFactory.create()
    user_1 = f.UserFactory.create()
    user_2 = f.UserFactory.create()
    user_3 = f.UserFactory.create()
    user_4 = f.UserFactory.create()
    role1 = f.RoleFactory(project=project1, permissions=["view_project"])
    role2 = f.RoleFactory(project=project2, permissions=["view_project"])

    membership_11 = f.MembershipFactory.create(project=project1, user=user_1, role=role1)
    membership_12 = f.MembershipFactory.create(project=project1, user=user_2, role=role1)

    membership_21 = f.MembershipFactory.create(project=project2, user=user_1, role=role2)
    membership_23 = f.MembershipFactory.create(project=project2, user=user_3, role=role2)
    membership_24 = f.MembershipFactory.create(project=project2, user=user_4, role=role2)

    url = reverse('users-contacts', kwargs={"pk": user_1.pk})

    client.login(user_1)
    response = client.get(url, content_type="application/json")
    assert response.status_code == 200
    response_content = response.data
    assert len(response_content) == 3

    response = client.get(url + "?exclude_project={}".format(project1.id), content_type="application/json")
    assert response.status_code == 200
    response_content = response.data
    assert len(response_content) == 2

    response = client.get(url + "?exclude_project={}".format(project2.id), content_type="application/json")
    assert response.status_code == 200
    response_content = response.data
    assert len(response_content) == 1


##############################
## Mail permissions
##############################

def test_mail_permissions(client):
    user_1 = f.UserFactory.create(is_superuser=True)
    user_2 = f.UserFactory.create()

    url1 = reverse('users-detail', kwargs={"pk": user_1.pk})
    url2 = reverse('users-detail', kwargs={"pk": user_2.pk})

    # Anonymous user
    response = client.json.get(url1)
    assert response.status_code == 200
    assert "email" not in response.data

    response = client.json.get(url2)
    assert response.status_code == 200
    assert "email" not in response.data

    # Superuser
    client.login(user_1)

    response = client.json.get(url1)
    assert response.status_code == 200
    assert "email" in response.data

    response = client.json.get(url2)
    assert response.status_code == 200
    assert "email" in response.data

    # Normal user
    client.login(user_2)

    response = client.json.get(url1)
    assert response.status_code == 200
    assert "email" not in response.data

    response = client.json.get(url2)
    assert response.status_code == 200
    assert "email" in response.data


##############################
## Watchers, Likes and Votes
##############################

def test_get_watched_list():
    fav_user = f.UserFactory()
    viewer_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=fav_user)
    project.add_watcher(fav_user)

    epic = f.EpicFactory(project=project, subject="Testing epic")
    epic.add_watcher(fav_user)

    user_story = f.UserStoryFactory(project=project, subject="Testing user story")
    user_story.add_watcher(fav_user)

    task = f.TaskFactory(project=project, subject="Testing task")
    task.add_watcher(fav_user)

    issue = f.IssueFactory(project=project, subject="Testing issue")
    issue.add_watcher(fav_user)

    assert len(get_watched_list(fav_user, viewer_user)) == 5
    assert len(get_watched_list(fav_user, viewer_user, type="project")) == 1
    assert len(get_watched_list(fav_user, viewer_user, type="userstory")) == 1
    assert len(get_watched_list(fav_user, viewer_user, type="task")) == 1
    assert len(get_watched_list(fav_user, viewer_user, type="issue")) == 1
    assert len(get_watched_list(fav_user, viewer_user, type="epic")) == 1
    assert len(get_watched_list(fav_user, viewer_user, type="unknown")) == 0

    assert len(get_watched_list(fav_user, viewer_user, q="issue")) == 1
    assert len(get_watched_list(fav_user, viewer_user, q="unexisting text")) == 0


def test_get_liked_list():
    fan_user = f.UserFactory()
    viewer_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=fan_user)
    content_type = ContentType.objects.get_for_model(project)
    f.LikeFactory(content_type=content_type, object_id=project.id, user=fan_user)

    assert len(get_liked_list(fan_user, viewer_user)) == 1
    assert len(get_liked_list(fan_user, viewer_user, type="project")) == 1
    assert len(get_liked_list(fan_user, viewer_user, type="unknown")) == 0

    assert len(get_liked_list(fan_user, viewer_user, q="project")) == 1
    assert len(get_liked_list(fan_user, viewer_user, q="unexisting text")) == 0


def test_get_voted_list():
    fav_user = f.UserFactory()
    viewer_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=fav_user)

    epic = f.EpicFactory(project=project, subject="Testing epic")
    content_type = ContentType.objects.get_for_model(epic)
    f.VoteFactory(content_type=content_type, object_id=epic.id, user=fav_user)
    f.VotesFactory(content_type=content_type, object_id=epic.id, count=1)

    user_story = f.UserStoryFactory(project=project, subject="Testing user story")
    content_type = ContentType.objects.get_for_model(user_story)
    f.VoteFactory(content_type=content_type, object_id=user_story.id, user=fav_user)
    f.VotesFactory(content_type=content_type, object_id=user_story.id, count=1)

    task = f.TaskFactory(project=project, subject="Testing task")
    content_type = ContentType.objects.get_for_model(task)
    f.VoteFactory(content_type=content_type, object_id=task.id, user=fav_user)
    f.VotesFactory(content_type=content_type, object_id=task.id, count=1)

    issue = f.IssueFactory(project=project, subject="Testing issue")
    content_type = ContentType.objects.get_for_model(issue)
    f.VoteFactory(content_type=content_type, object_id=issue.id, user=fav_user)
    f.VotesFactory(content_type=content_type, object_id=issue.id, count=1)

    assert len(get_voted_list(fav_user, viewer_user)) == 4
    assert len(get_voted_list(fav_user, viewer_user, type="epic")) == 1
    assert len(get_voted_list(fav_user, viewer_user, type="userstory")) == 1
    assert len(get_voted_list(fav_user, viewer_user, type="task")) == 1
    assert len(get_voted_list(fav_user, viewer_user, type="issue")) == 1
    assert len(get_voted_list(fav_user, viewer_user, type="unknown")) == 0

    assert len(get_voted_list(fav_user, viewer_user, q="issue")) == 1
    assert len(get_voted_list(fav_user, viewer_user, q="unexisting text")) == 0


def test_get_watched_list_valid_info_for_project():
    fav_user = f.UserFactory()
    viewer_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_epic", "view_us", "view_tasks", "view_issues"])
    project.add_watcher(fav_user)

    raw_project_watch_info = get_watched_list(fav_user, viewer_user)[0]

    project_watch_info = LikedObjectSerializer(into_namedtuple(raw_project_watch_info)).data

    assert project_watch_info["type"] == "project"
    assert project_watch_info["id"] == project.id
    assert project_watch_info["ref"] == None
    assert project_watch_info["slug"] == project.slug
    assert project_watch_info["name"] == project.name
    assert project_watch_info["subject"] == None
    assert project_watch_info["description"] == project.description
    assert project_watch_info["assigned_to"] == None
    assert project_watch_info["status"] == None
    assert project_watch_info["status_color"] == None
    assert project_watch_info["is_private"] == project.is_private
    assert project_watch_info["logo_small_url"] ==  get_thumbnail_url(project.logo, settings.THN_LOGO_SMALL)
    assert project_watch_info["is_fan"] == False
    assert project_watch_info["is_watcher"] == False
    assert project_watch_info["total_watchers"] == 1
    assert project_watch_info["total_fans"] == 0
    assert project_watch_info["project"] == None
    assert project_watch_info["project_name"] == None
    assert project_watch_info["project_slug"] == None
    assert project_watch_info["project_is_private"] == None
    assert project_watch_info["project_blocked_code"] == None
    assert project_watch_info["assigned_to"] == None
    assert project_watch_info["assigned_to_extra_info"] == None


def test_get_watched_list_for_project_with_ignored_notify_level():
    #If the notify policy level is ignore the project shouldn't be in the watched results
    fav_user = f.UserFactory()
    viewer_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project", tags=['test', 'tag'])
    role = f.RoleFactory(project=project, permissions=["view_project", "view_epic", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=fav_user)
    notify_policy = NotifyPolicy.objects.get(user=fav_user, project=project)
    notify_policy.notify_level=NotifyLevel.none
    notify_policy.save()

    watched_list = get_watched_list(fav_user, viewer_user)
    assert len(watched_list) == 0


def test_get_liked_list_valid_info():
    fan_user = f.UserFactory()
    viewer_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")
    content_type = ContentType.objects.get_for_model(project)
    like = f.LikeFactory(content_type=content_type, object_id=project.id, user=fan_user)
    project.refresh_totals()

    raw_project_like_info = get_liked_list(fan_user, viewer_user)[0]
    project_like_info = LikedObjectSerializer(into_namedtuple(raw_project_like_info)).data

    assert project_like_info["type"] == "project"
    assert project_like_info["id"] == project.id
    assert project_like_info["ref"] == None
    assert project_like_info["slug"] == project.slug
    assert project_like_info["name"] == project.name
    assert project_like_info["subject"] == None
    assert project_like_info["description"] == project.description
    assert project_like_info["assigned_to"] == None
    assert project_like_info["status"] == None
    assert project_like_info["status_color"] == None
    assert project_like_info["is_private"] == project.is_private
    assert project_like_info["logo_small_url"] ==  get_thumbnail_url(project.logo, settings.THN_LOGO_SMALL)

    assert project_like_info["is_fan"] == False
    assert project_like_info["is_watcher"] == False
    assert project_like_info["total_watchers"] == 0
    assert project_like_info["total_fans"] == 1
    assert project_like_info["project"] == None
    assert project_like_info["project_name"] == None
    assert project_like_info["project_slug"] == None
    assert project_like_info["project_is_private"] == None
    assert project_like_info["project_blocked_code"] == None
    assert project_like_info["assigned_to"] == None
    assert project_like_info["assigned_to_extra_info"] == None


def test_get_watched_list_valid_info_for_not_project_types():
    fav_user = f.UserFactory()
    viewer_user = f.UserFactory()
    assigned_to_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")

    factories = {
        "epic": f.EpicFactory,
        "userstory": f.UserStoryFactory,
        "task": f.TaskFactory,
        "issue": f.IssueFactory
    }

    for object_type in factories:
        instance = factories[object_type](project=project,
            subject="Testing",
            tags=["test1", "test2"],
            assigned_to=assigned_to_user)

        instance.add_watcher(fav_user)
        raw_instance_watch_info = get_watched_list(fav_user, viewer_user, type=object_type)[0]
        instance_watch_info = VotedObjectSerializer(into_namedtuple(raw_instance_watch_info)).data

        assert instance_watch_info["type"] == object_type
        assert instance_watch_info["id"] == instance.id
        assert instance_watch_info["ref"] == instance.ref
        assert instance_watch_info["slug"] == None
        assert instance_watch_info["name"] == None
        assert instance_watch_info["subject"] == instance.subject
        assert instance_watch_info["description"] == None
        assert instance_watch_info["assigned_to"] == instance.assigned_to.id
        assert instance_watch_info["status"] == instance.status.name
        assert instance_watch_info["status_color"] == instance.status.color

        tags_colors = {tc["name"]:tc["color"] for tc in instance_watch_info["tags_colors"]}
        assert "test1" in tags_colors
        assert "test2" in tags_colors

        assert instance_watch_info["is_private"] == None
        assert instance_watch_info["logo_small_url"] ==  None
        assert instance_watch_info["is_voter"] == False
        assert instance_watch_info["is_watcher"] == False
        assert instance_watch_info["total_watchers"] == 1
        assert instance_watch_info["total_voters"] == 0
        assert instance_watch_info["project"] == instance.project.id
        assert instance_watch_info["project_name"] == instance.project.name
        assert instance_watch_info["project_slug"] == instance.project.slug
        assert instance_watch_info["project_is_private"] == instance.project.is_private
        assert instance_watch_info["project_blocked_code"] == instance.project.blocked_code
        assert instance_watch_info["assigned_to"] != None
        assert instance_watch_info["assigned_to_extra_info"]["username"] == instance.assigned_to.username
        assert instance_watch_info["assigned_to_extra_info"]["full_name_display"] == instance.assigned_to.get_full_name()
        assert instance_watch_info["assigned_to_extra_info"]["photo"] == None
        assert instance_watch_info["assigned_to_extra_info"]["gravatar_id"] != None


def test_get_voted_list_valid_info():
    fav_user = f.UserFactory()
    viewer_user = f.UserFactory()
    assigned_to_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")

    factories = {
        "epic": f.EpicFactory,
        "userstory": f.UserStoryFactory,
        "task": f.TaskFactory,
        "issue": f.IssueFactory
    }

    for object_type in factories:
        instance = factories[object_type](project=project,
            subject="Testing",
            tags=["test1", "test2"],
            assigned_to=assigned_to_user)

        content_type = ContentType.objects.get_for_model(instance)
        vote = f.VoteFactory(content_type=content_type, object_id=instance.id, user=fav_user)
        f.VotesFactory(content_type=content_type, object_id=instance.id, count=3)

        raw_instance_vote_info = get_voted_list(fav_user, viewer_user, type=object_type)[0]
        instance_vote_info = VotedObjectSerializer(into_namedtuple(raw_instance_vote_info)).data

        assert instance_vote_info["type"] == object_type
        assert instance_vote_info["id"] == instance.id
        assert instance_vote_info["ref"] == instance.ref
        assert instance_vote_info["slug"] == None
        assert instance_vote_info["name"] == None
        assert instance_vote_info["subject"] == instance.subject
        assert instance_vote_info["description"] == None
        assert instance_vote_info["assigned_to"] == instance.assigned_to.id
        assert instance_vote_info["status"] == instance.status.name
        assert instance_vote_info["status_color"] == instance.status.color

        tags_colors = {tc["name"]:tc["color"] for tc in instance_vote_info["tags_colors"]}
        assert "test1" in tags_colors
        assert "test2" in tags_colors

        assert instance_vote_info["is_private"] == None
        assert instance_vote_info["logo_small_url"] ==  None
        assert instance_vote_info["is_voter"] == False
        assert instance_vote_info["is_watcher"] == False
        assert instance_vote_info["total_watchers"] == 0
        assert instance_vote_info["total_voters"] == 3
        assert instance_vote_info["project"] == instance.project.id
        assert instance_vote_info["project_name"] == instance.project.name
        assert instance_vote_info["project_slug"] == instance.project.slug
        assert instance_vote_info["project_is_private"] == instance.project.is_private
        assert instance_vote_info["project_blocked_code"] == instance.project.blocked_code
        assert instance_vote_info["assigned_to"] != None
        assert instance_vote_info["assigned_to_extra_info"]["username"] == instance.assigned_to.username
        assert instance_vote_info["assigned_to_extra_info"]["full_name_display"] == instance.assigned_to.get_full_name()
        assert instance_vote_info["assigned_to_extra_info"]["photo"] == None
        assert instance_vote_info["assigned_to_extra_info"]["gravatar_id"] != None



def test_get_watched_list_with_liked_and_voted_objects(client):
    fav_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=fav_user)
    project.add_watcher(fav_user)
    content_type = ContentType.objects.get_for_model(project)
    f.LikeFactory(content_type=content_type, object_id=project.id, user=fav_user)

    voted_elements_factories = {
        "epic": f.EpicFactory,
        "userstory": f.UserStoryFactory,
        "task": f.TaskFactory,
        "issue": f.IssueFactory
    }

    for object_type in voted_elements_factories:
        instance = voted_elements_factories[object_type](project=project)
        content_type = ContentType.objects.get_for_model(instance)
        instance.add_watcher(fav_user)
        f.VoteFactory(content_type=content_type, object_id=instance.id, user=fav_user)

    client.login(fav_user)
    url = reverse('users-watched', kwargs={"pk": fav_user.pk})
    response = client.get(url, content_type="application/json")

    for element_data in response.data:
        #assert element_data["is_watcher"] == True
        if element_data["type"] == "project":
            assert element_data["is_fan"] == True
        else:
            assert element_data["is_voter"] == True


def test_get_liked_list_with_watched_objects(client):
    fav_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=fav_user)
    project.add_watcher(fav_user)
    content_type = ContentType.objects.get_for_model(project)
    f.LikeFactory(content_type=content_type, object_id=project.id, user=fav_user)

    client.login(fav_user)
    url = reverse('users-liked', kwargs={"pk": fav_user.pk})
    response = client.get(url, content_type="application/json")

    element_data  = response.data[0]
    assert element_data["is_watcher"] == True
    assert element_data["is_fan"] == True


def test_get_voted_list_with_watched_objects(client):
    fav_user = f.UserFactory()

    project = f.ProjectFactory(is_private=False, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=fav_user)

    voted_elements_factories = {
        "epic": f.EpicFactory,
        "userstory": f.UserStoryFactory,
        "task": f.TaskFactory,
        "issue": f.IssueFactory
    }

    for object_type in voted_elements_factories:
        instance = voted_elements_factories[object_type](project=project)
        content_type = ContentType.objects.get_for_model(instance)
        instance.add_watcher(fav_user)
        f.VoteFactory(content_type=content_type, object_id=instance.id, user=fav_user)

    client.login(fav_user)
    url = reverse('users-voted', kwargs={"pk": fav_user.pk})
    response = client.get(url, content_type="application/json")

    for element_data in response.data:
        assert element_data["is_watcher"] == True
        assert element_data["is_voter"] == True


def test_get_watched_list_permissions():
    fav_user = f.UserFactory()
    viewer_unpriviliged_user = f.UserFactory()
    viewer_priviliged_user = f.UserFactory()

    project = f.ProjectFactory(is_private=True, name="Testing project")
    project.add_watcher(fav_user)
    role = f.RoleFactory(project=project, permissions=["view_project", "view_epic", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=viewer_priviliged_user)

    epic = f.EpicFactory(project=project, subject="Testing epic")
    epic.add_watcher(fav_user)

    user_story = f.UserStoryFactory(project=project, subject="Testing user story")
    user_story.add_watcher(fav_user)

    task = f.TaskFactory(project=project, subject="Testing task")
    task.add_watcher(fav_user)

    issue = f.IssueFactory(project=project, subject="Testing issue")
    issue.add_watcher(fav_user)

    #If the project is private a viewer user without any permission shouldn' see
    # any vote
    assert len(get_watched_list(fav_user, viewer_unpriviliged_user)) == 0

    #If the project is private but the viewer user has permissions the votes should
    # be accessible
    assert len(get_watched_list(fav_user, viewer_priviliged_user)) == 5

    #If the project is private but has the required anon permissions the votes should
    # be accessible by any user too
    project.anon_permissions = ["view_project", "view_epic", "view_us", "view_tasks", "view_issues"]
    project.save()
    assert len(get_watched_list(fav_user, viewer_unpriviliged_user)) == 5


def test_get_liked_list_permissions():
    fan_user = f.UserFactory()
    viewer_unpriviliged_user = f.UserFactory()
    viewer_priviliged_user = f.UserFactory()

    project = f.ProjectFactory(is_private=True, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=viewer_priviliged_user)
    content_type = ContentType.objects.get_for_model(project)
    f.LikeFactory(content_type=content_type, object_id=project.id, user=fan_user)

    #If the project is private a viewer user without any permission shouldn' see
    # any vote
    assert len(get_liked_list(fan_user, viewer_unpriviliged_user)) == 0

    #If the project is private but the viewer user has permissions the votes should
    # be accessible
    assert len(get_liked_list(fan_user, viewer_priviliged_user)) == 1

    #If the project is private but has the required anon permissions the votes should
    # be accessible by any user too
    project.anon_permissions = ["view_project", "view_us", "view_tasks", "view_issues"]
    project.save()
    assert len(get_liked_list(fan_user, viewer_unpriviliged_user)) == 1


def test_get_voted_list_permissions():
    fav_user = f.UserFactory()
    viewer_unpriviliged_user = f.UserFactory()
    viewer_priviliged_user = f.UserFactory()

    project = f.ProjectFactory(is_private=True, name="Testing project")
    role = f.RoleFactory(project=project, permissions=["view_project", "view_epic", "view_us", "view_tasks", "view_issues"])
    membership = f.MembershipFactory(project=project, role=role, user=viewer_priviliged_user)

    epic = f.EpicFactory(project=project, subject="Testing epic")
    content_type = ContentType.objects.get_for_model(epic)
    f.VoteFactory(content_type=content_type, object_id=epic.id, user=fav_user)
    f.VotesFactory(content_type=content_type, object_id=epic.id, count=1)

    user_story = f.UserStoryFactory(project=project, subject="Testing user story")
    content_type = ContentType.objects.get_for_model(user_story)
    f.VoteFactory(content_type=content_type, object_id=user_story.id, user=fav_user)
    f.VotesFactory(content_type=content_type, object_id=user_story.id, count=1)

    task = f.TaskFactory(project=project, subject="Testing task")
    content_type = ContentType.objects.get_for_model(task)
    f.VoteFactory(content_type=content_type, object_id=task.id, user=fav_user)
    f.VotesFactory(content_type=content_type, object_id=task.id, count=1)

    issue = f.IssueFactory(project=project, subject="Testing issue")
    content_type = ContentType.objects.get_for_model(issue)
    f.VoteFactory(content_type=content_type, object_id=issue.id, user=fav_user)
    f.VotesFactory(content_type=content_type, object_id=issue.id, count=1)

    #If the project is private a viewer user without any permission shouldn' see
    # any vote
    assert len(get_voted_list(fav_user, viewer_unpriviliged_user)) == 0

    #If the project is private but the viewer user has permissions the votes should
    # be accessible
    assert len(get_voted_list(fav_user, viewer_priviliged_user)) == 4

    #If the project is private but has the required anon permissions the votes should
    # be accessible by any user too
    project.anon_permissions = ["view_project", "view_epic", "view_us", "view_tasks", "view_issues"]
    project.save()
    assert len(get_voted_list(fav_user, viewer_unpriviliged_user)) == 4

##############################
## Retrieve user
##############################

def test_users_retrieve_throttling_api(client):
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["user-detail"] = "1/minute"

    user = f.UserFactory.create()

    url = reverse('users-detail', kwargs={"pk": user.pk})
    data = {}

    response = client.get(url, content_type="application/json")
    assert response.status_code == 200

    response = client.get(url, content_type="application/json")
    assert response.status_code == 429
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["user-detail"] = None
    default_cache.clear()


def test_users_by_username_throttling_api(client):
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["user-detail"] = "1/minute"
    user = f.UserFactory.create(username="test-user-detail")

    url = reverse('users-by-username')
    data = {}

    response = client.get(url, {"username": user.username}, content_type="application/json")
    assert response.status_code == 200

    response = client.get(url, {"username": user.username}, content_type="application/json")
    assert response.status_code == 429
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["user-detail"] = None
    default_cache.clear()


def test_password_recovery_does_not_issue_token_for_unverified_when_policy_enabled(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    mail.outbox = []
    user = f.UserFactory.create(verified_email=False, token=None, token_expires_at=None)

    response = client.post(
        reverse("users-password-recovery"),
        json.dumps({"username": user.username}),
        content_type="application/json",
    )

    assert response.status_code == 200
    user.refresh_from_db()
    assert user.token is None
    assert user.token_expires_at is None
    assert mail.outbox == []


def test_change_password_from_recovery_blocks_unverified_when_policy_enabled(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = f.UserFactory.create(
        verified_email=False,
        token="recovery-token",
        token_expires_at=timezone.now() + settings.PASSWORD_RECOVERY_TOKEN_LIFETIME,
    )
    user.set_password("current-password")
    user.save()

    response = client.post(
        reverse("users-change-password-from-recovery"),
        json.dumps({"token": "recovery-token", "password": "new-password"}),
        content_type="application/json",
    )

    assert response.status_code == 403
    assert response.data["code"] == "email_verification_required"
    user.refresh_from_db()
    assert user.check_password("current-password")
    assert user.token == "recovery-token"


def test_change_password_blocks_pending_session_when_policy_enabled(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = f.UserFactory.create(verified_email=False)
    client.login(user)

    response = client.post(
        reverse("users-change-password"),
        json.dumps({"current_password": user.username, "password": "new-password"}),
        content_type="application/json",
    )

    assert response.status_code == 403
    assert response.data["code"] == "email_verification_required"
    user.refresh_from_db()
    assert user.check_password(user.username)
