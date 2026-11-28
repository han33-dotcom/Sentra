import unittest
from scripts.team_workflow.sync_project import synchronize


class FixtureClient:
    def __init__(self):
        self.status = "Not started"
        self.closed = False
        self.head_reads = 0
        self.changes = False
        self.writes = []
        self.project_owner = "han33-dotcom"
        self.pulls = [{"number": 2, "state": "open", "draft": False, "merged_at": None, "user": {"login": "han33-dotcom"}, "base": {"ref": "main"}, "body": "Project: TechScout\nTask URL: https://github.com/han33-dotcom/TechScout/issues/6\n"}]
    def project(self, project_id):
        return {"owner": self.project_owner, "status_field": "field", "repositories": ["han33-dotcom/TechScout"], "options": {s:s for s in ["Not started", "In progress", "In review", "Changes requested", "Implemented", "Blocked", "Done"]}}
    def list_pulls(self):
        self.head_reads += 1
        return self.pulls
    def reviews(self, number):
        return [{"id": 1, "state": "CHANGES_REQUESTED", "user": {"login": "MohamadNasrallah", "type": "User"}}] if self.changes else []
    def issue(self, number):
        return {"number": number, "node_id": "issue", "html_url": "https://github.com/han33-dotcom/TechScout/issues/6", "state": "closed" if self.closed else "open"}
    def item(self, issue_id, project_id):
        return {"id": "item", "status": self.status}
    def add_item(self, project_id, issue_id):
        self.writes.append("add")
        return "item"
    def set_status(self, project_id, item_id, field, option):
        self.writes.append(option)
        self.status = option


class SyncTests(unittest.TestCase):
    def test_abandoned_pr_and_replacement_reconcile_without_errors_or_duplicates(self):
        for state, merged_at, expected in [
            ("open", None, "In review"),
            ("closed", "2026-10-15", "Implemented"),
        ]:
            with self.subTest(state=state):
                client = FixtureClient()
                replacement = dict(client.pulls[0], state=state, merged_at=merged_at)
                abandoned = dict(client.pulls[0], number=1, state="closed")
                client.pulls = [abandoned, replacement]
                preview = synchronize("han33-dotcom/TechScout", "project", client)
                self.assertEqual(preview[0]["status"], expected)
                self.assertEqual(preview[0]["errors"], [])
                self.assertEqual(client.writes, [])
                result = synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
                self.assertEqual(result[0]["errors"], [])
                synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
                self.assertEqual(client.writes, [expected])
                self.assertFalse(client.closed)

    def test_dry_run_does_not_write_and_reports_planned_status(self):
        client = FixtureClient()
        output = synchronize("han33-dotcom/TechScout", "project", client, dry_run=True)
        self.assertEqual(output[0]["status"], "In review")
        self.assertEqual(client.writes, [])

    def test_duplicate_events_write_only_changed_values(self):
        client = FixtureClient()
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.writes, ["In review"])
        self.assertGreaterEqual(client.head_reads, 3)

    def test_manual_done_blocked_and_closed_issue_never_write(self):
        for status in ["Done", "Blocked"]:
            client = FixtureClient(); client.status = status
            synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
            self.assertEqual(client.writes, [])
        client = FixtureClient(); client.closed = True
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.writes, [])

    def test_changes_requested_and_merging_do_not_close_issue(self):
        client = FixtureClient(); client.changes = True
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.status, "Changes requested")
        client.changes = False; client.pulls[0].update(state="closed", merged_at="2026-10-14")
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.status, "Implemented")
        self.assertFalse(client.closed)

    def test_wrong_project_owner_and_wrong_repo_link_fail_closed(self):
        client = FixtureClient(); client.project_owner = "other"
        with self.assertRaises(ValueError):
            synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.writes, [])
        client = FixtureClient(); client.pulls[0]["body"] = "Task URL: https://github.com/han33-dotcom/Sentra/issues/6"
        self.assertEqual(synchronize("han33-dotcom/TechScout", "project", client, dry_run=False), [])
        self.assertEqual(client.writes, [])

    def test_manual_change_during_reconciliation_is_preserved(self):
        client = FixtureClient()
        original = client.list_pulls
        def changed():
            pulls = original()
            if client.head_reads >= 2:
                client.status = "Done"
            return pulls
        client.list_pulls = changed
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.writes, [])

    def test_bot_and_author_review_are_not_human_change_requests(self):
        client = FixtureClient()
        client.reviews = lambda n: [{"id": 1, "state": "CHANGES_REQUESTED", "user": {"login": "han33-dotcom", "type": "User"}}, {"id": 2, "state": "CHANGES_REQUESTED", "user": {"login": "bot[bot]", "type": "Bot"}}]
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.status, "In review")

    def test_same_owner_project_linked_to_other_repo_is_rejected(self):
        client = FixtureClient()
        original = client.project
        def foreign(project_id):
            config = original(project_id)
            config["repositories"] = ["han33-dotcom/Sentra"]
            return config
        client.project = foreign
        with self.assertRaises(ValueError):
            synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.writes, [])

    def test_comment_review_does_not_clear_outstanding_changes_request(self):
        client = FixtureClient()
        user = {"login": "MohamadNasrallah", "type": "User"}
        client.reviews = lambda n: [{"id": 1, "state": "CHANGES_REQUESTED", "user": user}, {"id": 2, "state": "COMMENTED", "user": user}]
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.status, "Changes requested")

    def test_unconfigured_pr_author_cannot_change_task_status(self):
        client = FixtureClient()
        client.pulls[0]["user"]["login"] = "outside-contributor"
        self.assertEqual(synchronize("han33-dotcom/TechScout", "project", client, dry_run=False), [])
        self.assertEqual(client.writes, [])


