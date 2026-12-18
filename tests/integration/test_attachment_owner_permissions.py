# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

import json

from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

from taiga.projects.attachments.permissions import RawAttachmentPermission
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
    ("epic", "view_epics", "modify_epic", "comment_epic",
     f.EpicFactory, f.EpicAttachmentFactory,
     "epic-attachments-detail", "epic-attachments-list"),
    ("userstory", "view_us", "modify_us", "comment_us",
     f.UserStoryFactory, f.UserStoryAttachmentFactory,
     "userstory-attachments-detail", "userstory-attachments-list"),
    ("task", "view_tasks", "modify_task", "comment_task",
     f.TaskFactory, f.TaskAttachmentFactory,
     "task-attachments-detail", "task-attachments-list"),
    ("issue", "view_issues", "modify_issue", "comment_issue",
     f.IssueFactory, f.IssueAttachmentFactory,
     "issue-attachments-detail", "issue-attachments-list"),
    ("wiki", "view_wiki_pages", "modify_wiki_page", "comment_wiki_page",
     f.WikiPageFactory, f.WikiAttachmentFactory,
     "wiki-attachments-detail", "wiki-attachments-list"),
]


@pytest.fixture(params=ENTITIES, ids=[entity[0] for entity in ENTITIES])
def entity(request):
    (name, view_perm, modify_perm, comment_perm, factory,
     attachment_factory, url_name, list_url_name) = request.param
    return type("Entity", (object,), {
        "name": name,
        "view_perm": view_perm,
        "modify_perm": modify_perm,
        "comment_perm": comment_perm,
        "factory": factory,
        "attachment_factory": attachment_factory,
        "url_name": url_name,
        "list_url_name": list_url_name,
        "bulk_url_name": list_url_name.replace("-list", "-bulk-update-order"),
    })


def detail_url(entity, attachment):
    return reverse(entity.url_name, kwargs={"pk": attachment.pk})


def build_private_project():
    # anon_permissions and public_permissions empty on purpose: they are merged in
    # by calculate_permissions and would grant access to every user.
    return f.ProjectFactory(is_private=True, anon_permissions=[], public_permissions=[])


def add_member(project, permissions):
    user = f.UserFactory()
    f.create_membership(project=project, user=user,
                        role=f.RoleFactory(project=project, permissions=permissions))
    return user


def patch_attached_file(client, url, uploaded_file):
    data = encode_multipart(BOUNDARY, {"attached_file": uploaded_file})
    return client.patch(url, data, content_type=MULTIPART_CONTENT)


def create_payload(entity, obj):
    return {"description": "test",
            "object_id": obj.pk,
            "project": obj.project_id,
            "attached_file": SimpleUploadedFile("test.txt", b"test")}


