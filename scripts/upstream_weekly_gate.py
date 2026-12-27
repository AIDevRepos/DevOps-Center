"""Guard the existing weekly source sync; use only same-controller Actions receipts."""
import datetime as dt
import json
import os
import urllib.parse
import urllib.request

UTC = dt.timezone.utc
REPO = "AIDevRepos/DevOps-Center"
WORKFLOW_ID = 436914450
RUNNER_CONTROL_ID = 436914445
WEEKLY_CRON = "0 9 * * SUN"
MONTHLY_CRON = "17 1 1 * *"
WEEKLY_TITLES = {
    "schedule": "upstream-sync/weekly-scheduled",
    "workflow_run": "upstream-sync/weekly-watchdog",
    "push": "upstream-sync/weekly-repair",
}
LEGACY_TITLE = "Organization upstream synchronization"
SOURCE_STEP = "Synchronize configured targets"
GRACE = dt.timedelta(minutes=10)
CATCHUP_WINDOW = dt.timedelta(hours=48)
MAX_SOURCE_ATTEMPTS = 2


def parse(value):
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Actions receipt missing timezone")
    return parsed.astimezone(UTC)


def latest_due(now):
    now = now.astimezone(UTC)
    sunday = now.date() - dt.timedelta(days=(now.weekday()+1) % 7)
    due = dt.datetime.combine(sunday, dt.time(9), UTC)
    if now < due:
        due -= dt.timedelta(days=7)
    return due


def classify(event, payload):
    if event == "workflow_dispatch":
        return "manual"
    if event == "schedule":
        cron = payload.get("schedule")
        if cron == WEEKLY_CRON:
            return "weekly"
        if cron == MONTHLY_CRON:
            return "monthly"
        raise ValueError("Unknown controller cron")
    if event == "push":
        if payload.get("ref") != "refs/heads/main":
            return "ignored"
        return "catchup"
    if event == "workflow_run":
        trigger = payload.get("workflow_run") or {}
        repository = trigger.get("head_repository") or {}
        if (trigger.get("workflow_id") != RUNNER_CONTROL_ID
                or trigger.get("event") != "schedule"
                or trigger.get("head_branch") != "main"
                or repository.get("full_name", "").lower() != REPO.lower()):
            return "ignored"
        return "catchup"
    raise ValueError("Unexpected controller event")


def eligible_previous(run, current, due):
    if run.get("workflow_id") != WORKFLOW_ID or run.get("head_branch") != "main":
        return False
    created = parse(run["created_at"])
    if not due <= created < due + dt.timedelta(days=7):
        return False
    if (created, int(run["id"])) > (parse(current["created_at"]), int(current["id"])):
        return False
    event = run.get("event")
    title = run.get("display_title")
    # Preserve the original weekly route's receipts during migration; a legacy
    # scheduled receipt in this period is treated conservatively as automatic.
    return (event == "schedule" and title == LEGACY_TITLE) or (
        event in WEEKLY_TITLES and title == WEEKLY_TITLES[event])


def source_evidence(jobs, is_current=False):
    success, attempts, in_progress = False, 0, False
    seen = set()
    for job in jobs:
        for step in job.get("steps") or []:
            if step.get("name") != SOURCE_STEP:
                continue
            key = (job["id"], step.get("number"))
            if key in seen:
                continue
            seen.add(key)
            conclusion = step.get("conclusion")
            if step.get("status") == "completed" and conclusion not in (None, "skipped"):
                attempts += 1
                success = success or conclusion == "success"
            elif not is_current and step.get("status") == "in_progress":
                in_progress = True
    return success, attempts, in_progress


def decide(event, payload, current=None, list_runs=None, list_jobs=None):
    kind = classify(event, payload)
    # Manual and monthly behavior remains independent and unmodified.
    if kind in ("manual", "monthly"):
        return True, False, kind
    if kind == "ignored":
        return False, False, "ignored_trigger"
    if not current or current.get("workflow_id") != WORKFLOW_ID or current.get("head_branch") != "main" or current.get("event") != event:
        raise ValueError("Controller run identity mismatch")
    now = parse(current["created_at"])
    due = latest_due(now)
    if kind == "catchup" and not due + GRACE <= now < due + CATCHUP_WINDOW:
        return False, False, "outside_catchup_window"
    # Both preferred schedule and catch-up use the same controller concurrency.
    # Check actual source-step completion; overall downstream status does not
    # determine whether a second source application/weekly cleanup is needed.
    attempts = 0
    rows = sorted(list_runs(due), key=lambda row:(parse(row["created_at"]), int(row["id"])))
    for row in rows:
        if not eligible_previous(row, current, due):
            continue
        own = int(row["id"]) == int(current["id"])
        if own and int(current.get("run_attempt", 1)) == 1:
            continue
        if not own and row.get("status") in ("queued", "waiting", "pending", "requested"):
            continue
        succeeded, n, running = source_evidence(list_jobs(int(row["id"])), own)
        if succeeded:
            return False, False, "weekly_source_already_succeeded"
        if running:
            return False, False, "weekly_source_running"
        attempts += n
    if attempts >= MAX_SOURCE_ATTEMPTS:
        return False, False, "weekly_source_attempt_limit"
    return True, True, "weekly_due"


class Actions:
    def __init__(self, token):
        if not token:
            raise ValueError("Actions read token missing")
        self.token = token
        self.root = f"https://api.github.com/repos/{REPO}/actions/"

    def get(self, path, params=None):
        url = self.root+path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "upstream-weekly-gate",
        })
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.load(res)

    def pages(self, path, key, params):
        rows = []
        for page in range(1, 11):
            data = self.get(path, dict(params, per_page=100, page=page))
            current = data[key]
            if not isinstance(current, list):
                raise ValueError("Invalid Actions receipt")
            rows.extend(current)
            if len(rows) >= int(data["total_count"]):
                return rows
            if not current:
                raise ValueError("Incomplete Actions receipt paging")
        raise ValueError("Actions receipt paging limit exceeded")

    def list_runs(self, due):
        return self.pages(f"workflows/{WORKFLOW_ID}/runs","workflow_runs",
                          {"branch":"main", "created":">="+due.isoformat().replace("+00:00","Z")})

    def list_jobs(self, run_id):
        return self.pages(f"runs/{run_id}/jobs","jobs",{"filter":"all"})


def main():
    if os.environ.get("GITHUB_REPOSITORY", "").lower() != REPO.lower() or os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("Only the controller on main may execute")
    event = os.environ["GITHUB_EVENT_NAME"]
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        payload = json.load(f)
    kind = classify(event,payload)
    if kind in ("weekly","catchup"):
        api = Actions(os.environ.get("GH_ACTIONS_READ_TOKEN"))
        current = api.get("runs/"+str(int(os.environ["GITHUB_RUN_ID"])))
        allowed, weekly, reason = decide(event,payload,current,api.list_runs,api.list_jobs)
    else:
        allowed, weekly, reason = decide(event,payload)
    # No private repository identity or token is printed; the gate concerns only
    # this public controller's run receipts.
    print(f"WEEKLY_GATE allowed={str(allowed).lower()} weekly={str(weekly).lower()} reason={reason}")
    with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf-8") as out:
        out.write(f"allowed={str(allowed).lower()}\nweekly={str(weekly).lower()}\nreason={reason}\n")


if __name__ == "__main__":
    main()
