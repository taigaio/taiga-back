# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

import json

from django.conf import settings
from django.urls import reverse

from taiga.projects.history.choices import HistoryType
from taiga.projects.history.models import HistoryEntry
from taiga.projects.history.services import make_key_from_model_object
from taiga.projects.models import Membership

from tests import factories as f
from tests.utils import disconnect_signals, reconnect_signals

import pytest
pytestmark = pytest.mark.django_db


def setup_module(module):
    disconnect_signals()


def teardown_module(module):
    reconnect_signals()


ENTITIES = [
    ("epic", "view_epics", "comment_epic", f.EpicFactory, f.EpicAttachmentFactory,
     "epic-history-detail"),
    ("userstory", "view_us", "comment_us", f.UserStoryFactory, f.UserStoryAttachmentFactory,
     "userstory-history-detail"),
    ("task", "view_tasks", "comment_task", f.TaskFactory, f.TaskAttachmentFactory,
     "task-history-detail"),
    ("issue", "view_issues", "comment_issue", f.IssueFactory, f.IssueAttachmentFactory,
     "issue-history-detail"),
    ("wiki", "view_wiki_pages", "comment_wiki_page", f.WikiPageFactory, f.WikiAttachmentFactory,
     "wiki-history-detail"),
]


@pytest.fixture(params=ENTITIES, ids=[entity[0] for entity in ENTITIES])
def entity(request):
    name, perm, comment_perm, factory, attachment_factory, url_name = request.param
    return type("Entity", (object,), {"name": name, "perm": perm, "comment_perm": comment_perm,
                                      "factory": factory,
                                      "attachment_factory": attachment_factory,
                                      "url_name": url_name})


def add_member(project, permissions):
    user = f.UserFactory()
    f.create_membership(project=project, user=user,
                        role=f.RoleFactory(project=project, permissions=permissions))
    return user


def post_action(client, entity, action, obj, history_entry, payload=None):
    return client.post(action_url(entity, action, obj, history_entry),
                       json.dumps(payload or {}), content_type="application/json")


def action_url(entity, action, obj, history_entry):
    url_name = entity.url_name.replace("-detail", "-" + action.replace("_", "-"))
    return "{}?id={}".format(reverse(url_name, kwargs={"pk": obj.pk}), history_entry.id)


def build_private_project():
    # anon_permissions and public_permissions empty on purpose: they are merged in
    # by calculate_permissions and would grant access to every user.
    return f.ProjectFactory(is_private=True, anon_permissions=[], public_permissions=[])


def create_history_entry(obj, comment, user):
    return f.HistoryEntryFactory.create(type=HistoryType.change,
                                       project=obj.project,
                                       comment=comment,
                                       key=make_key_from_model_object(obj),
                                       diff={},
                                       user={"pk": user.pk})


@pytest.fixture
def data(entity):
    m = type("Models", (object,), {})

    m.owner = f.UserFactory()
    m.member_with_entity_perm = f.UserFactory()
    m.member_only_view_project = f.UserFactory()
    m.project_admin = f.UserFactory()
    m.stranger = f.UserFactory()

    # anon_permissions and public_permissions empty on purpose: calculate_permissions
    # always merges them in, and they would grant view_project to every user.
    m.private_project = f.ProjectFactory(is_private=True, anon_permissions=[],
                                         public_permissions=[], owner=m.owner)
    m.public_project = f.ProjectFactory(is_private=False, anon_permissions=["view_project"],
                                        public_permissions=[], owner=m.owner)

    f.MembershipFactory(project=m.private_project, user=m.member_with_entity_perm,
                        role__project=m.private_project, role__permissions=[entity.perm])
    f.MembershipFactory(project=m.private_project, user=m.member_only_view_project,
                        role__project=m.private_project, role__permissions=["view_project"])
    f.MembershipFactory(project=m.private_project, user=m.project_admin, is_admin=True)

    m.obj = entity.factory(project=m.private_project)
    m.history_entry = create_history_entry(m.obj, "legit comment", m.owner)
    m.public_obj = entity.factory(project=m.public_project)
    create_history_entry(m.public_obj, "legit comment", m.owner)

    m.url = reverse(entity.url_name, kwargs={"pk": m.obj.pk})
    m.public_url = reverse(entity.url_name, kwargs={"pk": m.public_obj.pk})
    return m


def test_history_retrieve_is_forbidden_without_entity_permission(client, data):
    observed = {}

    client.login(data.member_only_view_project)
    observed["member with view_project only"] = client.get(data.url).status_code

    client.login(data.stranger)
    observed["stranger in private project"] = client.get(data.url).status_code

    client.logout()
    observed["anonymous with view_project only (public project)"] = client.get(data.public_url).status_code

    anonymous_status = observed.pop("anonymous with view_project only (public project)")
    assert observed == {
        "member with view_project only": 403,
        "stranger in private project": 403,
    }
    assert anonymous_status in (401, 403)


