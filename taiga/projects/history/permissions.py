# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

from taiga.base.api.permissions import (TaigaResourcePermission, HasProjectPerm,
                                        IsAuthenticated, PermissionComponent)

from taiga.permissions.services import is_project_admin
from taiga.projects.models import Membership
from taiga.projects.history.services import get_model_from_key, get_pk_from_key


class IsCommentDeleter(PermissionComponent):
    def check_permissions(self, request, view, obj=None):
        return obj.delete_comment_user and obj.delete_comment_user.get("pk", "not-pk") == request.user.pk


class IsCommentOwner(PermissionComponent):
    def check_permissions(self, request, view, obj=None):
        return obj.user and obj.user.get("pk", "not-pk") == request.user.pk


class IsCommentProjectMember(PermissionComponent):
    def check_permissions(self, request, view, obj=None):
        if not (obj and request.user.is_authenticated):
            return False
        return Membership.objects.filter(project=obj.project, user=request.user).exists()


class IsCommentProjectAdmin(PermissionComponent):
    def check_permissions(self, request, view, obj=None):
        model = get_model_from_key(obj.key)
        pk = get_pk_from_key(obj.key)
        project = model.objects.get(pk=pk)
        return is_project_admin(request.user, project)


class HistoryPermission(TaigaResourcePermission):
    edit_comment_perms = IsCommentOwner() | IsCommentProjectAdmin()


class EpicHistoryPermission(HistoryPermission):
    retrieve_perms = HasProjectPerm('view_epics')
    edit_comment_project_perms = IsAuthenticated() & HasProjectPerm('comment_epic')
    delete_comment_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()
    undelete_comment_perms = (IsCommentProjectAdmin() | IsCommentDeleter()) & IsCommentProjectMember()
    comment_versions_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()


class UserStoryHistoryPermission(HistoryPermission):
    retrieve_perms = HasProjectPerm('view_us')
    edit_comment_project_perms = IsAuthenticated() & HasProjectPerm('comment_us')
    delete_comment_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()
    undelete_comment_perms = (IsCommentProjectAdmin() | IsCommentDeleter()) & IsCommentProjectMember()
    comment_versions_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()


class TaskHistoryPermission(HistoryPermission):
    retrieve_perms = HasProjectPerm('view_tasks')
    edit_comment_project_perms = IsAuthenticated() & HasProjectPerm('comment_task')
    delete_comment_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()
    undelete_comment_perms = (IsCommentProjectAdmin() | IsCommentDeleter()) & IsCommentProjectMember()
    comment_versions_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()


class IssueHistoryPermission(HistoryPermission):
    retrieve_perms = HasProjectPerm('view_issues')
    edit_comment_project_perms = IsAuthenticated() & HasProjectPerm('comment_issue')
    delete_comment_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()
    undelete_comment_perms = (IsCommentProjectAdmin() | IsCommentDeleter()) & IsCommentProjectMember()
    comment_versions_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()


class WikiHistoryPermission(HistoryPermission):
    retrieve_perms = HasProjectPerm('view_wiki_pages')
    edit_comment_project_perms = IsAuthenticated() & HasProjectPerm('comment_wiki_page')
    delete_comment_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()
    undelete_comment_perms = (IsCommentProjectAdmin() | IsCommentDeleter()) & IsCommentProjectMember()
    comment_versions_perms = (IsCommentProjectAdmin() | IsCommentOwner()) & IsCommentProjectMember()
