"""reconcile.gmp.py against a fake gvmd. gvm-script supplies `gmp` and `args`."""
import io
import json
import os
import re
import runpy
from pathlib import Path
import contextlib
from types import SimpleNamespace

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "..", "files", "reconcile.gmp.py")
MARKER = "managed-by=puppet"


class FakeGvmd:
    """Answers GMP from canned lists and records every write."""

    def __init__(self, config=True, tasks="", schedules="", fail=None, targets="", reports="", feed=""):
        self.config = config
        self.feed = feed
        self.tasks = tasks
        self.reports = reports
        self.targets = targets
        self.schedules = schedules
        self.fail = fail
        self.writes = []

    def send_command(self, xml):
        verb = re.match(r"<(\w+)", xml).group(1)
        if self.fail and verb == self.fail:
            return '<r status="500" status_text="broken"/>'
        reads = {
            "get_tasks": self.tasks,
            "get_reports": self.reports,
            "get_feeds": f"<feed><type>NVT</type><version>{self.feed}</version></feed>",
            "get_targets": self.targets,
            "get_schedules": self.schedules,
            "get_scanners": '<scanner id="s1"><name>OpenVAS Default</name></scanner>',
            "get_configs": '<config id="c1"><name>Full and fast</name></config>' if self.config else "",
            "get_port_lists": '<port_list id="p1"><name>All IANA assigned TCP</name></port_list>',
            "get_roles": '<role id="r1"><name>Observer</name></role>',
        }
        if verb.startswith("get_"):
            return f'<r status="200">{reads.get(verb, "")}</r>'
        self.writes.append(xml)
        return '<r status="201" id="new-id"/>'


def state(tmp_path, schedule="Puppet: weekly Debian", hosts=("192.0.2.1",)):
    doc = {
        "marker": MARKER,
        "purge": False,
        "scanner": "OpenVAS Default",
        "scan_config": "Full and fast",
        "port_list": "All IANA assigned TCP",
        "credentials": [],
        "users": [],
        "schedules": [{"name": schedule, "timezone": "UTC", "icalendar": "X"}] if schedule else [],
        "targets": [{"name": "Puppet: Debian", "hosts": list(hosts), "alive_test": "Consider Alive",
                     "ssh_credential": None, "smb_credential": None, "ssh_port": 22}] if hosts else [],
        "tasks": [{"name": "Puppet: Debian", "target": "Puppet: Debian", "schedule": schedule,
                   "max_hosts": 20, "max_checks": 4, "observers": []}] if hosts else [],
    }
    path = tmp_path / "state.json"
    path.write_text(json.dumps(doc))
    return str(path)


def run(mode, path, gvmd, *extra):
    out = io.StringIO()
    argv = ["reconcile.gmp.py", mode, path, *extra]
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit) as exc:
        runpy.run_path(SCRIPT, init_globals={"gmp": gvmd, "args": SimpleNamespace(argv=argv)})
    return exc.value.code, out.getvalue()


def said(out):
    """What the reconciler printed for a person, without the metric lines the wrapper takes."""
    return "\n".join(line for line in out.splitlines() if not line.startswith("metric: "))


@pytest.mark.parametrize("mode", ["check", "apply"])
def test_feed_not_ready_defers(tmp_path, mode):
    gvmd = FakeGvmd(config=False)
    code, out = run(mode, state(tmp_path), gvmd)
    assert code == 0
    assert "deferred" in out
    assert gvmd.writes == []


def test_feed_not_ready_is_reported_by_plan(tmp_path):
    code, out = run("plan", state(tmp_path), FakeGvmd(config=False))
    assert code == 0
    assert "deferred" in out


def test_real_gvmd_error_fails(tmp_path):
    code, out = run("check", state(tmp_path), FakeGvmd(fail="get_tasks"))
    assert code == 1
    assert "deferred" not in out


def test_no_hosts_refuses(tmp_path):
    gvmd = FakeGvmd()
    code, out = run("apply", state(tmp_path, hosts=()), gvmd)
    assert code == 2
    assert "refusing" in out
    assert gvmd.writes == []


def test_a_single_host_is_enough(tmp_path):
    code, _ = run("apply", state(tmp_path, hosts=("192.0.2.1",)), FakeGvmd())
    assert code == 0


def test_schedule_absent_on_create(tmp_path):
    gvmd = FakeGvmd()
    code, _ = run("apply", state(tmp_path, schedule=None), gvmd)
    assert code == 0
    creates = [w for w in gvmd.writes if w.startswith("<create_task")]
    assert len(creates) == 1
    assert "<schedule" not in creates[0]
    assert not [w for w in gvmd.writes if w.startswith("<create_schedule")]


def existing(schedule):
    task = (f'<task id="t1"><name>Puppet: Debian</name><comment>{MARKER} sha256=old</comment>'
            f'<status>Done</status><target id="x"/>{schedule}</task>')
    sched = f'<schedule id="sch1"><name>Puppet: weekly Debian</name><comment>{MARKER} sha256=old</comment></schedule>'
    return FakeGvmd(tasks=task, schedules=sched)


