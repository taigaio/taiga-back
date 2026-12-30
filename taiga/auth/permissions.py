# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

from taiga.base.api.permissions import TaigaResourcePermission, AllowAny


class AuthPermission(TaigaResourcePermission):
    get_token_perms = AllowAny()
    refresh_token_perms = AllowAny()
    verify_token_perms = AllowAny()
    register_perms = AllowAny()
    resend_registration_perms = AllowAny()
