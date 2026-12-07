#!/usr/bin/env python3
"""Fallback route order: rebuild a crew's Anytime visits, then verify, then delete the old ones.

Source: scripts/jobber-api.py, the reorder-route command (added for the night-before route build).

The map worker's /api/place path is the one that runs on Submit (see place-route-order.js).
This command is the fallback when a visit cannot be edited in place. It is a dry run
unless the caller passes both confirm flags. Visits that already show field work are
never deleted. They are reported as needing a manual drag.

Sanitized for publication. Omitted from this copy:
  the relay host, bearer-token lookup, token file paths,
  the company Jobber client id, shop property ids, shop street addresses,
  account-email lookup, crew-name search, and service-street logging.
  The private CLI resolves a crew name and prints the service street for the operator.
  This copy accepts crew member ids and labels a stop by job number only.

Sample only. gql() and find_job() are stubs, so this file cannot call Jobber.
"""

import json
import os
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = "America/Denver"
BACKUP_ROOT = os.environ.get("VISIT_BACKUP_DIR", "./visit-backups")

# The private query also reads property.address.street for the operator log.
# This copy does not request the street.
VISIT_FULL = """id title isDefaultTitle instructions allDay startAt endAt duration overrideOrder routingOrder
  teamReminderOffset clientConfirmed incompleteJobFormsCount isComplete completedAt createdAt
  visitStatus(timezone: "%s") arrivalWindow { id } invoice { id }
  assignedUsers(first: 10) { nodes { id } }
  lineItems(first: 20) { nodes { id name description quantity unitPrice totalPrice } }
  timeSheetEntries(first: 5) { nodes { id startAt endAt } }
  job { id jobNumber title jobStatus instructions defaultVisitTitle
        visitChecklistRules { id checklist { id } }
        property { id }
        customFields { ... on CustomFieldText { label valueText } ... on CustomFieldDropdown { label valueDropdown }
                       ... on CustomFieldNumeric { label valueNumeric } ... on CustomFieldTrueFalse { label valueTrueFalse } }
        noteAttachments(first: 20) { nodes { id fileName createdAt } }
        notes(first: 20) { nodes { __typename ... on JobNote { id message createdAt } ... on ClientNote { id createdAt } } } }""" % TZ

VISIT_CREATE_Q = """mutation($jobId: EncodedId!, $input: VisitCreateInput!) { visitCreate(jobId: $jobId, input: $input) {
  createdVisits { id title allDay startAt overrideOrder } userErrors { message path } } }"""
VISIT_DELETE_Q = "mutation($ids: [EncodedId!]!) { visitDelete(visitIds: $ids) { visits { id } userErrors { message path } } }"


def gql(query, variables=None, write=False, allow_delete=False, version=None, quiet_cost=False):
    """Stand-in. The private CLI posts the query to the route-map relay.

    The bearer token is read from the environment there and is never printed.
    """
    raise RuntimeError("relay transport is not included in this excerpt")


def find_job(num, with_visits=True, visits_first=20):
    """Stand-in. The private CLI loads the job by exact job number."""
    raise RuntimeError("job lookup is not included in this excerpt")


def looks_like_id(s):
    return not re.fullmatch(r"\d+", str(s))


def _local_date(iso):
    if not iso:
        return None
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ZoneInfo(TZ)).date().isoformat()


def _today():
    return datetime.now(ZoneInfo(TZ)).date().isoformat()


def get_visit_full(visit_id):
    d = gql("query($id: EncodedId!) { visit(id: $id) { %s } }" % VISIT_FULL, {"id": visit_id}, quiet_cost=True)
    return d.get("visit")


def visit_exists(visit_id):
    """The private function posts to the relay and treats 'Visit not found' as False.

    This excerpt uses the same gql() stub as the other reads.
    """
    d = gql("query($id: EncodedId!) { visit(id: $id) { id } }", {"id": visit_id}, quiet_cost=True)
    return bool((d or {}).get("visit"))


def _uids(v):
    return sorted(u["id"] for u in ((v.get("assignedUsers") or {}).get("nodes") or []))


def resolve_users(spec):
    """Crew member ids only.

    The private CLI also matches a crew name. That lookup requests account
    email, so it is not included here.
    """
    out = []
    for part in [p.strip() for p in spec.split(",") if p.strip()]:
        if looks_like_id(part) and len(part) > 12 and " " not in part:
            out.append(part)
            continue
        sys.exit("this excerpt accepts crew member ids only")
    return out


