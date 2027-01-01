# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

from django.apps import AppConfig


class BaseAppConfig(AppConfig):
    name = "taiga.base"
    verbose_name = "Base App Config"

    def __init__(self, app_name, app_module):
        super().__init__(app_name, app_module)

        # Resolve the effective SECRET_KEY here, not in ready().
        # populate() creates every app config before importing any
        # models, and the settings module has finished loading by
        # then, so this sees the final SECRET_KEY and DEBUG after
        # every override in settings/config.py. ready() runs after
        # models and other modules may already have read SECRET_KEY
        # at import time, which would freeze the unresolved value.
        # In production the secret must be stable and explicit; see
        # settings/secret_key.py.
        from settings.secret_key import ensure_secret_key_resolved

        ensure_secret_key_resolved()

    def ready(self):
        from .signals.thumbnails import connect_thumbnail_signals
        from .signals.cleanup_files import connect_cleanup_files_signals

        connect_thumbnail_signals()
        connect_cleanup_files_signals()