def test_schedule_off_clears_then_deletes(tmp_path):
    gvmd = existing('<schedule id="sch1"/>')
    code, _ = run("apply", state(tmp_path, schedule=None), gvmd)
    assert code == 0
    verbs = [re.match(r"<(\w+)", w).group(1) for w in gvmd.writes]
    assert verbs.index("modify_task") < verbs.index("delete_schedule")
    modify = next(w for w in gvmd.writes if w.startswith("<modify_task"))
    assert '<schedule id="0"/>' in modify


def converged(tmp_path):
    """A state file and a gvmd that already matches it."""
    task = FakeGvmd()
    path = state(tmp_path, schedule=None)
    run("apply", path, task)
    create = next(w for w in task.writes if w.startswith("<create_target"))
    name = re.search(r"<name>(.*?)</name>", create).group(1)
    comment = re.search(r"<comment>(.*?)</comment>", create).group(1)
    task_comment = re.search(r"<comment>(.*?)</comment>", next(w for w in task.writes if w.startswith("<create_task"))).group(1)
    gvmd = FakeGvmd(tasks=f'<task id="t1"><name>Puppet: Debian</name><comment>{task_comment}</comment><status>Done</status>'
                          f'<target id="x1"/><schedule id=""/>'
                          '<preferences><preference><scanner_name>max_checks</scanner_name><value>4</value></preference>'
                          '<preference><scanner_name>max_hosts</scanner_name><value>20</value></preference></preferences></task>')
    original = gvmd.send_command

    def with_target(xml):
        if xml.startswith("<get_targets"):
            return f'<r status="200"><target id="x1"><name>{name}</name><comment>{comment}</comment></target></r>'
        return original(xml)

    gvmd.send_command = with_target
    return path, gvmd


def test_schedule_off_is_stable_once_cleared(tmp_path):
    code, out = run("check", *converged(tmp_path))
    assert code == 0, out


def test_plan_says_when_there_is_nothing_to_do(tmp_path):
    code, out = run("plan", *converged(tmp_path))
    assert code == 0
    assert said(out) == "nothing to do"


def test_schedule_removed_by_hand_is_repointed_in_one_run(tmp_path):
    path = state(tmp_path)
    first = FakeGvmd()
    run("apply", path, first)
    comment = re.search(r"<comment>(.*?)</comment>", next(w for w in first.writes if w.startswith("<create_task"))).group(1)
    create = next(w for w in first.writes if w.startswith("<create_target"))
    name = re.search(r"<name>(.*?)</name>", create).group(1)
    target_comment = re.search(r"<comment>(.*?)</comment>", create).group(1)
    gvmd = FakeGvmd(tasks=f'<task id="t1"><name>Puppet: Debian</name><comment>{comment}</comment><status>Done</status>'
                          f'<target id="x1"/><schedule id=""/>'
                          '<preferences><preference><scanner_name>max_checks</scanner_name><value>4</value></preference>'
                          '<preference><scanner_name>max_hosts</scanner_name><value>20</value></preference></preferences></task>')
    original = gvmd.send_command

    def with_target(xml):
        if xml.startswith("<get_targets"):
            return f'<r status="200"><target id="x1"><name>{name}</name><comment>{target_comment}</comment></target></r>'
        return original(xml)

    gvmd.send_command = with_target
    code, _ = run("apply", path, gvmd)
    assert code == 0
    verbs = [re.match(r"<(\w+)", w).group(1) for w in gvmd.writes]
    assert verbs.index("create_schedule") < verbs.index("modify_task")
    assert '<schedule id="new-id"/>' in next(w for w in gvmd.writes if w.startswith("<modify_task"))


def test_idle_needs_no_state_file(tmp_path):
    code, out = run("idle", str(tmp_path / "missing.json"), FakeGvmd())
    assert code == 0
    assert said(out) == "idle"


def test_idle_reports_a_running_scan(tmp_path):
    gvmd = FakeGvmd(tasks="<task id='t'><name>a</name><status>Running</status></task>")
    code, _ = run("idle", str(tmp_path / "missing.json"), gvmd)
    assert code == 3


# New hosts: a certname no managed task's current target lists gets a one-off.

def new_host_state(tmp_path, members, enabled=True):
    path = state(tmp_path, hosts=sorted(set(members.values())))
    doc = json.loads(open(path).read())
    doc["new_host_scan"] = enabled
    doc["targets"][0]["members"] = members
    doc["tasks"][0]["observers"] = ["soundwave"]
    open(path, "w").write(json.dumps(doc))
    return path


