# Changelog

## Unreleased

- `openvas::scan_extra_targets` scans named groups of devices PuppetDB doesn't know, such as switches and storage, weekly and without a login. The observer user can't see them, so Soundwave doesn't push them into PE. See [Scanning devices Puppet doesn't manage](https://github.com/albatrossflavour/openvas/blob/main/docs/configuration.md#scanning-devices-puppet-doesnt-manage)
- The feed and image updates hold gvmd's feed lock while the feed containers copy. gvmd starts loading as soon as the new timestamp lands, and without the lock it could read a half-copied feed, abort the CVE load, and record that feed as done, so it wasn't tried again

## 0.6.0

- With the schedule on, a node that joins the scan scope is scanned on the scanner's next agent run instead of waiting for its family's weekly run, through a `Puppet: <family> new hosts` task over only the new nodes. It waits while any scan is running, and is deleted once the family's own task has a newer report. `openvas::scan_new_hosts: false` turns it off
- Each target now lists its certnames in its comment. The first agent run after upgrading adds them to the existing targets in place, so no target is recreated and every task keeps its reports. While a scan is running that waits, like any other change, for the first run after it finishes

- A scan still running `openvas::scan_max_duration` seconds (12 hours by default) after it started is stuck. It no longer holds back the feed and image updates, and the next agent run stops it, restarting gvmd when gvmd refuses. A task cleared that way isn't started again. See [A scan stuck as running](https://github.com/albatrossflavour/openvas/blob/main/docs/operating.md#a-scan-stuck-as-running)
- `openvas::metrics_file` has each reconciler run write a node_exporter textfile: `greenbone_task_running`, `greenbone_task_running_seconds`, and `greenbone_task_max_duration_seconds`
- `openvas::pobs_plugin`, declared on the PE primary, adds a `GreenboneScanStuck` alert to Puppet Observability. It fires when a scan has run past `openvas::scan_max_duration` and the agent run hasn't cleared it. It reads the metrics file, so `openvas::metrics_file` has to be set on the scanner
- With the schedule on, the scanner's next agent run starts a scan again if gvmd left it Stopped or Interrupted, which is what gvmd does when it loses the scanner mid-scan. Its hosts no longer wait a week for the next scheduled run. It only does that once, and `openvas::scan_retry: false` turns it off. See [A scan that lost its scanner](https://github.com/albatrossflavour/openvas/blob/main/docs/operating.md#a-scan-that-lost-its-scanner)
- `openvas::pobs_plugin` adds a second alert, `GreenboneScanUnfinished`, for a task whose last run has been Stopped or Interrupted for 45 minutes
- The metrics file now has `greenbone_nvt_feed_timestamp_seconds`, the build time of the NVT feed the scanner has loaded and of the one gvmd has stored. `openvas::pobs_plugin` adds a third alert, `GreenboneFeedNotSynced`, for when the two have differed for three hours, because the scans lost here followed days of gvmd failing to copy the feed from the scanner
- `openvas::scanner_memory_limit` puts a Docker memory limit on the ospd-openvas container, such as `6g`. The scanner grows the longer it stays up, and without a limit it can take the node's memory and stop a running scan. Unset, nothing changes. Setting it recreates the container, which interrupts a running scan. See [Capping the scanner's memory](https://github.com/albatrossflavour/openvas/blob/main/docs/operating.md#capping-the-scanners-memory)

## 0.5.0

- The web UI serves the node's Puppet agent certificate by default (`openvas::web_certificate` and `openvas::web_key`, both defaulting to the agent's PE CA pair), copied into the install directory and mounted into the nginx container in place of the self-signed pair the setup container makes, with nginx restarted when the pair changes. Unset both to keep the self-signed certificate

## 0.4.0

- `openvas::scan_windows_login` sets the account the SMB credential logs in as, such as a domain account, while SSH keeps `openvas::scan_login`. Unset, nothing changes
- `openvas::scan_windows_smb_filter`, a PQL condition, splits Windows hosts into `Puppet: Windows`, which gets the SMB credential, and `Puppet: Windows unauthenticated` for the rest, so hosts outside the filter are never offered the login. Unset, there is one Windows target as before

## 0.3.0

- `openvas::compose_subnet` puts the compose network on a fixed subnet, `172.29.0.0/24` by default, so the scanner's scan of itself comes from a known range. On an existing stack, Compose 2.31 or later should recreate the network on the next agent run, though this hasn't been tested on an existing stack yet. Recreating the network stops every container (some Compose versions recreate them), which interrupts a running scan, so upgrade when no scan is running. A network made by an older Compose keeps its old subnet: see [Moving the compose network](https://github.com/albatrossflavour/openvas/blob/main/docs/operating.md#moving-the-compose-network)
- Supports Puppet 9, `puppet-logrotate` 9.x and 10.x, and `puppetlabs-node_encrypt` 4.x, so `pe_status_check` stops reporting the module's dependency caps

## 0.2.0

- `openvas::feed_update_schedule` sets when the feed refresh runs, for a node that's off or scanning at the default 05:53

## 0.1.1

- The README links to the docs on GitHub, so they work on the Forge

## 0.1.0

First release. Installs the Greenbone Community Edition stack on Ubuntu 24.04 and 26.04 and AlmaLinux 9 and 10, and builds scan targets and tasks from PuppetDB. Scheduled scans are off by default.

- An install guide in `docs/guide/`, from an empty node to a finished scan and on to Soundwave, with a check for each step that says what a good answer looks like
- `include openvas` needs no Hiera data: the admin password is generated on the node, and credentials are optional
- Agent runs stay green during the first feed import, and fail if gvmd hasn't accepted the password after a day
- Purge is off by default
- `openvas::target` creates the scan account on the nodes being scanned, from the same Hiera values as the scanner, and only warns while those values are missing
- `openvas::target::ssh_key_name` names the authorised key, so a second scanner sharing the account and key declares it once
- `openvas::scan_schedule_starts` merges through Hiera, so moving one OS family's start leaves the others on their defaults
- `openvas::scan_observer_user` and `openvas::scan_observer_password` have to be set together, and the catalogue fails if only one is
