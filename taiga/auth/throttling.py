# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

from django.core.cache import cache
from django.utils.crypto import salted_hmac

from taiga.base import throttling


class LoginFailRateThrottle(throttling.GlobalThrottlingMixin, throttling.ThrottleByActionMixin, throttling.SimpleRateThrottle):
    scope = "login-fail"
    throttled_actions = ["create", "refresh", "verify"]

    def throttle_success(self, request, view):
        return True

    def finalize(self, request, response, view):
        if response.status_code in [400, 401]:
            self.history.insert(0, self.now)
            self.cache.set(self.key, self.history, self.duration)


class RegisterSuccessRateThrottle(throttling.GlobalThrottlingMixin, throttling.ThrottleByActionMixin, throttling.SimpleRateThrottle):
    scope = "register-success"
    throttled_actions = ["register"]

    def throttle_success(self, request, view):
        return True

    def finalize(self, request, response, view):
        if response.status_code == 201:
            self.history.insert(0, self.now)
            self.cache.set(self.key, self.history, self.duration)


class ResendRegistrationRateThrottle(throttling.GlobalThrottlingMixin, throttling.ThrottleByActionMixin,
                                     throttling.SimpleRateThrottle):
    scope = "resend-registration"
    throttled_actions = ["resend_registration"]

    def get_rate(self):
        return self.THROTTLE_RATES.get(self.scope, "30/hour")


def consume_resend_email_quota(email):
    """Count admitted attempts under the user lock, without changing the public response."""
    scope = "resend-registration-email"
    ident = salted_hmac(scope, email.strip().lower(), algorithm="sha256").hexdigest()
    throttle = throttling.CommonThrottle()
    if scope in throttle.THROTTLE_RATES:
        rates = throttle.get_rates(scope)
    else:
        # Older deployments may replace the entire rate table. Explicit None still disables limits.
        rates = [throttle.parse_rate("1/minute"), throttle.parse_rate("5/hour")]

    counters = []
    for rate, limit, duration in rates:
        key = f"{scope}:{ident}:{rate}"
        if cache.get(key, 0) >= limit:
            return False
        counters.append((key, duration))

    for key, duration in counters:
        if not cache.add(key, 1, timeout=duration):
            try:
                cache.incr(key)
            except ValueError:
                # The window expired between add and incr.
                cache.add(key, 1, timeout=duration)
    return True
