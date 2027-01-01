# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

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