class BoardItemTests(unittest.TestCase):
    def two_task_client(self, first_item):
        client = FixtureClient()
        second = dict(client.pulls[0], number=3, body="Project: TechScout\nTask URL: https://github.com/han33-dotcom/TechScout/issues/7\n")
        client.pulls = [client.pulls[0], second]
        client.issue = lambda n: {"number": n, "node_id": f"issue-{n}", "state": "open",
                                  "html_url": f"https://github.com/han33-dotcom/TechScout/issues/{n}"}
        items = {"issue-6": first_item, "issue-7": {"id": "item-7", "status": "Not started"}}
        def item(issue_id, project_id):
            value = items[issue_id]
            if isinstance(value, Exception):
                raise value
            return value
        client.item = item
        return client

    def test_archived_item_is_left_alone_and_other_tasks_still_move(self):
        client = self.two_task_client({"id": "item-6", "status": None, "archived": True})
        result = {r["issue"]: r for r in synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)}
        self.assertEqual((result[6]["current"], result[6]["status"], result[6]["errors"]), ("Archived", None, []))
        self.assertEqual(result[7]["status"], "In review")
        self.assertEqual(client.writes, ["In review"])

    def test_ambiguous_item_reports_an_error_for_that_task_only(self):
        client = self.two_task_client(ValueError("Project item is ambiguous or incomplete; preserve it."))
        result = {r["issue"]: r for r in synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)}
        self.assertEqual(result[6]["errors"], ["Project item is ambiguous or incomplete; preserve it."])
        self.assertEqual(result[7]["status"], "In review")
        self.assertEqual(client.writes, ["In review"])


