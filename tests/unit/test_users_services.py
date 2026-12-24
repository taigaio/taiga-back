# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

import uuid

import pytest

from taiga.users import services

from .. import factories as f


pytestmark = pytest.mark.django_db


def test_issue_stores_uuid_token_for_current_email():
    user = f.UserFactory.create()

    token = services.issue_email_verification_token(user)

    user.refresh_from_db()
    assert uuid.UUID(token)
    assert user.email_token == token
    assert user.new_email == user.email


def test_issue_replaces_previous_token():
    user = f.UserFactory.create()
    old_token = services.issue_email_verification_token(user)

    new_token = services.issue_email_verification_token(user)

    user.refresh_from_db()
    assert user.email_token == new_token
    assert new_token != old_token


def test_issue_preserves_other_fields():
    user = f.UserFactory.create(token="recovery-token", verified_email=False, is_active=False)
    original_email = user.email

    services.issue_email_verification_token(user)

    user.refresh_from_db()
    assert user.email == original_email
    assert user.token == "recovery-token"
    assert user.verified_email is False
    assert user.is_active is False


def test_issue_refuses_pending_email_change():
    user = f.UserFactory.create(new_email="pending@email.com")
    original_token = user.email_token

    with pytest.raises(ValueError):
        services.issue_email_verification_token(user)

    user.refresh_from_db()
    assert user.new_email == "pending@email.com"
    assert user.email_token == original_token



def test_current_token_validates():
    user = f.UserFactory.create()
    token = services.issue_email_verification_token(user)

    user.refresh_from_db()
    assert services.is_valid_email_verification_token(user, token) is True


def test_validation_does_not_modify_user():
    user = f.UserFactory.create(verified_email=False, is_active=False, token="recovery-token")
    token = services.issue_email_verification_token(user)

    user.refresh_from_db()
    services.is_valid_email_verification_token(user, token)

    user.refresh_from_db()
    assert user.verified_email is False
    assert user.is_active is False
    assert user.token == "recovery-token"
    assert user.email == user.new_email


def test_invalid_token_is_rejected():
    user = f.UserFactory.create()
    services.issue_email_verification_token(user)

    user.refresh_from_db()
    assert services.is_valid_email_verification_token(user, "wrong-token") is False


def test_replaced_token_is_rejected():
    user = f.UserFactory.create()
    old_token = services.issue_email_verification_token(user)
    new_token = services.issue_email_verification_token(user)

    user.refresh_from_db()
    assert services.is_valid_email_verification_token(user, old_token) is False
    assert services.is_valid_email_verification_token(user, new_token) is True


def test_token_is_rejected_when_email_does_not_match_new_email():
    user = f.UserFactory.create()
    token = services.issue_email_verification_token(user)

    user.new_email = "other@email.com"
    user.save(update_fields=["new_email"])

    assert services.is_valid_email_verification_token(user, token) is False