def settled(tmp_path, members, one_off=None, status="Done"):
    """A gvmd that an apply of members has converged, optionally with a one-off task already there.

    one_off is (certnames, its last report's scan_end or "" for none, the family task's last report's
    scan_end), and status is the one-off's.
    """
    first = FakeGvmd()
    run("apply", new_host_state(tmp_path, members), first)
    create = next(w for w in first.writes if w.startswith("<create_target"))
    name = re.search(r"<name>(.*?)</name>", create).group(1)
    comment = re.search(r"<comment>(.*?)</comment>", create).group(1)
    task_comment = re.search(r"<comment>(.*?)</comment>", next(w for w in first.writes if w.startswith("<create_task"))).group(1)
    prefs = ('<preferences><preference><scanner_name>max_checks</scanner_name><value>4</value></preference>'
             '<preference><scanner_name>max_hosts</scanner_name><value>20</value></preference></preferences>')
    family_end = one_off[2] if one_off else ""
    report = f'<last_report><report id="r1"><scan_end>{family_end}</scan_end></report></last_report>' if family_end else ""
    tasks = (f'<task id="t1"><name>Puppet: Debian</name><comment>{task_comment}</comment><status>Done</status>'
             f'<target id="x1"/><schedule id="sch1"/><observers>soundwave</observers>{prefs}{report}</task>')
    targets = f'<target id="x1"><name>{name}</name><comment>{comment}</comment></target>'
    if one_off:
        certnames, end, _ = one_off
        own = f'<last_report><report id="r2"><scan_end>{end}</scan_end></report></last_report>' if end else ""
        tasks += (f'<task id="t2"><name>Puppet: Debian new hosts</name><comment>{MARKER} sha256=x</comment>'
                  f'<status>{status}</status><target id="x2"/><modification_time>2026-11-01T00:00:00Z</modification_time>'
                  f'{own}</task>')
        targets += (f'<target id="x2"><name>Puppet: Debian new hosts [abcd1234]</name>'
                    f'<comment>{MARKER} sha256=y certnames={",".join(certnames)}</comment></target>')
    sched = f'<schedule id="sch1"><name>Puppet: weekly Debian</name><comment>{MARKER} sha256=old</comment></schedule>'
    gvmd = FakeGvmd(tasks=tasks, targets=targets, schedules=sched)
    # The schedule's digest is whatever the first apply stamped.
    sched_comment = re.search(r"<comment>(.*?)</comment>", next(w for w in first.writes if w.startswith("<create_schedule"))).group(1)
    gvmd.schedules = sched.replace(f"{MARKER} sha256=old", sched_comment)
    return gvmd


def verbs(gvmd):
    return [re.match(r"<(\w+)", w).group(1) for w in gvmd.writes]


def test_targets_list_their_certnames(tmp_path):
    gvmd = FakeGvmd()
    run("apply", new_host_state(tmp_path, {"b.example.com": "192.0.2.2", "a.example.com": "192.0.2.1"}), gvmd)
    create = next(w for w in gvmd.writes if w.startswith("<create_target"))
    assert "certnames=a.example.com,b.example.com</comment>" in create


def test_a_first_install_scans_nothing_extra(tmp_path):
    gvmd = FakeGvmd()
    run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.1"}), gvmd)
    assert "start_task" not in verbs(gvmd)
    assert len([v for v in verbs(gvmd) if v == "create_task"]) == 1


def test_a_converged_gvmd_with_no_new_hosts_does_nothing(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    code, out = run("check", new_host_state(tmp_path, {"a.example.com": "192.0.2.1"}), gvmd)
    assert code == 0, out


def test_a_new_certname_gets_a_one_off_scan_of_only_itself(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    path = new_host_state(tmp_path, {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"})
    assert run("check", path, gvmd)[0] == 3

    code, out = run("apply", path, gvmd)
    assert code == 0, out
    targets = [w for w in gvmd.writes if w.startswith("<create_target")]
    one_off = next(w for w in targets if "Puppet: Debian new hosts [" in w)
    assert "<hosts>192.0.2.2</hosts>" in one_off
    assert "certnames=b.example.com</comment>" in one_off
    task = next(w for w in gvmd.writes if w.startswith("<create_task"))
    assert "<name>Puppet: Debian new hosts</name>" in task
    assert "<schedule" not in task
    assert "<observers>soundwave</observers>" in task
    assert verbs(gvmd)[-1] == "start_task"
    assert "start task Puppet: Debian new hosts (b.example.com)" in out


def test_new_host_scan_off_scans_nothing_extra(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}, enabled=False), gvmd)
    assert "start_task" not in verbs(gvmd)
    assert not [w for w in gvmd.writes if "new hosts" in w]


def test_an_address_change_is_not_a_new_host(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.77"}), gvmd)
    assert "create_target" in verbs(gvmd)
    assert "start_task" not in verbs(gvmd)


def test_a_target_from_before_certnames_were_listed_scans_nothing_extra(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    gvmd.targets = re.sub(r" certnames=[^<]*", "", gvmd.targets)
    run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}), gvmd)
    assert "start_task" not in verbs(gvmd)


def test_upgrading_lists_certnames_in_place_without_recreating_targets(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    gvmd.targets = re.sub(r" certnames=[^<]*", "", gvmd.targets)
    code, out = run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.1"}), gvmd)
    assert code == 0, out
    assert verbs(gvmd) == ["modify_target"]
    assert gvmd.writes[0].startswith('<modify_target target_id="x1"><comment>')
    assert "certnames=a.example.com</comment></modify_target>" in gvmd.writes[0]


def test_the_digest_does_not_change_with_members(tmp_path):
    """Upgrading keeps every target's name, so nothing is recreated."""
    plain, listed = FakeGvmd(), FakeGvmd()
    run("apply", state(tmp_path), plain)
    run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.1"}), listed)
    def target_name(gvmd):
        return re.search(r"<name>(.*?)</name>", next(w for w in gvmd.writes if w.startswith("<create_target"))).group(1)
    assert target_name(plain) == target_name(listed)


def test_the_one_off_is_made_before_anything_records_the_host(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}), gvmd)
    order = verbs(gvmd)
    one_off_task = order.index("create_task")
    assert one_off_task < order.index("modify_task")
    assert "new hosts" in gvmd.writes[one_off_task]


