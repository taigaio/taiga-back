# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2021-present Kaleidos INC

from django.urls import reverse

from taiga.projects.history.choices import HistoryType
from taiga.projects.history.services import make_key_from_model_object

from tests import factories as f
from tests.utils import disconnect_signals, reconnect_signals

import pytest
pytestmark = pytest.mark.django_db


def setup_module(module):
    disconnect_signals()


def teardown_module(module):
    reconnect_signals()


ENTITIES = [
    ("epic", "view_epics", f.EpicFactory, "epic-history-detail"),
    ("userstory", "view_us", f.UserStoryFactory, "userstory-history-detail"),
    ("task", "view_tasks", f.TaskFactory, "task-history-detail"),
    ("issue", "view_issues", f.IssueFactory, "issue-history-detail"),
    ("wiki", "view_wiki_pages", f.WikiPageFactory, "wiki-history-detail"),
]


@pytest.fixture(params=ENTITIES, ids=[entity[0] for entity in ENTITIES])
def entity(request):
    name, perm, factory, url_name = request.param
    return type("Entity", (object,), {"name": name, "perm": perm,
                                      "factory": factory, "url_name": url_name})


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
