# Running openvas

## The first install takes a while

The first agent run blocks while images download. After that, gvmd spends a long time importing feeds, up to a few hours.

Agent runs stay green during that time. Until gvmd has answered once, the reconciler prints `waiting` or `deferred` and changes nothing, and the image's default admin password stays live, so keep `web_bind_address` on localhost until then if the network isn't trusted. If gvmd hasn't accepted the admin password a day after the compose file was written, the agent run fails. Once gvmd has come up, a gvmd that can't be reached fails the agent run.

Puppet's default `runtimeout` is one hour. If the first run hits it, the next run carries on from where the images got to.

## Checking it

```sh
sudo /usr/local/sbin/greenbone-reconcile plan
```

This prints what the reconciler would change, and changes nothing. `nothing to do` means gvmd already matches.

## A scan stuck as running

gvmd can leave a task Running long after the scanner has finished with it. One seen in the wild: the scanner returned a result for a check gvmd didn't know, gvmd failed to store it (its log says `invalid input syntax for type real`), and the task stayed Running at 2% for days. Every update that waits for no scan to be running, the feed and image updates included, was skipped the whole time.

A task still busy `openvas::scan_max_duration` seconds (12 hours by default) after its run started is treated as stuck:

- `greenbone-reconcile idle` prints `stuck: <task> ...` and doesn't count it, so the updates run unless another scan really is running
- `check` and `plan` print the same line, and `would stop stuck task <task>`
- The next agent run stops it. If gvmd refuses to stop it, which is what a task in this state usually gets, the wrapper restarts the gvmd container, waits for gvmd to answer, and applies again. If it's still stuck after that, the agent run fails rather than restarting gvmd again
- A task cleared this way is left Stopped, because starting it again would most likely stall the same way. A family task runs again at its next scheduled time. That scan also covers the hosts of a `new hosts` task, which is deleted after it as usual

To clear one by hand, stop it in the web UI, or with GMP's `stop_task`. If that fails with `Internal error stopping task`:

```sh
cd /opt/greenbone-community-container
sudo docker compose restart gvmd
sudo docker compose logs gvmd --since 72h | grep 'invalid input syntax for type real'
```

## A scan that lost its scanner

gvmd leaves a task Stopped or Interrupted when it loses the scanner mid-scan, and doesn't run it again until its next scheduled time. It happened here when the kernel killed the scanner for memory three minutes into a weekly scan. The task went to Stopped, and its hosts kept the previous week's findings until someone started it by hand.

With the schedule on, the next agent run starts a task like that again:

- It's only started again once. If the run before the lost one didn't finish either, the task is left alone
- A run that ended more than `openvas::scan_max_duration` after it started was stopped as stuck, and isn't started again
- Like every other change, it waits while any scan is running
- `greenbone-reconcile plan` prints `would start task <task> again (its last run ended Stopped)`

gvmd records a scan stopped by hand the same way, so the agent run starts that one again too. If you stop it again it stays stopped. To turn the retry off:

```yaml
openvas::scan_retry: false
```

## Metrics and alerts

Set `openvas::metrics_file` to a path in node_exporter's textfile directory, and every reconciler run (each agent run, and each update timer's check) writes:

| Metric | Labels | Value |
|---|---|---|
| `greenbone_task_running` | `task`, `status` | 1 while the task is requested, queued, running, or stopping, else 0 |
| `greenbone_task_running_seconds` | `task` | Seconds since a busy task's current run started. Busy tasks only |
| `greenbone_task_max_duration_seconds` | | `openvas::scan_max_duration` |
| `greenbone_nvt_feed_timestamp_seconds` | `component` | Build time of the NVT feed the `scanner` has loaded and of the one `gvmd` has stored, as seconds since the epoch. 0 for gvmd when it has none stored |

```yaml
openvas::metrics_file: /var/lib/node_exporter_textfile/greenbone.prom
```