def test_a_failure_before_the_repoint_leaves_the_host_new(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    gvmd.fail = "create_task"
    code, _ = run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}), gvmd)
    assert code == 1
    assert "modify_task" not in verbs(gvmd)
    assert "modify_target" not in verbs(gvmd)


def test_a_one_off_whose_start_failed_is_started_by_the_next_apply(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    first = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    first.fail = "start_task"
    assert run("apply", new_host_state(tmp_path, members), first)[0] == 1

    # Everything else went through: the family lists b, and the one-off exists, never run.
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "", "2026-10-25T10:00:00Z"), status="New")
    path = new_host_state(tmp_path, members)
    assert run("check", path, gvmd)[0] == 3
    code, out = run("apply", path, gvmd)
    assert code == 0, out
    assert gvmd.writes == ['<start_task task_id="t2"/>']


def test_report_times_are_compared_as_times_not_strings(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    # 10:00 at +11:00 is 23:00 UTC the day before, so the family's 09:00 UTC report is newer.
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "2026-11-26T10:00:00+11:00", "2026-11-26T09:00:00+00:00"))
    run("apply", new_host_state(tmp_path, members), gvmd)
    assert '<delete_task task_id="t2" ultimate="1"/>' in gvmd.writes


def test_a_standing_one_off_is_kept_until_the_weekly_report_is_newer(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "2026-11-26T10:00:00Z", "2026-11-22T10:00:00Z"))
    code, out = run("check", new_host_state(tmp_path, members), gvmd)
    assert code == 0, out


def test_a_superseded_one_off_goes_with_its_target(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "2026-11-26T10:00:00Z", "2026-11-29T10:00:00Z"))
    code, out = run("apply", new_host_state(tmp_path, members), gvmd)
    assert code == 0, out
    assert '<delete_task task_id="t2" ultimate="1"/>' in gvmd.writes
    assert '<delete_target target_id="x2" ultimate="1"/>' in gvmd.writes
    assert verbs(gvmd).index("delete_task") < verbs(gvmd).index("delete_target")


def test_more_new_hosts_join_a_standing_one_off_and_it_runs_again(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "2026-11-26T10:00:00Z", "2026-11-22T10:00:00Z"))
    run("apply", new_host_state(tmp_path, dict(members, **{"c.example.com": "192.0.2.3"})), gvmd)
    one_off = next(w for w in gvmd.writes if w.startswith("<create_target") and "new hosts" in w)
    assert "<hosts>192.0.2.2,192.0.2.3</hosts>" in one_off
    assert any(w.startswith('<modify_task task_id="t2"') for w in gvmd.writes)
    assert '<start_task task_id="t2"/>' in gvmd.writes
    assert '<delete_target target_id="x2" ultimate="1"/>' in gvmd.writes


def test_a_one_off_is_not_started_while_a_scan_runs(tmp_path):
    gvmd = settled(tmp_path, {"a.example.com": "192.0.2.1"})
    gvmd.tasks = gvmd.tasks.replace("<status>Done</status>", "<status>Running</status>")
    code, out = run("apply", new_host_state(tmp_path, {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}), gvmd)
    assert code == 0
    assert "deferred" in out
    assert gvmd.writes == []


# Stuck scans: a task still busy long after its run started holds nothing up.

def ago(hours, offset="+00:00"):
    """A gvmd time that many hours ago, written with the given offset."""
    from datetime import datetime, timedelta, timezone
    sign = -1 if offset.startswith("-") else 1
    tz = timezone(sign * timedelta(hours=int(offset[1:3]), minutes=int(offset[4:6])))
    return (datetime.now().astimezone() - timedelta(hours=hours)).astimezone(tz).isoformat(timespec="seconds")


def running(name, hours, tid="t9", status="Running", managed=True):
    comment = f"<comment>{MARKER} sha256=x</comment>" if managed else ""
    report = f"<current_report><report id='r9'><timestamp>{ago(hours)}</timestamp></report></current_report>" if hours is not None else ""
    return f"<task id='{tid}'><name>{name}</name>{comment}<status>{status}</status>{report}</task>"


def metrics(out):
    return [line[len("metric: "):] for line in out.splitlines() if line.startswith("metric: ")]


def test_idle_does_not_count_a_stuck_scan_as_busy(tmp_path):
    gvmd = FakeGvmd(tasks=running("Puppet: Debian new hosts", 62))
    code, out = run("idle", str(tmp_path / "missing.json"), gvmd)
    assert code == 0, out
    assert "stuck: Puppet: Debian new hosts" in out
    assert "\nidle\n" in f"\n{out}"


