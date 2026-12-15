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
- A `new hosts` task cleared this way is left Stopped, because starting it again would most likely stall the same way. The family's next weekly scan covers its hosts, and it's deleted after that as usual. A family task that was stuck runs again at its next scheduled time

To clear one by hand, stop it in the web UI, or with GMP's `stop_task`. If that fails with `Internal error stopping task`:

```sh
cd /opt/greenbone-community-container
sudo docker compose restart gvmd
sudo docker compose logs gvmd --since 72h | grep 'invalid input syntax for type real'
```

### Metrics and an alert

Set `openvas::metrics_file` to a path in node_exporter's textfile directory, and every reconciler run (each agent run, and each update timer's check) writes:

| Metric | Labels | Value |
|---|---|---|
| `greenbone_task_running` | `task`, `status` | 1 while the task is requested, queued, running, or stopping, else 0 |
| `greenbone_task_running_seconds` | `task` | Seconds since a busy task's current run started. Busy tasks only |
| `greenbone_task_max_duration_seconds` | | `openvas::scan_max_duration` |

```yaml
openvas::metrics_file: /var/lib/node_exporter_textfile/greenbone.prom
```

The module ships one alert on these, `GreenboneScanStuck`, as a Puppet Observability plugin. It fires once a task has been running past the limit for 45 minutes, which is longer than the agent's default 30 minute interval, because the metrics still show a stuck task until the run after the one that cleared it. The agent run normally clears a stuck task, so if this fires, either the agent isn't running or gvmd still refused to stop the task after a restart. Declare `openvas::pobs_plugin` on the PE primary, after `class { 'observability': }`, whose settings it reads:

```puppet
include openvas::pobs_plugin
```

Without Puppet Observability, use the rule in `files/pobs/rules.yaml` in your own Prometheus. The alert's text uses an `alias` label for the scanner's name, so add one in your scrape config or the name is blank.

## Capping the scanner's memory

The ospd-openvas container grows the longer it stays up. On a 16GB scanner it reached 7.7GB resident over about three days, the node ran out of memory during a scan, and the kernel killed the scanner. Any task running at the time goes to Stopped and its hosts miss that scan.

`openvas::scanner_memory_limit` puts a Docker memory limit on that container. The value is a Docker memory string such as `6g` or `6144m`, and unset there's no limit:

```yaml
openvas::scanner_memory_limit: "6g"
```

Scans run inside the same container. A fresh one sits under 1GB between scans and was at about 1.2GB while scanning three Windows hosts, so 6g is well clear of a scan on a node that size.

At the limit the kernel kills only the scanner container, and Docker restarts it at its fresh size. The node stays up and the scanner comes back without anyone touching it, but the interrupted task still waits for its next scheduled run.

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