def visit_blockers(v, date, allow_today=False):
    """Reasons this visit must NOT be deleted and recreated. An empty list means it is clean."""
    r = []
    if v.get("isComplete") or v.get("completedAt"):
        r.append("completed")
    st = v.get("visitStatus")
    if st not in ("UPCOMING",) and not (allow_today and st == "TODAY"):
        r.append("status %s" % st)
    if (v.get("timeSheetEntries") or {}).get("nodes"):
        r.append("has clock-in/time entries")
    if v.get("invoice"):
        r.append("invoiced")
    if (v.get("job") or {}).get("jobStatus") in ("archived", "requires_invoicing"):
        r.append("job %s" % v["job"]["jobStatus"])
    created = v.get("createdAt") or ""
    j = v.get("job") or {}
    att = [a for a in ((j.get("noteAttachments") or {}).get("nodes") or []) if (a.get("createdAt") or "") >= created]
    if att:
        r.append("job has %d photo/attachment(s) added since the visit was created" % len(att))
    day_start = "%sT07:00:00Z" % date
    late_notes = [
        n for n in ((j.get("notes") or {}).get("nodes") or [])
        if (n.get("createdAt") or "") >= min(day_start, "9999") and (n.get("createdAt") or "") >= created
    ]
    if late_notes:
        r.append("job has note(s) added on/after the visit day")
    if j.get("visitChecklistRules") and (v.get("incompleteJobFormsCount") or 0) == 0:
        r.append("form rule on job but no open form on visit (form may be filled)")
    if v.get("arrivalWindow"):
        r.append("has arrival window")
    if v.get("clientConfirmed"):
        r.append("client confirmed")
    return r


def save_backup(v, reason):
    now = datetime.now(ZoneInfo(TZ))
    d = os.path.join(BACKUP_ROOT, now.date().isoformat())
    os.makedirs(d, exist_ok=True)
    fn = os.path.join(d, "%s-%s.json" % (now.strftime("%H%M%S"), re.sub(r"[^A-Za-z0-9]", "", v["id"])[-10:]))
    with open(fn, "w") as f:
        json.dump({"savedAt": now.isoformat(), "reason": reason, "visit": v}, f, indent=2)
    return fn


def build_visit_create(src, date, user_ids, order, notify=False):
    """Anytime visit on `date`. notifyTeam stays false unless the caller forces it."""
    attrs = {
        "instructions": src.get("instructions") or "",
        "overrideOrder": order,
        "schedule": {
            "startAt": {"date": date, "timezone": TZ},
            "notifyTeam": bool(notify),
            "teamMemberIdsToAssign": list(user_ids),
        },
    }
    if src.get("teamReminderOffset") is not None:
        attrs["schedule"]["teamReminderOffset"] = src["teamReminderOffset"]
    if not src.get("isDefaultTitle", True) and src.get("title"):
        attrs["title"] = src["title"]
    return attrs


def compare_visit(old, new, date, user_ids, order):
    """Field-by-field check of the replacement visit. Returns a list of mismatches."""
    m = []

    def chk(name, a, b):
        if a != b:
            m.append("%s: expected %r, got %r" % (name, a, b))

    chk("job", old["job"]["id"], (new.get("job") or {}).get("id"))
    chk("title", old.get("title"), new.get("title"))
    chk("instructions", old.get("instructions") or "", new.get("instructions") or "")
    chk("anytime(allDay)", True, new.get("allDay"))
    chk("date", date, _local_date(new.get("startAt")))
    chk("assignees", sorted(user_ids), _uids(new))
    chk("overrideOrder", order, new.get("overrideOrder"))
    chk(
        "lineItems",
        sorted((li["id"], li["quantity"], li["unitPrice"]) for li in old["lineItems"]["nodes"]),
        sorted((li["id"], li["quantity"], li["unitPrice"]) for li in new["lineItems"]["nodes"]),
    )
    if (new.get("incompleteJobFormsCount") or 0) < (old.get("incompleteJobFormsCount") or 0):
        m.append("forms: old visit had %s open form(s), new has %s" % (old.get("incompleteJobFormsCount"), new.get("incompleteJobFormsCount")))
    chk("teamReminderOffset", old.get("teamReminderOffset"), new.get("teamReminderOffset"))
    chk("isComplete", False, new.get("isComplete"))
    chk("job custom fields", old["job"].get("customFields"), (new.get("job") or {}).get("customFields"))
    chk("job instructions", old["job"].get("instructions"), (new.get("job") or {}).get("instructions"))
    return m


def resolve_route_item(item, date):
    """A job number or a visit id -> (visit_id, label) for the open visit on date."""
    if looks_like_id(item):
        return item, item
    j = find_job(item, visits_first=10)
    hits = [v for v in j["visits"]["nodes"] if not v["isComplete"] and _local_date(v.get("startAt")) == date]
    if len(hits) != 1:
        sys.exit("#%s: %d open visits on %s (pass the visit id instead)" % (item, len(hits), date))
    return hits[0]["id"], "#%s" % item


def find_cover_sheet(date, user_ids):
    d = gql(
        '{ requests(searchTerm: "cover sheet", first: 40) { nodes { id title assessment { id startAt allDay overrideOrder isComplete assignedUsers(first: 10) { nodes { id } } } } } }',
        quiet_cost=True,
    )
    out = []
    for r in (d.get("requests") or {}).get("nodes") or []:
        a = r.get("assessment") or {}
        if a and _local_date(a.get("startAt")) == date and set(_uids(a)) & set(user_ids):
            out.append(a)
    return out