def test_idle_stays_busy_while_another_scan_really_runs(tmp_path):
    gvmd = FakeGvmd(tasks=running("Puppet: Debian new hosts", 62) + running("Puppet: RedHat", 1, tid="t8"))
    code, out = run("idle", str(tmp_path / "missing.json"), gvmd)
    assert code == 3
    assert "busy: Puppet: RedHat" in out
    assert "stuck: Puppet: Debian new hosts" in out


def test_a_scan_inside_the_limit_is_busy(tmp_path):
    code, out = run("idle", str(tmp_path / "missing.json"), FakeGvmd(tasks=running("Puppet: Debian", 11)))
    assert code == 3
    assert "stuck:" not in out


def test_the_limit_comes_from_the_command_line(tmp_path):
    code, out = run("idle", str(tmp_path / "missing.json"), FakeGvmd(tasks=running("Puppet: Debian", 2)), "3600")
    assert code == 0
    assert "stuck: Puppet: Debian" in out


def test_a_queued_scan_is_timed_from_when_its_report_was_made(tmp_path):
    code, out = run("idle", str(tmp_path / "missing.json"), FakeGvmd(tasks=running("Puppet: Debian", 13, status="Requested")))
    assert code == 0
    assert "stuck: Puppet: Debian" in out


def test_a_busy_task_with_no_current_report_is_busy(tmp_path):
    code, out = run("idle", str(tmp_path / "missing.json"), FakeGvmd(tasks=running("Puppet: Debian", None)))
    assert code == 3
    assert not [m for m in metrics(out) if m.startswith("greenbone_task_running_seconds")]


def test_the_start_is_read_with_its_offset(tmp_path):
    task = running("Puppet: Debian", 0).replace(ago(0), ago(13, "+11:00"))
    code, _ = run("idle", str(tmp_path / "missing.json"), FakeGvmd(tasks=task))
    assert code == 0


def test_metrics_name_every_task_with_its_status(tmp_path):
    tasks = running("Puppet: Debian", 2) + "<task id='t1'><name>Puppet: \"x\"</name><status>Done</status></task>"
    _, out = run("idle", str(tmp_path / "missing.json"), FakeGvmd(tasks=tasks))
    lines = metrics(out)
    assert 'greenbone_task_running{task="Puppet: Debian",status="Running"} 1' in lines
    assert 'greenbone_task_running{task="Puppet: \\"x\\"",status="Done"} 0' in lines
    seconds = next(m for m in lines if m.startswith('greenbone_task_running_seconds{task="Puppet: Debian"}'))
    assert 7190 < int(seconds.split()[-1]) < 7210
    assert "greenbone_task_max_duration_seconds 43200" in lines
    assert "# TYPE greenbone_task_running gauge" in lines
    assert not [m for m in lines if m.startswith('greenbone_task_running_seconds{task="Puppet: \\"x')]


@pytest.mark.parametrize("mode", ["check", "plan", "apply"])
def test_every_mode_writes_metrics(tmp_path, mode):
    _, out = run(mode, state(tmp_path), FakeGvmd(tasks=running("Puppet: RedHat", 2)))
    assert "greenbone_task_max_duration_seconds 43200" in metrics(out)


def feed_lines(out):
    return [m for m in metrics(out) if m.startswith("greenbone_nvt_feed_timestamp_seconds")]


@pytest.mark.parametrize("mode", ["check", "plan", "apply", "idle"])
def test_every_mode_writes_both_feed_versions_as_times(tmp_path, mode):
    _, out = run(mode, state(tmp_path), FakeGvmd(feed="202612210552"), "43200", "202612181546")
    assert feed_lines(out) == ['greenbone_nvt_feed_timestamp_seconds{component="scanner"} 1797832320',
                               'greenbone_nvt_feed_timestamp_seconds{component="gvmd"} 1797608760']
    assert "# TYPE greenbone_nvt_feed_timestamp_seconds gauge" in metrics(out)


@pytest.mark.parametrize("stored", ["unknown", "", "2026122105"])
def test_a_stored_version_that_was_not_read_leaves_only_the_scanner(tmp_path, stored):
    _, out = run("check", state(tmp_path), FakeGvmd(feed="20261221055212"), "43200", stored)
    assert feed_lines(out) == ['greenbone_nvt_feed_timestamp_seconds{component="scanner"} 1797832320']


def test_a_gvmd_with_nothing_stored_reads_as_zero(tmp_path):
    _, out = run("check", state(tmp_path), FakeGvmd(feed="202612210552"), "43200", "0")
    assert feed_lines(out)[1] == 'greenbone_nvt_feed_timestamp_seconds{component="gvmd"} 0'


def test_no_stored_version_passed_leaves_only_the_scanner(tmp_path):
    _, out = run("check", state(tmp_path), FakeGvmd(feed="202612210552"))
    assert feed_lines(out) == ['greenbone_nvt_feed_timestamp_seconds{component="scanner"} 1797832320']


@pytest.mark.parametrize("gvmd", [FakeGvmd(fail="get_feeds"), FakeGvmd()])
def test_a_scanner_that_cannot_answer_changes_nothing_else(tmp_path, gvmd):
    code, out = run("idle", str(tmp_path / "missing.json"), gvmd, "43200", "202612181546")
    assert code == 0
    assert "idle" in said(out)
    assert feed_lines(out) == ['greenbone_nvt_feed_timestamp_seconds{component="gvmd"} 1797608760']


