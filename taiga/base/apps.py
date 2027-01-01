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

    def ready(self):
        self._resolve_secret_key()

        from .signals.thumbnails import connect_thumbnail_signals
        from .signals.cleanup_files import connect_cleanup_files_signals

        connect_thumbnail_signals()
        connect_cleanup_files_signals()

    @staticmethod
    def _resolve_secret_key():
        # ready() runs after the settings module has finished loading, so
        # this sees the effective SECRET_KEY and DEBUG after every
        # override in settings/config.py, not just the value read from
        # the environment in settings/common.py. In production the
        # secret must be stable and explicit; see settings/secret_key.py.
        import sys

        # Build-time commands that run before a runtime secret exists
        # (for example in the Docker image build) and do not serve
        # requests or sign anything are exempt.
        if len(sys.argv) > 1 and sys.argv[1] in (
            "collectstatic",
            "compilemessages",
        ):
            return

        from django.conf import settings
        from django.core.exceptions import ImproperlyConfigured

        from settings.secret_key import resolve_secret_key

        try:
            settings.SECRET_KEY = resolve_secret_key(
                getattr(settings, "SECRET_KEY", None),
                getattr(settings, "DEBUG", False),
            )
        except ValueError as exc:
            raise ImproperlyConfigured(str(exc)) from exc
