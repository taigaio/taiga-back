# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

import secrets
import sys
import warnings


# Placeholder values that have appeared in example configuration. They are
# not usable secrets: every deployment that kept one would share the same
# value, so they are treated the same as a missing value.
EXAMPLE_SECRET_KEYS = frozenset({
    "changeme",
    "change-me-to-a-long-random-value",
    "replace-with-a-long-random-value",
})


def _is_usable(secret_key):
    if not isinstance(secret_key, str):
        return False
    stripped = secret_key.strip()
    return bool(stripped) and stripped not in EXAMPLE_SECRET_KEYS


def resolve_secret_key(secret_key, debug):
    """
    Return the effective SECRET_KEY after all settings overrides.

    This is called once the settings module has finished loading, so the
    value seen here is the final one: a valid value set explicitly in
    ``settings/config.py`` wins over the ``TAIGA_SECRET_KEY`` environment
    variable read in ``settings/common.py``, and either is preserved as-is.

    In production (``debug`` is false) the secret must be stable and
    explicit, and the same for every process, so an absent, blank or
    example value is rejected instead of being replaced with a per-process
    random value that would differ between workers and restarts.

    In development only, an absent, blank or example value falls back to a
    random value generated for this process, with a warning. Sessions and
    tokens then stop working on restart until a stable value is configured.
    """
    if _is_usable(secret_key):
        return secret_key

    if debug:
        warnings.warn(
            "No usable SECRET_KEY is configured; using a random value for "
            "this process only (development fallback). Set TAIGA_SECRET_KEY "
            "(or SECRET_KEY in settings/config.py) to a long random value "
            "for a stable key.",
            stacklevel=2,
        )
        return secrets.token_urlsafe(50)

    raise ValueError(
        "A stable production SECRET_KEY must be configured. Set the "
        "TAIGA_SECRET_KEY environment variable, or SECRET_KEY in "
        "settings/config.py, to a long random value that is the same for "
        "every process. Absent, blank and example values are not accepted "
        "in production."
    )


# Build-time management commands that run before a runtime secret
# exists (for example in the Docker image build) and do not serve
# requests or sign anything. They are exempt from the check below.
BUILD_TIME_COMMANDS = frozenset({"collectstatic", "compilemessages"})


def ensure_secret_key_resolved():
    """
    Resolve the effective ``SECRET_KEY`` in place, exactly once.

    This must run after the settings module has finished loading (so
    ``settings/config.py`` overrides are final) but before anything
    reads ``SECRET_KEY`` at import time. It is therefore called from
    the earliest startup points -- app config creation, the Celery
    worker module and the auth settings module -- rather than from
    ``AppConfig.ready()``, which runs after models and other modules
    may already have captured the value.

    The raw value is read from the wrapped settings object, not via
    ``settings.SECRET_KEY``: Django's ``LazySettings`` raises
    ``ImproperlyConfigured`` for an absent or empty ``SECRET_KEY``, so
    a plain ``getattr`` there can never observe the value that needs
    resolving, in development or production.

    Safe to call repeatedly: the resolved value is stored back, so
    later calls (and later import-time consumers in the same process)
    see the same value, including the development fallback.
    """
    if len(sys.argv) > 1 and sys.argv[1] in BUILD_TIME_COMMANDS:
        return None

    from django.conf import settings
    from django.core.exceptions import ImproperlyConfigured

    # Reading DEBUG loads the settings module in full, applying every
    # override, without touching SECRET_KEY.
    debug = settings.DEBUG
    wrapped = settings._wrapped
    raw = settings.__dict__.get(
        "SECRET_KEY", getattr(wrapped, "SECRET_KEY", None)
    )

    try:
        resolved = resolve_secret_key(raw, debug)
    except ValueError as exc:
        raise ImproperlyConfigured(str(exc)) from exc

    if resolved != raw:
        # Store on the wrapped object as well as on LazySettings:
        # LazySettings.__setattr__ only sets an instance attribute,
        # so without this a later call would read the old raw value
        # from the wrapped object and resolve again.
        wrapped.SECRET_KEY = resolved
        settings.SECRET_KEY = resolved

    return resolved
