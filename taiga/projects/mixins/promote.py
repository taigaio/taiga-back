# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

#
from django.utils.translation import gettext as _

from taiga.base import response
from taiga.base.decorators import detail_route
from taiga.projects.tasks.models import Task
from taiga.projects.services.promote import promote_to_us

from . import validators


class PromoteToUserStoryMixin:
    """
    Promote an instance to User Story.
    """

    @detail_route(methods=["POST"])
    def promote_to_user_story(self, request, pk=None):
        validator = validators.PromoteToUserStoryValidator(data=request.DATA)
        if not validator.is_valid():
            return response.BadRequest(validator.errors)

        data = validator.data

        obj = self.get_object()
        if obj.project_id != data["project_id"]:
            return response.BadRequest({"project_id": _("The project doesn't match the object's project")})

        self.check_permissions(request, 'promote_to_us', obj.project)
        self.pre_conditions_archived(obj)
        self.pre_conditions_blocked(obj)

        ret = promote_to_us(obj)
        self.persist_history_snapshot(obj=obj)

        # delete source task if required
        if isinstance(obj, Task):
            obj.delete()

        return response.Ok(ret)