def test_history_retrieve_is_allowed_with_entity_permission(client, data):
    client.login(data.member_with_entity_perm)
    response = client.get(data.url)
    assert response.status_code == 200
    comments = [entry["comment"] for entry in response.data if entry["key"] == data.history_entry.key]
    assert comments == ["legit comment"]

    client.login(data.project_admin)
    assert client.get(data.url).status_code == 200


@pytest.mark.parametrize("with_entity_perm", [False, True], ids=["without", "with"])
def test_external_and_anonymous_access_follows_entity_permission(client, entity, with_entity_perm):
    owner = f.UserFactory()
    permissions = ["view_project"] + ([entity.perm] if with_entity_perm else [])
    project = f.ProjectFactory(is_private=False, anon_permissions=permissions,
                               public_permissions=permissions, owner=owner)
    obj = entity.factory(project=project)
    history_entry = create_history_entry(obj, "legit comment", owner)
    url = reverse(entity.url_name, kwargs={"pk": obj.pk})

    client.logout()
    anonymous_status = client.get(url).status_code

    client.login(f.UserFactory())
    external_response = client.get(url)

    if with_entity_perm:
        assert anonymous_status == 200
        assert external_response.status_code == 200
        comments = [entry["comment"] for entry in external_response.data
                    if entry["key"] == history_entry.key]
        assert comments == ["legit comment"]
    else:
        assert anonymous_status in (401, 403)
        assert external_response.status_code == 403


def test_expelled_author_cannot_manage_its_comment(client, entity):
    project = build_private_project()
    author = add_member(project, [entity.comment_perm])
    obj = entity.factory(project=project)
    history_entry = create_history_entry(obj, "legit comment", author)
    membership = Membership.objects.get(project=project, user=author)

    client.login(author)
    assert post_action(client, entity, "edit_comment", obj, history_entry, {"comment": "edited"}).status_code == 200

    membership.delete()

    observed = {
        "edit_comment": post_action(client, entity, "edit_comment", obj, history_entry, {"comment": "edited again"}).status_code,
        "delete_comment": post_action(client, entity, "delete_comment", obj, history_entry, {}).status_code,
        "undelete_comment": post_action(client, entity, "undelete_comment", obj, history_entry, {}).status_code,
        "comment_versions": client.get(action_url(entity, "comment_versions", obj,
                                                  history_entry)).status_code,
    }
    assert observed == {"edit_comment": 403, "delete_comment": 403,
                        "undelete_comment": 403, "comment_versions": 403}

    history_entry.refresh_from_db()
    assert history_entry.comment == "edited"


def test_member_author_manages_its_comment(client, entity):
    project = build_private_project()
    author = add_member(project, [entity.perm, entity.comment_perm])
    obj = entity.factory(project=project)
    history_entry = create_history_entry(obj, "legit comment", author)

    client.login(author)
    assert post_action(client, entity, "edit_comment", obj, history_entry, {"comment": "edited"}).status_code == 200
    assert client.get(action_url(entity, "comment_versions", obj,
                                 history_entry)).status_code == 200
    assert post_action(client, entity, "delete_comment", obj, history_entry).status_code == 200
    assert post_action(client, entity, "undelete_comment", obj, history_entry).status_code == 200

    history_entry.refresh_from_db()
    assert history_entry.comment == "edited"
    assert history_entry.delete_comment_date is None


def test_author_loses_history_access_after_role_change(client, entity):
    project = build_private_project()
    author = add_member(project, [entity.perm, entity.comment_perm])
    obj = entity.factory(project=project)
    history_entry = create_history_entry(obj, "original", author)
    active_entry = create_history_entry(obj, "another comment", author)

    client.login(author)
    assert post_action(client, entity, "edit_comment", obj, history_entry,
                       {"comment": "edited"}).status_code == 200
    assert post_action(client, entity, "delete_comment", obj, history_entry).status_code == 200

    membership = Membership.objects.get(project=project, user=author)
    membership.role = f.RoleFactory(project=project, permissions=[])
    membership.save(update_fields=["role"])

    assert client.get(action_url(entity, "comment_versions", obj, history_entry)).status_code == 403
    assert post_action(client, entity, "delete_comment", obj, active_entry).status_code == 403
    assert post_action(client, entity, "undelete_comment", obj, history_entry).status_code == 403