def test_a_run_that_printed_no_task_metrics_prints_no_feed_ones(tmp_path):
    code, out = run("check", state(tmp_path), FakeGvmd(fail="get_tasks", feed="202612210552"), "43200", "202612181546")
    assert code == 1
    assert metrics(out) == []


def test_a_run_that_failed_after_the_task_metrics_still_prints_the_feed(tmp_path):
    code, out = run("check", state(tmp_path), FakeGvmd(fail="get_targets", feed="202612210552"), "43200", "202612181546")
    assert code == 1
    assert len(feed_lines(out)) == 2


def test_check_reports_a_stuck_scan_as_work_to_do(tmp_path):
    path, gvmd = converged(tmp_path)
    gvmd.tasks += running("Puppet: Debian new hosts", 62)
    code, out = run("check", path, gvmd)
    assert code == 3, out
    assert "stuck: Puppet: Debian new hosts" in out
    assert "would stop stuck task Puppet: Debian new hosts" in out


def test_plan_reports_a_stuck_scan(tmp_path):
    path, gvmd = converged(tmp_path)
    gvmd.tasks += running("Puppet: Debian new hosts", 62)
    code, out = run("plan", path, gvmd)
    assert code == 0
    assert "would stop stuck task Puppet: Debian new hosts" in out
    assert gvmd.writes == []


def test_apply_stops_a_stuck_scan_first(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "", "2026-10-25T10:00:00Z"), status="Running")
    gvmd.tasks = gvmd.tasks.replace("<status>Running</status>", "<status>Running</status><current_report>"
                                    f"<report id='r9'><timestamp>{ago(62)}</timestamp></report></current_report>")
    code, out = run("apply", new_host_state(tmp_path, members), gvmd)
    assert code == 0, out
    # Stopped, and not started again by the same run.
    assert gvmd.writes == ['<stop_task task_id="t2"/>']


def test_a_one_off_cleared_as_stuck_is_not_restarted(tmp_path):
    # Stopping it, or restarting gvmd, leaves it Stopped with no finished report.
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "", "2026-10-25T10:00:00Z"), status="Stopped")
    code, out = run("check", new_host_state(tmp_path, members), gvmd)
    assert code == 0, out


def test_a_stop_gvmd_refuses_asks_the_wrapper_to_restart_gvmd(tmp_path):
    path, gvmd = converged(tmp_path)
    gvmd.tasks += running("Puppet: Debian new hosts", 62)
    gvmd.fail = "stop_task"
    code, out = run("apply", path, gvmd)
    assert code == 4
    assert "restart gvmd: stop_task failed for Puppet: Debian new hosts" in out


def test_a_stuck_scan_waits_while_another_really_runs(tmp_path):
    path, gvmd = converged(tmp_path)
    gvmd.tasks += running("Puppet: Debian new hosts", 62) + running("Puppet: RedHat", 1, tid="t8")
    code, out = run("apply", path, gvmd)
    assert code == 0
    assert "deferred: scan in progress (Puppet: RedHat)" in out
    assert gvmd.writes == []


def test_a_stuck_task_puppet_did_not_make_is_left_alone(tmp_path):
    path, gvmd = converged(tmp_path)
    gvmd.tasks += running("hand made", 62, managed=False)
    code, out = run("check", path, gvmd)
    assert code == 0, out
    assert "stuck: hand made" in out


# Lost runs: one that ended early inside the limit is started again, once.

def lost(tmp_path, status="Stopped", ran=0.1, ended=True, before=("Done",), retry=True, one_off=False):
    """A state file, and a gvmd whose task's last run ended early after `ran` hours.

    before is the status of each run before that one, newest first, and one_off puts the lost run on a
    new-hosts task rather than the family's.
    """
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    end = f"<scan_end>{ago(1)}</scan_end>" if ended else ""
    current = (f"<status>{status}</status><current_report><report id='r9'><timestamp>{ago(1 + ran)}</timestamp>"
               f"{end}</report></current_report>")
    if one_off:
        gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "", "2026-10-25T10:00:00Z"), status="Lost")
        gvmd.tasks = gvmd.tasks.replace("<status>Lost</status>", current)
    else:
        gvmd = settled(tmp_path, members)
        gvmd.tasks = gvmd.tasks.replace("<status>Done</status>", current)
    gvmd.reports = "".join(f'<report id="r{n}"><report id="r{n}"><scan_run_status>{s}</scan_run_status></report></report>'
                           for n, s in enumerate((status, *before)))
    path = new_host_state(tmp_path, members)
    doc = json.loads(Path(path).read_text())
    doc["retry"] = retry
    Path(path).write_text(json.dumps(doc))
    return path, gvmd


@pytest.mark.parametrize("status", ["Stopped", "Interrupted"])
def test_a_weekly_scan_that_lost_its_scanner_is_started_again(tmp_path, status):
    path, gvmd = lost(tmp_path, status=status)
    code, out = run("check", path, gvmd)
    assert code == 3, out
    assert f"would start task Puppet: Debian again (its last run ended {status})" in out

    code, out = run("apply", path, gvmd)
    assert code == 0, out
    assert gvmd.writes == ['<start_task task_id="t1"/>']


