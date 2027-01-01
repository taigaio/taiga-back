# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from settings.secret_key import resolve_secret_key


REPO_ROOT = Path(__file__).resolve().parents[2]

VALID_ENV_KEY = "env-key-that-is-long-and-random-enough"
VALID_EXPLICIT_KEY = "explicit-key-that-is-long-and-random-enough"


def _effective_secret_key(env_value, config_value):
    # Mirror the settings layering: settings/common.py reads the
    # environment, then settings/config.py may override it. The value
    # that must be checked is the final, effective one.
    secret_key = env_value
    if config_value is not None:
        secret_key = config_value
    return secret_key


@pytest.mark.parametrize("debug", [False, True])
def test_valid_environment_value_is_preserved(debug):
    effective = _effective_secret_key(VALID_ENV_KEY, None)
    assert resolve_secret_key(effective, debug) == VALID_ENV_KEY


@pytest.mark.parametrize("debug", [False, True])
def test_valid_explicit_value_overrides_environment(debug):
    effective = _effective_secret_key(VALID_ENV_KEY, VALID_EXPLICIT_KEY)
    assert resolve_secret_key(effective, debug) == VALID_EXPLICIT_KEY


@pytest.mark.parametrize(
    "secret_key",
    [
        None,
        "",
        "   ",
        "changeme",
        "change-me-to-a-long-random-value",
        "replace-with-a-long-random-value",
    ],
)
def test_production_rejects_absent_blank_and_example_values(secret_key):
    with pytest.raises(ValueError, match="stable production SECRET_KEY"):
        resolve_secret_key(secret_key, debug=False)


def test_production_rejects_example_overriding_valid_environment():
    # An example placeholder left in settings/config.py must not silently
    # replace a valid environment value.
    effective = _effective_secret_key(VALID_ENV_KEY, "changeme")
    with pytest.raises(ValueError, match="stable production SECRET_KEY"):
        resolve_secret_key(effective, debug=False)


@pytest.mark.parametrize("secret_key", [None, "", "   ", "changeme"])
def test_development_fallback_is_random_and_warns(secret_key):
    with pytest.warns(UserWarning, match="development fallback"):
        first = resolve_secret_key(secret_key, debug=True)
    with pytest.warns(UserWarning, match="development fallback"):
        second = resolve_secret_key(secret_key, debug=True)
    assert len(first) >= 40
    assert first != second
    assert first != secret_key


def _resolve_in_fresh_process(secret_key, debug):
    # Simulate a separate worker process resolving its effective config.
    code = (
        "import warnings; warnings.simplefilter('ignore');"
        "from settings.secret_key import resolve_secret_key;"
        f"print(resolve_secret_key({secret_key!r}, debug={debug!r}))"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )


def test_separate_processes_agree_on_stable_production_value():
    first = _resolve_in_fresh_process(VALID_ENV_KEY, debug=False)
    second = _resolve_in_fresh_process(VALID_ENV_KEY, debug=False)
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert first.stdout.strip() == VALID_ENV_KEY
    assert second.stdout.strip() == VALID_ENV_KEY


def test_separate_process_rejects_missing_production_value():
    result = _resolve_in_fresh_process(None, debug=False)
    assert result.returncode != 0
    assert "stable production SECRET_KEY" in result.stderr


def test_separate_development_processes_get_different_fallbacks():
    first = _resolve_in_fresh_process(None, debug=True)
    second = _resolve_in_fresh_process(None, debug=True)
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert len(first.stdout.strip()) >= 40
    assert first.stdout.strip() != second.stdout.strip()


# --- Real Django startup tests -------------------------------------------
#
# The helper tests above are not enough on their own: Django's
# LazySettings refuses an absent or empty SECRET_KEY, and some modules
# read SECRET_KEY at import time, before AppConfig.ready() runs. These
# tests therefore start real Django processes (web setup, worker-style
# import and collectstatic) with a settings module layered the way
# settings/config.py is: settings.common first, then overrides.

_STARTUP_CODE = """
import django
import json

django.setup()

from django.conf import settings
from taiga.auth.settings import DEFAULTS

print(json.dumps({
    "secret": settings.SECRET_KEY,
    "signing": DEFAULTS["SIGNING_KEY"],
}))
"""

