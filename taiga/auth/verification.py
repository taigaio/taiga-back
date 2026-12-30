# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

from django.conf import settings

from .exceptions import EmailVerificationRequired


def email_verification_required(user):
    return bool(
        getattr(settings, "EMAIL_VERIFICATION_REQUIRED", False)
        and not getattr(user, "verified_email", True)
    )


def is_email_verification_exempt(request):
    view = (getattr(request, "parser_context", None) or {}).get("view")
    return getattr(view, "action", None) in getattr(view, "email_verification_exempt_actions", ())


def check_email_verification(user, request=None):
    if request is not None and is_email_verification_exempt(request):
        return
    if email_verification_required(user):
        raise EmailVerificationRequired()