def test_a_first_run_that_was_lost_is_started_again(tmp_path):
    path, gvmd = lost(tmp_path, before=())
    run("apply", path, gvmd)
    assert gvmd.writes == ['<start_task task_id="t1"/>']


def test_an_interrupted_run_with_no_end_time_is_timed_to_now(tmp_path):
    path, gvmd = lost(tmp_path, status="Interrupted", ended=False)
    run("apply", path, gvmd)
    assert gvmd.writes == ['<start_task task_id="t1"/>']
    path, gvmd = lost(tmp_path, status="Interrupted", ended=False, ran=13)
    assert run("check", path, gvmd)[0] == 0


@pytest.mark.parametrize("before", [("Stopped", "Done"), ("Interrupted",)])
def test_a_second_lost_run_in_a_row_is_left_alone(tmp_path, before):
    path, gvmd = lost(tmp_path, before=before)
    code, out = run("check", path, gvmd)
    assert code == 0, out


def test_a_weekly_scan_cleared_as_stuck_is_not_started_again(tmp_path):
    path, gvmd = lost(tmp_path, ran=13)
    code, out = run("check", path, gvmd)
    assert code == 0, out


def test_the_limit_on_a_lost_run_comes_from_the_command_line(tmp_path):
    path, gvmd = lost(tmp_path, ran=2)
    assert run("check", path, gvmd, "3600")[0] == 0


def test_retry_off_starts_nothing_again(tmp_path):
    path, gvmd = lost(tmp_path, retry=False)
    assert run("check", path, gvmd)[0] == 0
    path, gvmd = lost(tmp_path, retry=False, one_off=True)
    assert run("check", path, gvmd)[0] == 0


def test_a_one_off_that_lost_its_scanner_is_started_again(tmp_path):
    path, gvmd = lost(tmp_path, one_off=True)
    code, out = run("apply", path, gvmd)
    assert code == 0, out
    assert gvmd.writes == ['<start_task task_id="t2"/>']


def test_a_lost_run_waits_while_another_scan_runs(tmp_path):
    path, gvmd = lost(tmp_path)
    gvmd.tasks += running("Puppet: RedHat", 1, tid="t8")
    code, out = run("apply", path, gvmd)
    assert code == 0
    assert "deferred" in out
    assert gvmd.writes == []


@pytest.mark.parametrize("extra", [["soon"], ["0"], ["1", "2", "3"]])
def test_rejects_a_bad_limit(tmp_path, extra):
    assert run("idle", str(tmp_path / "missing.json"), FakeGvmd(), *extra)[0] == 64


# Paths the tests above don't reach: users, credentials, schedule updates, and purge.

def full_state(tmp_path, purge=False):
    path = state(tmp_path)
    doc = json.loads(Path(path).read_text())
    doc["purge"] = purge
    doc["users"] = [{"name": "reader", "role": "Observer", "password": "p"}]
    doc["credentials"] = [{"name": "Puppet: SSH openvas", "type": "usk", "login": "openvas", "private_key": "k"},
                          {"name": "Puppet: SMB openvas", "type": "up", "login": "openvas", "password": "w"}]
    doc["targets"][0].update(ssh_credential="Puppet: SSH openvas", smb_credential="Puppet: SMB openvas")
    doc["tasks"][0]["observers"] = ["reader"]
    Path(path).write_text(json.dumps(doc))
    return path


class Stocked(FakeGvmd):
    """A gvmd holding objects of every kind, some Puppet's (with stale digests) and some not."""

    def __init__(self, **kw):
        super().__init__(**kw)
        mine = f"<comment>{MARKER} sha256=stale</comment>"
        self.extra = {
            "get_users": f'<user id="u1"><name>reader</name>{mine}</user><user id="u2"><name>gone</name>{mine}</user>',
            "get_credentials": (f'<credential id="c1"><name>Puppet: SSH openvas</name>{mine}</credential>'
                                '<credential id="c2"><name>hand</name></credential>'),
            "get_schedules": (f'<schedule id="s1"><name>Puppet: weekly Debian</name>{mine}</schedule>'
                              '<schedule id="s2"><name>hand</name></schedule>'),
            "get_targets": '<target id="x9"><name>hand</name></target>',
            "get_alerts": '<alert id="a1"><name>mail me</name></alert>',
            "get_notes": '<note id="n1"><text>a note about something</text></note>',
            "get_overrides": '<override id="o1"></override>',
            "get_configs": ('<config id="c0"><name>Base</name><writable>0</writable></config>'
                            '<config id="c1"><name>Full and fast</name><writable>0</writable></config>'),
            "get_port_lists": ('<port_list id="p0"><name>All TCP</name><predefined>1</predefined></port_list>'
                               '<port_list id="p1"><name>All IANA assigned TCP</name><predefined>1</predefined></port_list>'),
        }

    def send_command(self, xml):
        verb = re.match(r"<(\w+)", xml).group(1)
        if 'trash="1"' in xml:
            return '<r status="200"><task id="tt"/></r>' if verb == "get_tasks" else '<r status="200"/>'
        if verb in self.extra:
            return f'<r status="200">{self.extra[verb]}</r>'
        return super().send_command(xml)


