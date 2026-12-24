# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

from django.urls import reverse

from taiga.base.utils import json

from tests import factories as f
from tests.utils import disconnect_signals, reconnect_signals

import pytest
pytestmark = pytest.mark.django_db


def setup_module(module):
    disconnect_signals()


def teardown_module(module):
    reconnect_signals()


def test_auth_create(client):
    url = reverse('auth-list')

    user = f.UserFactory.create()

    login_data = json.dumps({
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })

    result = client.post(url, login_data, content_type="application/json")
    assert result.status_code == 200


def test_auth_refresh(client):
    url = reverse('auth-list')

    user = f.UserFactory.create()

    login_data = json.dumps({
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })

    result = client.post(url, login_data, content_type="application/json")
    assert result.status_code == 200

    url = reverse('auth-refresh')

    refresh_data = json.dumps({
        "refresh": result.data["refresh"],
    })

    result = client.post(url, refresh_data, content_type="application/json")
    assert result.status_code == 200


def test_auth_action_register_with_short_password(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = True
    url = reverse('auth-register')

    register_data = json.dumps({
        "type": "public",
        "username": "test",
        "password": "test",
        "full_name": "test",
        "email": "test@test.com",
        "accepted_terms": True,
    })

    result = client.post(url, register_data, content_type="application/json")
    assert result.status_code == 400, result.json()


def test_auth_action_register(client, settings):
    settings.PUBLIC_REGISTER_ENABLED = True
    url = reverse('auth-register')

    register_data = json.dumps({
        "type": "public",
        "username": "test",
        "password": "test123",
        "full_name": "test123",
        "email": "test@test.com",
        "accepted_terms": True,
    })

    result = client.post(url, register_data, content_type="application/json")
    assert result.status_code == 201, result.json()


def test_auth_create_and_refresh_reject_unverified_when_policy_enabled(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = False
    user = f.UserFactory.create(verified_email=False)
    login_data = json.dumps({
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })
    login = client.post(reverse('auth-list'), login_data, content_type="application/json")
    assert login.status_code == 200
    refresh_token = login.data["refresh"]

    settings.EMAIL_VERIFICATION_REQUIRED = True
    login = client.post(reverse('auth-list'), login_data, content_type="application/json")
    assert login.status_code == 403
    assert login.data["code"] == "email_verification_required"
    assert "auth_token" not in login.data

    refresh_data = json.dumps({"refresh": refresh_token})
    refreshed = client.post(reverse('auth-refresh'), refresh_data, content_type="application/json")
    assert refreshed.status_code == 403
    assert refreshed.data["code"] == "email_verification_required"
    assert "auth_token" not in refreshed.data


def test_auth_verified_user_can_login_and_refresh_with_policy_enabled(client, settings):
    settings.EMAIL_VERIFICATION_REQUIRED = True
    user = f.UserFactory.create(verified_email=True)
    login_data = json.dumps({
        "type": "normal",
        "username": user.username,
        "password": user.username,
    })
    login = client.post(reverse('auth-list'), login_data, content_type="application/json")
    assert login.status_code == 200

    refresh_data = json.dumps({"refresh": login.data["refresh"]})
    refreshed = client.post(reverse('auth-refresh'), refresh_data, content_type="application/json")
    assert refreshed.status_code == 200
    assert refreshed.data["auth_token"]