def test_expelled_owner_cannot_use_its_attachment(client, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    expelled = f.UserFactory()
    membership = f.create_membership(project=project, user=expelled,
                                     role=f.RoleFactory(project=project,
                                                        permissions=[entity.view_perm,
                                                                     entity.modify_perm]))
    attachment = entity.attachment_factory(project=project, content_object=obj, owner=expelled)
    url = detail_url(entity, attachment)
    list_url = reverse(entity.list_url_name)

    client.login(expelled)
    assert client.get(url).status_code == 200

    membership.delete()

    assert client.get(url).status_code == 403
    assert client.patch(url, json.dumps({"description": "changed"}),
                        content_type="application/json").status_code == 403
    assert client.get(list_url).data == []
    assert client.post(list_url, create_payload(entity, obj)).status_code == 403
    assert client.delete(url).status_code == 403


@pytest.mark.parametrize("keeps_modify_permission", [False, True])
def test_owner_without_view_permission_cannot_manage_attachment(client, entity,
                                                                keeps_modify_permission):
    project = build_private_project()
    obj = entity.factory(project=project)
    owner = add_member(project, [entity.view_perm, entity.modify_perm])
    membership = Membership.objects.get(project=project, user=owner)
    attachment = entity.attachment_factory(project=project, content_object=obj, owner=owner)
    url = detail_url(entity, attachment)
    membership.role = f.RoleFactory(
        project=project, permissions=[entity.modify_perm] if keeps_modify_permission else []
    )
    membership.save(update_fields=["role"])
    client.login(owner)

    assert client.get(url).status_code == 403
    assert client.patch(url, json.dumps({"description": "changed"}),
                        content_type="application/json").status_code == 403
    assert client.delete(url).status_code == 403


def test_raw_attachment_follows_owner_role_changes(rf, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    owner = add_member(project, [entity.view_perm])
    membership = Membership.objects.get(project=project, user=owner)
    original_role = membership.role
    attachment = entity.attachment_factory(project=project, content_object=obj, owner=owner)

    request = rf.get("/")
    request.user = owner
    assert RawAttachmentPermission(request, None).check_permissions("retrieve", attachment)

    membership.role = f.RoleFactory(project=project, permissions=[])
    membership.save(update_fields=["role"])
    request.user = type(owner).objects.get(pk=owner.pk)
    assert not RawAttachmentPermission(request, None).check_permissions("retrieve", attachment)

    membership.role = original_role
    membership.save(update_fields=["role"])
    request.user = type(owner).objects.get(pk=owner.pk)
    assert RawAttachmentPermission(request, None).check_permissions("retrieve", attachment)


def test_raw_attachment_denies_former_owner(rf, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    owner = add_member(project, [entity.view_perm])
    attachment = entity.attachment_factory(project=project, content_object=obj, owner=owner)
    Membership.objects.get(project=project, user=owner).delete()

    request = rf.get("/")
    request.user = owner

    assert not RawAttachmentPermission(request, None).check_permissions("retrieve", attachment)


def test_raw_attachment_denies_unauthorized_external_user(rf, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    attachment = entity.attachment_factory(project=project, content_object=obj)
    request = rf.get("/")
    request.user = f.UserFactory()

    assert not RawAttachmentPermission(request, None).check_permissions("retrieve", attachment)


def test_expelled_owner_cannot_read_attachment_after_file_replacement(client, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    expelled = f.UserFactory()
    membership = f.create_membership(project=project, user=expelled,
                                     role=f.RoleFactory(project=project,
                                                        permissions=[entity.modify_perm]))
    attachment = entity.attachment_factory(project=project, content_object=obj, owner=expelled)
    url = detail_url(entity, attachment)
    original_sha1 = attachment.sha1

    membership.delete()
    modifier = add_member(project, [entity.view_perm, entity.modify_perm])

    client.login(modifier)
    response = patch_attached_file(client, url, SimpleUploadedFile("replaced.txt", b"new contents"))
    assert response.status_code == 200

    attachment.refresh_from_db()
    assert attachment.sha1 != original_sha1

    client.login(expelled)
    assert client.get(url).status_code == 403


def test_view_only_member_manages_its_own_attachment(client, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    member = add_member(project, [entity.view_perm])
    attachment = entity.attachment_factory(project=project, content_object=obj, owner=member)
    url = detail_url(entity, attachment)
    list_url = reverse(entity.list_url_name)

    client.login(member)
    assert client.get(url).status_code == 200
    assert client.patch(url, json.dumps({"description": "changed"}),
                        content_type="application/json").status_code == 200

    response = client.get(list_url)
    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [attachment.pk]

    assert client.delete(url).status_code == 204


def test_external_commenter_manages_its_own_attachment(client, entity):
    # A member that comments but cannot modify still manages its own attachment.
    project = f.ProjectFactory(is_private=False, anon_permissions=[],
                               public_permissions=[entity.view_perm, entity.comment_perm])
    obj = entity.factory(project=project)
    user = f.UserFactory()
    f.create_membership(project=project, user=user,
                        role=f.RoleFactory(project=project,
                                           permissions=[entity.view_perm, entity.comment_perm]))
    list_url = reverse(entity.list_url_name)

    client.login(user)
    payload = create_payload(entity, obj)
    payload["from_comment"] = True
    response = client.post(list_url, payload)
    assert response.status_code == 201

    url = reverse(entity.url_name, kwargs={"pk": response.data["id"]})
    assert client.get(url).status_code == 200
    assert client.patch(url, json.dumps({"description": "changed"}),
                        content_type="application/json").status_code == 200
    assert client.delete(url).status_code == 204


def test_external_commenter_is_not_a_member_and_cannot_read_its_attachment(client, entity):
    project = f.ProjectFactory(is_private=False, anon_permissions=[],
                               public_permissions=[entity.comment_perm])
    obj = entity.factory(project=project)
    list_url = reverse(entity.list_url_name)

    client.login(f.UserFactory())
    payload = create_payload(entity, obj)
    payload["from_comment"] = True
    response = client.post(list_url, payload)
    assert response.status_code == 201

    # Intended: IsAttachmentOwnerPerm requires an active Membership on the
    # project, so a non-member owner can no longer read its own attachment.
    own_url = reverse(entity.url_name, kwargs={"pk": response.data["id"]})
    assert client.get(own_url).status_code == 403

    other_attachment = entity.attachment_factory(project=project, content_object=obj)
    assert client.get(detail_url(entity, other_attachment)).status_code == 403


def test_modify_member_manages_attachments(client, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    member = add_member(project, [entity.view_perm, entity.modify_perm])
    attachment = entity.attachment_factory(project=project, content_object=obj, owner=member)
    url = detail_url(entity, attachment)
    list_url = reverse(entity.list_url_name)

    client.login(member)
    assert client.get(url).status_code == 200

    response = client.get(list_url)
    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [attachment.pk]

    assert client.post(list_url, create_payload(entity, obj)).status_code == 201
    assert client.patch(url, json.dumps({"description": "changed"}),
                        content_type="application/json").status_code == 200
    assert client.delete(url).status_code == 204


def test_bulk_update_order_requires_modify_permission(client, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    expelled = f.UserFactory()
    membership = f.create_membership(project=project, user=expelled,
                                     role=f.RoleFactory(project=project,
                                                        permissions=[entity.modify_perm]))
    attachment = entity.attachment_factory(project=project, content_object=obj, owner=expelled)

    data = {"object_id": obj.pk, "after_attachment_id": None,
            "bulk_attachments": [attachment.pk]}

    client.login(expelled)
    assert client.json.post(reverse(entity.bulk_url_name), json.dumps(data)).status_code == 200

    membership.delete()

    response = client.json.post(reverse(entity.bulk_url_name), json.dumps(data))
    assert response.status_code == 403


def test_member_with_view_permission_reads_other_user_attachment(client, entity):
    project = build_private_project()
    obj = entity.factory(project=project)
    attachment = entity.attachment_factory(project=project, content_object=obj)
    member = add_member(project, [entity.view_perm])

    assert attachment.owner != member
    client.login(member)
    assert client.get(detail_url(entity, attachment)).status_code == 200


def test_attachment_is_not_reachable_through_another_type_endpoint(client):
    project = build_private_project()
    user_story = f.UserStoryFactory(project=project)
    attachment = f.UserStoryAttachmentFactory(project=project, content_object=user_story)
    member = add_member(project, ["view_epics"])

    client.login(member)
    epic_url = reverse("epic-attachments-detail", kwargs={"pk": attachment.pk})
    userstory_url = reverse("userstory-attachments-detail", kwargs={"pk": attachment.pk})
    assert client.get(epic_url).status_code == 404
    assert client.get(userstory_url).status_code == 403