def job_label(v):
    """Job number only. The private tool also logs the service street."""
    return "#%s" % v["job"]["jobNumber"]


def reorder_route(date, users_spec, order, start=1, yes=False, allow_delete=False, allow_today=False, no_cover_sheet=False, version=None):
    """Rebuild one crew's Anytime visits for one day, in `order` (comma-separated job numbers)."""
    if date < _today() or (date == _today() and not allow_today):
        sys.exit("refusing: %s is not a future day (routes are built the night before)" % date)
    users = resolve_users(users_spec) if users_spec else []
    if not users:
        sys.exit("give crew member ids")
    items = [x.strip() for x in order.split(",") if x.strip()]
    if yes and not allow_delete:
        sys.exit("reorder-route with confirm deletes the old visits: pass the delete flag too, and only with the owner's OK")
    plan = []
    for i, it in enumerate(items):
        vid, label = resolve_route_item(it, date)
        v = get_visit_full(vid)
        if not v:
            sys.exit("%s: visit %s not found" % (label, vid))
        label = job_label(v)
        target = start + i
        row = {"pos": i + 1, "label": label, "visit": vid, "target": target, "old": v}
        if _local_date(v.get("startAt")) != date:
            row["action"] = "SKIP (visit is on %s, not %s: reschedule first)" % (_local_date(v.get("startAt")), date)
        elif not v.get("allDay"):
            row["action"] = "SKIP (timed visit keeps its time; Jobber orders it by time)"
        else:
            b = visit_blockers(v, date, allow_today)
            if b:
                row["action"] = "NEEDS MANUAL DRAG (%s)" % "; ".join(b)
            elif v.get("overrideOrder") == target and _uids(v) == sorted(users):
                row["action"] = "OK (already order %s, crew set)" % target
            else:
                row["action"] = "REBUILD"
        plan.append(row)
    cov = find_cover_sheet(date, users) if not no_cover_sheet else []
    last = start + len(items) - 1
    if no_cover_sheet:
        cov_note = "cover sheet: not checked"
    elif not cov:
        cov_note = "cover sheet: NONE for this crew on %s (create one, then drag it last)" % date
    else:
        c = cov[0]
        oo = c.get("overrideOrder")
        cov_note = "cover sheet order=%s" % oo
        if oo is None or oo <= last:
            cov_note += "  -> NOT after the last visit (order %s): drag the cover sheet last" % last
    print("route %s  (overrideOrder %s..%s)" % (date, start, last))
    for r in plan:
        print("  %d. %-16s now order=%-5s -> %-4s  %s" % (r["pos"], r["label"], r["old"].get("overrideOrder"), r["target"], r["action"]))
    print("  " + cov_note)
    todo = [r for r in plan if r["action"] == "REBUILD"]
    if not yes:
        for r in todo:
            print("DRY RUN visitCreate", json.dumps(build_visit_create(r["old"], date, users, r["target"])))
        print("DRY RUN: %d to rebuild, %d manual drag/skip." % (len(todo), len(plan) - len(todo) - sum(1 for r in plan if r["action"].startswith("OK"))))
        return
    results = []
    for r in todo:
        old = r["old"]
        bk = save_backup(old, "reorder-route %s pos %d" % (date, r["pos"]))
        attrs = build_visit_create(old, date, users, r["target"])
        d = gql(VISIT_CREATE_Q, {"jobId": old["job"]["id"], "input": {"visits": [attrs]}}, write=True, version=version)
        p = d.get("visitCreate") or {}
        if p.get("userErrors"):
            sys.exit("STOP at %s: visitCreate rejected: %s (old visit untouched; backup %s)" % (r["label"], p["userErrors"], bk))
        new_id = p["createdVisits"][0]["id"]
        new = get_visit_full(new_id)
        mm = compare_visit(old, new, date, users, r["target"])
        if mm:
            sys.exit("STOP at %s: new visit does not match the old one: %s. Old visit NOT deleted (both exist now). Backup %s" % (r["label"], " | ".join(mm), bk))
        d = gql(VISIT_DELETE_Q, {"ids": [old["id"]]}, write=True, allow_delete=True, version=version)
        p = d.get("visitDelete") or {}
        if p.get("userErrors"):
            sys.exit("STOP at %s: new visit is OK but delete of the old one was rejected (both exist now). Backup %s" % (r["label"], bk))
        if visit_exists(old["id"]):
            sys.exit("STOP at %s: old visit still present after delete. Backup %s" % (r["label"], bk))
        results.append({"label": r["label"], "order": r["target"], "forms": new.get("incompleteJobFormsCount"), "backup": bk})
        print("  rebuilt %s order %s forms %s" % (r["label"], r["target"], new.get("incompleteJobFormsCount")))
    return {
        "date": date,
        "rebuilt": results,
        "manual": [{"label": r["label"], "why": r["action"]} for r in plan if r["action"] != "REBUILD" and not r["action"].startswith("OK")],
        "coverSheet": cov_note,
    }


if __name__ == "__main__":
    print("sample only: reorder-route logic, no relay client")