def test_users_credentials_and_schedules_are_brought_up_to_date(tmp_path):
    gvmd = Stocked()
    code, out = run("apply", full_state(tmp_path), gvmd)
    assert code == 0, out
    assert any(w.startswith('<modify_user user_id="u1">') for w in gvmd.writes)
    assert '<delete_user user_id="u2" inheritor_name="admin"/>' in gvmd.writes
    assert any(w.startswith('<modify_credential credential_id="c1">') and "<private>k</private>" in w for w in gvmd.writes)
    assert any(w.startswith("<create_credential>") and "<password>w</password>" in w for w in gvmd.writes)
    assert any(w.startswith('<modify_schedule schedule_id="s1">') for w in gvmd.writes)
    target = next(w for w in gvmd.writes if w.startswith("<create_target"))
    assert '<ssh_credential id="c1"><port>22</port></ssh_credential>' in target
    assert '<smb_credential id="new-id"/>' in target
    # Hand-made objects stay with purge off.
    assert not [w for w in gvmd.writes if '"c2"' in w or '"s2"' in w or '"x9"' in w]


def test_a_user_puppet_did_not_make_is_adopted(tmp_path):
    gvmd = Stocked()
    gvmd.extra["get_users"] = '<user id="u1"><name>reader</name></user>'
    _, out = run("plan", full_state(tmp_path), gvmd)
    assert "would adopt user reader" in out


def test_a_new_user_is_created(tmp_path):
    gvmd = Stocked()
    gvmd.extra["get_users"] = ""
    run("apply", full_state(tmp_path), gvmd)
    assert any(w.startswith("<create_user><name>reader</name>") for w in gvmd.writes)


def test_purge_empties_the_trash_and_removes_what_puppet_did_not_make(tmp_path):
    gvmd = Stocked()
    code, out = run("apply", full_state(tmp_path, purge=True), gvmd)
    assert code == 0, out
    assert "<empty_trashcan/>" in gvmd.writes
    for gone in ('<delete_credential credential_id="c2" ultimate="1"/>', '<delete_schedule schedule_id="s2" ultimate="1"/>',
                 '<delete_target target_id="x9" ultimate="1"/>', '<delete_alert alert_id="a1" ultimate="1"/>',
                 '<delete_note note_id="n1" ultimate="1"/>', '<delete_override override_id="o1" ultimate="1"/>'):
        assert gone in gvmd.writes
    assert "delete note a note about something" in out
    assert "delete override o1" in out
    # Feed objects stay.
    assert not [w for w in gvmd.writes if "<delete_config" in w or "<delete_port_list" in w]
    assert gvmd.writes.index("<empty_trashcan/>") < gvmd.writes.index('<delete_target target_id="x9" ultimate="1"/>')


def test_changed_observers_update_the_task(tmp_path):
    path, gvmd = converged(tmp_path)
    gvmd.tasks = gvmd.tasks.replace("<schedule id=\"\"/>", "<schedule id=\"\"/><observers>someone</observers>")
    _, out = run("plan", path, gvmd)
    assert "would update task Puppet: Debian (observers)" in out


def test_a_time_gvmd_could_not_have_written_counts_as_none(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "", "2026-10-25T10:00:00Z"), status="New")
    gvmd.tasks = gvmd.tasks.replace("2026-11-01T00:00:00Z", "yesterday")
    # No reference time, so the family's report supersedes it.
    run("apply", new_host_state(tmp_path, members), gvmd)
    assert '<delete_task task_id="t2" ultimate="1"/>' in gvmd.writes


def test_a_one_off_is_kept_while_the_family_has_no_report(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "2026-11-26T10:00:00Z", ""))
    assert run("check", new_host_state(tmp_path, members), gvmd)[0] == 0


def test_a_new_host_after_the_one_off_was_superseded_replaces_it(tmp_path):
    members = {"a.example.com": "192.0.2.1", "b.example.com": "192.0.2.2"}
    gvmd = settled(tmp_path, members, one_off=(["b.example.com"], "2026-11-26T10:00:00Z", "2026-11-29T10:00:00Z"))
    run("apply", new_host_state(tmp_path, dict(members, **{"c.example.com": "192.0.2.3"})), gvmd)
    order = verbs(gvmd)
    assert order.index("delete_task") < order.index("create_task")
    one_off = next(w for w in gvmd.writes if w.startswith("<create_target") and "new hosts" in w)
    assert "<hosts>192.0.2.3</hosts>" in one_off


def test_a_scanner_is_found_among_others(tmp_path):
    gvmd = FakeGvmd()
    original = gvmd.send_command
    gvmd.send_command = lambda xml: ('<r status="200"><scanner id="s0"><name>CVE</name></scanner>'
                                     '<scanner id="s1"><name>OpenVAS Default</name></scanner></r>'
                                     if xml.startswith("<get_scanners") else original(xml))
    run("apply", state(tmp_path), gvmd)
    assert '<scanner id="s1"/>' in next(w for w in gvmd.writes if w.startswith("<create_task"))