The module ships three alerts on these as a Puppet Observability plugin. `GreenboneScanStuck` fires once a task has been running past the limit for 45 minutes, which is longer than the agent's default 30 minute interval, because the metrics still show a stuck task until the run after the one that cleared it. The agent run normally clears a stuck task, so if this fires, either the agent isn't running or gvmd still refused to stop the task after a restart.

`GreenboneScanUnfinished` fires once a task's last run has been Stopped or Interrupted for 45 minutes. By then the agent run has had its one go at starting it again, so the task stays that way until someone starts it or its schedule comes round.

`GreenboneFeedNotSynced` fires once gvmd has spent three hours with a different NVT feed stored from the one its scanner has loaded. gvmd copies each new feed from the scanner within minutes, so if they still differ after three hours, the copy is most likely failing. On gvmd 26.46.0 it failed about 60 times an hour here, and the scanner's memory grew for as long as it did. The kernel killed the scanner mid-scan two Saturdays running, the first of them three days after gvmd fell behind. GMP only reports the scanner's version, so the reconciler's wrapper reads gvmd's from the `meta` table in its database.

Declare `openvas::pobs_plugin` on the PE primary, after `class { 'observability': }`, whose settings it reads:

```puppet
include openvas::pobs_plugin
```

Without Puppet Observability, use the rules in `files/pobs/rules.yaml` in your own Prometheus. The alerts' text uses an `alias` label for the scanner's name, so add one in your scrape config or the name is blank.

## Capping the scanner's memory

The ospd-openvas container grows the longer it stays up. On a 16GB scanner it reached 7.7GB resident over about three days, the node ran out of memory during a scan, and the kernel killed the scanner. Any task running at the time goes to Stopped and its hosts miss that scan.

`openvas::scanner_memory_limit` puts a Docker memory limit on that container. The value is a Docker memory string such as `6g` or `6144m`, and unset there's no limit:

```yaml
openvas::scanner_memory_limit: "6g"
```

Scans run inside the same container. A fresh one sits under 1GB between scans and was at about 1.2GB while scanning three Windows hosts, so 6g is well clear of a scan on a node that size.

At the limit the kernel kills only the scanner container, and Docker restarts it at its fresh size. The node stays up and the scanner comes back without anyone touching it, and the next agent run starts the interrupted task again (see [A scan that lost its scanner](#a-scan-that-lost-its-scanner)).

Setting or changing the limit recreates the container on the next agent run, which interrupts a running scan, so do it when none is running.

## Moving the compose network

`openvas::compose_subnet` sets the compose network's subnet, `172.29.0.0/24` by default. Changing it, or upgrading to 0.3.0 from a stack whose network Docker picked, rewrites `compose.yaml`, and the next agent run runs `docker compose up -d` straight away. Compose 2.31 or later should then recreate the network, though this hasn't been tested on an existing stack yet. That stops every container (some Compose versions recreate them), which interrupts a running scan, so make the change when no scan is running.

A network made by a Compose older than 2.31 carries no config hash, and Compose leaves it on its old subnet. Check what it's on, and move it by hand if it doesn't match:

```sh
sudo docker network inspect greenbone-community-edition_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
cd /opt/greenbone-community-container
sudo docker compose down
sudo docker compose up -d
```

`down` without `--volumes` keeps the feed data and reports.

## Removing it

Removing the class leaves everything in place, because deleting scan data should be a decision. To remove the stack by hand:

```sh
sudo systemctl disable --now greenbone-stack.service greenbone-feed-update.timer greenbone-image-update.timer
sudo docker compose -f /opt/greenbone-community-container/compose.yaml down --volumes
sudo rm -rf /opt/greenbone-community-container /usr/local/sbin/greenbone-reconcile
```

`--volumes` deletes every report.

## Names

Units, the wrapper, and the compose project are named `greenbone-*`, after the product, even though the module is named for the scanner.
