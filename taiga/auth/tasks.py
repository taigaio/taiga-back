# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

from taiga.base.mails import mail_builder
from taiga.celery import app
from taiga.users.models import User


@app.task
def send_verification_email(user_id, email_token, email):
    user = (
        User.objects.filter(
            id=user_id,
            email=email,
            email_token=email_token,
            new_email=email,
            verified_email=False,
        )
        .first()
    )
    if user is None:
        return
    message = mail_builder.send_verification(user, {"user": user})
    message.send()