_WORKER_CODE = """
import json

# A Celery worker imports this module before django.setup() runs.
from taiga.celery import app

import django

django.setup()

from django.conf import settings
from taiga.auth.settings import DEFAULTS

print(json.dumps({
    "secret": settings.SECRET_KEY,
    "signing": DEFAULTS["SIGNING_KEY"],
    "telemetry": "send-telemetry-once-a-day" in app.conf.beat_schedule,
}))
"""


def _run_django_process(tmp_path, debug, code=_STARTUP_CODE, argv=None,
                        secret_key="__absent__", env_key=None):
    lines = [
        "from settings.common import *  # noqa",
        f"DEBUG = {debug!r}",
        "INSTALLED_APPS = ["
        "'django.contrib.contenttypes', "
        "'django.contrib.auth', "
        "'django.contrib.staticfiles', "
        "'taiga.base'"
        "]",
        "ENABLE_TELEMETRY = True",
        "LOGGING_CONFIG = None",
        "AUTH_USER_MODEL = 'auth.User'",
        f"STATIC_ROOT = {str(tmp_path / 'static')!r}",
        "DATABASES = {'default': {"
        "'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}",
    ]
    if secret_key != "__absent__":
        lines.append(f"SECRET_KEY = {secret_key!r}")
    (tmp_path / "startup_settings.py").write_text("\n".join(lines) + "\n")

    env = dict(os.environ)
    env.pop("TAIGA_SECRET_KEY", None)
    if env_key is not None:
        env["TAIGA_SECRET_KEY"] = env_key
    env["DJANGO_SETTINGS_MODULE"] = "startup_settings"
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), str(REPO_ROOT)])

    return subprocess.run(
        argv or [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )


def _stdout_json(result):
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])



@pytest.mark.parametrize("secret_key", [None, "", "   ", "changeme"])
def test_development_startup_resolves_missing_or_empty(tmp_path, secret_key):
    result = _run_django_process(tmp_path, debug=True, secret_key=secret_key)
    payload = _stdout_json(result)
    assert len(payload["secret"]) >= 40
    assert payload["secret"] != secret_key
    # The import-time consumer must see the same resolved value.
    assert payload["signing"] == payload["secret"]
    assert "development fallback" in result.stderr


def test_development_worker_import_resolves_before_consumers(tmp_path):
    result = _run_django_process(
        tmp_path, debug=True, code=_WORKER_CODE, secret_key=""
    )
    payload = _stdout_json(result)
    assert len(payload["secret"]) >= 40
    assert payload["signing"] == payload["secret"]
    assert payload["telemetry"] is True


@pytest.mark.parametrize("secret_key", ["__absent__", "", "changeme"])
def test_production_startup_rejects_missing_or_empty(tmp_path, secret_key):
    result = _run_django_process(tmp_path, debug=False, secret_key=secret_key)
    assert result.returncode != 0
    assert "stable production SECRET_KEY" in result.stderr


def test_production_worker_import_rejects_missing(tmp_path):
    result = _run_django_process(tmp_path, debug=False, code=_WORKER_CODE)
    assert result.returncode != 0
    assert "stable production SECRET_KEY" in result.stderr


def test_production_startup_preserves_environment_value(tmp_path):
    result = _run_django_process(
        tmp_path, debug=False, env_key=VALID_ENV_KEY
    )
    payload = _stdout_json(result)
    assert payload["secret"] == VALID_ENV_KEY
    assert payload["signing"] == VALID_ENV_KEY


def test_production_startup_explicit_value_overrides_environment(tmp_path):
    result = _run_django_process(
        tmp_path,
        debug=False,
        secret_key=VALID_EXPLICIT_KEY,
        env_key=VALID_ENV_KEY,
    )
    payload = _stdout_json(result)
    assert payload["secret"] == VALID_EXPLICIT_KEY
    assert payload["signing"] == VALID_EXPLICIT_KEY


def test_production_startup_rejects_example_overriding_environment(tmp_path):
    result = _run_django_process(
        tmp_path, debug=False, secret_key="changeme", env_key=VALID_ENV_KEY
    )
    assert result.returncode != 0
    assert "stable production SECRET_KEY" in result.stderr


def test_collectstatic_runs_without_a_runtime_secret(tmp_path):
    # Build-time command: it runs before a runtime secret exists and
    # does not serve requests, so production rejection must not apply.
    result = _run_django_process(
        tmp_path,
        debug=False,
        argv=[
            sys.executable,
            "-m",
            "django",
            "collectstatic",
            "--no-input",
            "--dry-run",
        ],
    )
    assert result.returncode == 0, result.stderr
