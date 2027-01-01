# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

import os
import subprocess
import sys


def _secret_key_from_fresh_process(env_extra):
    env = {k: v for k, v in os.environ.items() if k != "TAIGA_SECRET_KEY"}
    env.update(env_extra)
    out = subprocess.run(
        [sys.executable, "-c",
         "import warnings; warnings.simplefilter('ignore');"
         "from settings import common; print(common.SECRET_KEY)"],
        capture_output=True, text=True, env=env, check=True,
    )
    return out.stdout.strip()


def test_secret_key_comes_from_environment():
    key = _secret_key_from_fresh_process({"TAIGA_SECRET_KEY": "test-key-from-env"})
    assert key == "test-key-from-env"


def test_secret_key_is_random_when_environment_is_unset():
    first = _secret_key_from_fresh_process({})
    second = _secret_key_from_fresh_process({})
    assert len(first) >= 40
    assert first != second