def test_current_project_permissions_control_comment_editing(client, entity):
    source = build_private_project()
    project = f.ProjectFactory(is_private=False, anon_permissions=[],
                               public_permissions=[entity.perm])
    author = add_member(source, [entity.comment_perm])
    obj = entity.factory(project=source)
    history_entry = create_history_entry(obj, "original", author)
    type(obj).objects.filter(pk=obj.pk).update(project=project)
    client.login(author)
    payload = {"comment": "edited"}
    assert post_action(client, entity, "edit_comment", obj, history_entry, payload).status_code == 403

    Membership.objects.get(project=source, user=author).delete()
    project.public_permissions = [entity.comment_perm]
    project.save(update_fields=["public_permissions"])
    assert post_action(client, entity, "edit_comment", obj, history_entry, payload).status_code == 200

    client.login(f.UserFactory())
    assert post_action(client, entity, "edit_comment", obj, history_entry, payload).status_code == 403

    history_entry.refresh_from_db()
    assert history_entry.comment == "edited"


def test_moved_comment_uses_current_project_membership(client, entity):
    source = build_private_project()
    target = f.ProjectFactory(is_private=False, anon_permissions=[],
                              public_permissions=[entity.perm, entity.comment_perm])
    author = add_member(source, [entity.perm, entity.comment_perm])
    obj = entity.factory(project=source)
    entry = create_history_entry(obj, "original", author)
    type(obj).objects.filter(pk=obj.pk).update(project=target)

    client.login(author)
    versions = action_url(entity, "comment_versions", obj, entry)
    assert client.get(versions).status_code == 403
    assert post_action(client, entity, "delete_comment", obj, entry).status_code == 403

    admin = f.UserFactory()
    f.MembershipFactory(project=target, user=admin, is_admin=True)
    client.login(admin)
    assert client.get(versions).status_code == 200
    assert post_action(client, entity, "delete_comment", obj, entry).status_code == 200
    assert post_action(client, entity, "undelete_comment", obj, entry).status_code == 200


def test_member_author_with_only_view_permission_cannot_edit(client, entity):
    project = build_private_project()
    author = add_member(project, [entity.perm])
    obj = entity.factory(project=project)
    history_entry = create_history_entry(obj, "original", author)

    client.login(author)
    assert post_action(client, entity, "edit_comment", obj, history_entry,
                       {"comment": "edited"}).status_code == 403


def test_project_admin_manages_comment_of_another_user(client, entity):
    project = build_private_project()
    author = add_member(project, [entity.perm])
    admin = f.UserFactory()
    f.create_membership(project=project, user=admin,
                        role=f.RoleFactory(project=project, permissions=[]), is_admin=True)
    obj = entity.factory(project=project)
    history_entry = create_history_entry(obj, "legit comment", author)

    client.login(admin)
    assert post_action(client, entity, "edit_comment", obj, history_entry, {"comment": "edited by admin"}).status_code == 200
    assert client.get(action_url(entity, "comment_versions", obj,
                                 history_entry)).status_code == 200
    assert post_action(client, entity, "delete_comment", obj, history_entry).status_code == 200
    assert post_action(client, entity, "undelete_comment", obj, history_entry).status_code == 200


def test_never_member_cannot_manage_comment_of_another_user(client, entity):
    project = build_private_project()
    author = add_member(project, [entity.perm])
    obj = entity.factory(project=project)
    history_entry = create_history_entry(obj, "legit comment", author)

    client.login(f.UserFactory())
    observed = {
        "edit_comment": post_action(client, entity, "edit_comment", obj, history_entry, {"comment": "edited"}).status_code,
        "delete_comment": post_action(client, entity, "delete_comment", obj, history_entry, {}).status_code,
        "undelete_comment": post_action(client, entity, "undelete_comment", obj, history_entry, {}).status_code,
        "comment_versions": client.get(action_url(entity, "comment_versions", obj,
                                                  history_entry)).status_code,
    }
    assert observed == {"edit_comment": 403, "delete_comment": 403,
                        "undelete_comment": 403, "comment_versions": 403}


def test_expelled_author_cannot_leak_attachment_url_through_comment_edit(client, entity):
    project = build_private_project()
    author = add_member(project, [entity.perm])
    obj = entity.factory(project=project)
    history_entry = create_history_entry(obj, "legit comment", author)

    other_attachment = entity.attachment_factory(project=project, content_object=obj,
                                                 owner=add_member(project, [entity.perm]))
    attachment_url = other_attachment.attached_file.url
    markdown = "![x]({}#_taiga-refresh={}:{})".format(settings.MEDIA_URL, entity.name,
                                                      other_attachment.id)

    Membership.objects.get(project=project, user=author).delete()

    client.login(author)
    response = post_action(client, entity, "edit_comment", obj, history_entry, {"comment": markdown})
    assert response.status_code == 403

    history_entry.refresh_from_db()
    assert attachment_url not in history_entry.comment_html
    assert attachment_url not in json.dumps(history_entry.comment_versions or [])
    assert history_entry.comment == "legit comment"
    assert not HistoryEntry.objects.filter(
        project=project, comment_html__contains=attachment_url).exists()