class ClientItemTests(unittest.TestCase):
    def test_archived_item_is_marked_not_raised(self):
        from scripts.team_workflow.github_client import GitHubClient
        node = {"node": {"projectItems": {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"id": "item", "isArchived": True, "project": {"id": "project"},
             "fieldValues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}]}}}
        client = GitHubClient("han33-dotcom/Sentra", "t", "t", transport=lambda *a, **k: {"data": node})
        self.assertEqual(client.item("issue", "project"), {"id": "item", "status": None, "archived": True})
        node["node"]["projectItems"]["nodes"].append(dict(node["node"]["projectItems"]["nodes"][0], isArchived=False))
        with self.assertRaises(ValueError):
            client.item("issue", "project")


class AssignmentTests(unittest.TestCase):
    def client(self, assignees=(), state="open", pulls=None):
        client = FixtureClient()
        client.assigned = []
        client.add_assignees = lambda number, logins: client.assigned.append((number, list(logins)))
        client.issue = lambda n: {"number": n, "node_id": f"issue-{n}", "state": state, "assignees": list(assignees),
                                  "html_url": f"https://github.com/han33-dotcom/TechScout/issues/{n}"}
        if pulls is not None:
            client.pulls = pulls
        return client

    def pull(self, number, author="han33-dotcom", state="open", draft=True, merged_at=None, tasks=(6,)):
        body = "Project: TechScout\nTask URL: https://github.com/han33-dotcom/TechScout/issues/%d\n" % tasks[0]
        body += "".join("Additional Task URL: https://github.com/han33-dotcom/TechScout/issues/%d\n" % t for t in tasks[1:])
        return {"number": number, "state": state, "draft": draft, "merged_at": merged_at,
                "user": {"login": author}, "base": {"ref": "main"}, "body": body}

    def test_draft_pr_assigns_its_author_and_sets_in_progress(self):
        client = self.client(pulls=[self.pull(5)])
        result = synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.assigned, [(6, ["han33-dotcom"])])
        self.assertEqual((result[0]["assign"], result[0]["status"]), ("han33-dotcom", "In progress"))

    def test_dry_run_reports_but_does_not_assign(self):
        client = self.client(pulls=[self.pull(5)])
        result = synchronize("han33-dotcom/TechScout", "project", client, dry_run=True)
        self.assertEqual((client.assigned, result[0]["assign"]), ([], "han33-dotcom"))

    def test_existing_assignee_is_kept(self):
        client = self.client(assignees=[{"login": "MohamadNasrallah"}], pulls=[self.pull(5)])
        result = synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.assigned, [])
        self.assertNotIn("assign", result[0])

    def test_closed_task_is_not_assigned(self):
        client = self.client(state="closed", pulls=[self.pull(5, state="closed", draft=False, merged_at="2026-11-28")])
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.assigned, [])

    def test_multi_task_pr_assigns_every_declared_task(self):
        # Multi-task declarations are a Sentra feature; integration branch is develop.
        body = ("Project: Sentra\nTask URL: https://github.com/han33-dotcom/Sentra/issues/6\n"
                "Additional Task URL: https://github.com/han33-dotcom/Sentra/issues/7\n")
        pull = dict(self.pull(5), base={"ref": "develop"}, body=body)
        client = self.client(pulls=[pull])
        client.issue = lambda n: {"number": n, "node_id": f"issue-{n}", "state": "open", "assignees": [],
                                  "html_url": f"https://github.com/han33-dotcom/Sentra/issues/{n}"}
        original = client.project
        client.project = lambda pid: dict(original(pid), repositories=["han33-dotcom/Sentra"])
        synchronize("han33-dotcom/Sentra", "project", client, dry_run=False)
        self.assertEqual(sorted(client.assigned), [(6, ["han33-dotcom"]), (7, ["han33-dotcom"])])

    def test_first_live_pr_wins_and_abandoned_prs_do_not_count(self):
        pulls = [self.pull(3, author="Ahmad860187", state="closed", draft=False),  # abandoned
                 self.pull(5, author="MohamadNasrallah"), self.pull(8)]
        client = self.client(pulls=pulls)
        synchronize("han33-dotcom/TechScout", "project", client, dry_run=False)
        self.assertEqual(client.assigned, [(6, ["MohamadNasrallah"])])

    def test_outside_author_is_never_assigned(self):
        client = self.client(pulls=[self.pull(5, author="outside-contributor")])
        self.assertEqual(synchronize("han33-dotcom/TechScout", "project", client, dry_run=False), [])
        self.assertEqual(client.assigned, [])
