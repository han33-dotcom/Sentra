"""Trusted metadata-only GitHub Projects reconciliation."""
import json
import os
import sys

from .lifecycle import plan_status
from .policy import PROJECTS, APPROVERS, declared_tasks, verified_task
from .acceptance import accepted_issue

STATUSES = {"Not started", "In progress", "In review", "Changes requested", "Implemented", "Blocked", "Done"}


def task_pulls(repo, client):
    grouped = {}
    integration = PROJECTS[repo][2]
    for pull in client.list_pulls():
        if repo == "han33-dotcom/Sentra" and pull.get("head", {}).get("ref") == "codex/release-sync":
            continue
        if (pull["base"]["ref"] != integration
                or pull["user"]["login"] not in APPROVERS[repo]):
            continue
        try:
            numbers = declared_tasks(pull.get("body") or "", repo)
        except ValueError:
            if repo != "han33-dotcom/Sentra":
                continue  # Preserve legacy behavior in the other repository.
            raise
        if not numbers:
            continue
        latest = {}
        if pull["state"] == "open" and repo != "han33-dotcom/Sentra":
            for review in sorted(client.reviews(pull["number"]), key=lambda r:r["id"]):
                user = review.get("user") or {}
                actor = user.get("login")
                if (actor in APPROVERS[repo] and actor != pull["user"]["login"]
                        and user.get("type") == "User"
                        and review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}):
                    latest[actor] = review["state"]
        for number in numbers:
            grouped.setdefault(number, []).append({"author": pull["user"]["login"],
                "state": pull["state"], "draft": pull.get("draft", False),
                "merged": bool(pull.get("merged_at")), "changes_requested": "CHANGES_REQUESTED" in latest.values(),
                "number": pull["number"], "merge_commit_sha": pull.get("merge_commit_sha")})
    return grouped


def starter(issue, pulls):
    """Who started an open, unassigned task: the author of its first live PR.

    Only team PRs reach here (task_pulls filters authors). A manual assignment is never
    replaced, and abandoned (closed, unmerged) PRs do not count as starting the task."""
    if issue.get("state") != "open" or not isinstance(issue.get("assignees"), list) or issue["assignees"]:
        return None  # closed, unknown or already assigned
    live = [p for p in pulls if p["state"] == "open" or p["merged"]]
    return min(live, key=lambda p: p["number"])["author"] if live else None


def synchronize(repo, project_id, client, dry_run=True):
    if repo not in PROJECTS or not project_id:
        raise ValueError("Missing or unsupported project configuration.")
    config = client.project(project_id)
    if (config["owner"].lower() != repo.split("/")[0].lower()
            or [r.lower() for r in config["repositories"]] != [repo.lower()]
            or not STATUSES.issubset(config["options"])):
        raise ValueError("Project owner or Status options do not match the team configuration.")
    output = []
    candidates = task_pulls(repo, client)
    # Verify every issue before the first write, including secondary tasks.
    issues = {number: verified_task(client, repo, number) for number in candidates}
    for number in sorted(candidates):
        # Fresh PR/review state defeats duplicate and out-of-order event payloads.
        pulls = candidates[number] if dry_run else task_pulls(repo, client).get(number, [])
        issue = issues[number] if dry_run else verified_task(client, repo, number)
        try:
            item = client.item(issue["node_id"], project_id)
        except ValueError as error:
            # One unusable board item must not stop every other task from moving.
            output.append({"issue": number, "current": None, "status": None, "errors": [str(error)],
                           "dry_run": dry_run})
            continue
        if item and item.get("archived"):
            output.append({"issue": number, "current": "Archived", "status": None, "errors": [],
                           "dry_run": dry_run})
            continue
        current = item["status"] if item else "Not started"
        if current not in STATUSES:
            raise ValueError("Unknown task Status; preserve it for manual triage.")
        status, errors = plan_status(current, issue["state"] == "closed", pulls)
        if (repo == "han33-dotcom/Sentra" and current not in {"Done", "Blocked"}
                and pulls and not any(p["state"] == "open" for p in pulls)):
            merged = {str(p["number"]): p["merge_commit_sha"] for p in pulls if p["merged"]}
            if merged:
                try:
                    if accepted_issue(issue, client.comments(number), merged, APPROVERS[repo]):
                        status = "Done"
                except ValueError:
                    pass  # Legacy issues without a checklist remain Implemented.
        assignee = starter(issue, pulls)
        if assignee and not dry_run:
            client.add_assignees(number, [assignee])
        result = {"issue": number, "current": current, "status": status, "errors": errors, "dry_run": dry_run}
        if assignee:
            result["assign"] = assignee
        if status and status != current and not dry_run:
            item_id = item["id"] if item else client.add_item(project_id, issue["node_id"])
            client.set_status(project_id, item_id, config["status_field"], config["options"][status])
        output.append(result)
    return output


def main():
    from .github_client import GitHubClient
    client = GitHubClient(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"], os.environ["PROJECTS_TOKEN"])
    result = synchronize(os.environ["GITHUB_REPOSITORY"], os.environ["TEAM_PROJECT_ID"], client,
                         dry_run=os.environ.get("DRY_RUN", "true").lower() != "false")
    print(json.dumps(result, indent=2))
    return 1 if any(r["errors"] for r in result) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Do not expose provider payloads, task bodies or credentials in logs.
        print("Project synchronization failed; check configuration, permissions and API availability.")
        sys.exit(1)
