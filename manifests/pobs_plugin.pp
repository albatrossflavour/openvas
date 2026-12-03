# @summary The GreenboneScanStuck alert, as a Puppet Observability plugin.
#
# Declare it on the PE primary, after class observability. It needs the
# observability module, which this module doesn't otherwise depend on. The alert
# reads the metrics `openvas::metrics_file` writes on the scanner, so set that
# there, in the directory its node_exporter reads textfiles from.
#
# @example On the primary
#   include openvas::pobs_plugin
#
# @param ensure
#   `absent` removes the plugin and its alert.
class openvas::pobs_plugin (
  Enum['present', 'absent'] $ensure = 'present',
) {
  observability::plugin { 'openvas':
    ensure => $ensure,
    source => 'openvas/pobs',
  }
}
