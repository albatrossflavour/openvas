# frozen_string_literal: true

require 'spec_helper'
require 'json'

describe 'openvas' do
  on_supported_os.each do |os, os_facts|
    context "on #{os}" do
      let(:facts) { os_facts }
      let(:dir) { '/opt/greenbone-community-container' }
      let(:rows) do
        [
          { 'certname' => 'a.example.com', 'facts.networking.ip' => '192.0.2.1', 'facts.os.family' => 'Debian' },
          { 'certname' => 'b.example.com', 'facts.networking.ip' => '192.0.2.2', 'facts.os.family' => 'RedHat' },
          { 'certname' => 'w.example.com', 'facts.networking.ip' => '192.0.2.3', 'facts.os.family' => 'windows' },
        ]
      end
      let(:puppetdb_answer) { rows.inspect }
      let(:pre_condition) do
        <<~PP
          function node_encrypt::secret($data) { $data }
          function puppetdb_query(String $query) { #{puppetdb_answer} }
        PP
      end
      let(:state) { JSON.parse(catalogue.resource('file', "#{dir}/scan-state.json")[:content]) }

      context 'with a scan limit and a metrics file' do
        let(:params) { { 'scan_max_duration' => 7200, 'metrics_file' => '/var/lib/node_exporter_textfile/greenbone.prom' } }

        it { is_expected.to contain_file('/usr/local/sbin/greenbone-reconcile').with_content(%r{^scan_max_duration=7200$}) }
        it { is_expected.to contain_file('/usr/local/sbin/greenbone-reconcile').with_content(%r{^metrics_file=/var/lib/node_exporter_textfile/greenbone\.prom$}) }
      end

      context 'with a metrics file the wrapper could not quote' do
        let(:params) { { 'metrics_file' => '/var/lib/node exporter/greenbone.prom' } }

        it { is_expected.to compile.and_raise_error(%r{metrics_file}) }
      end

      context 'with a bare include' do
        it { is_expected.to compile.with_all_deps }
        it { is_expected.to contain_exec('greenbone-reconcile').with_command('/usr/local/sbin/greenbone-reconcile apply') }
        it { is_expected.to contain_exec('greenbone-admin-generate').with_creates("#{dir}/gvm-admin.conf") }
        it { is_expected.not_to contain_file("#{dir}/gvm-admin.conf") }
        it { is_expected.to contain_exec('greenbone-admin-generate').with_command(%r{pw="\$\(openssl rand -hex 24\)" && }) }
        it { is_expected.to contain_file('/usr/local/sbin/greenbone-reconcile').with_mode('0750') }
        it { is_expected.to contain_file("#{dir}/scan-state.json").with_mode('0600') }
        it { is_expected.to contain_file("#{dir}/scan-hosts.json").with_mode('0644') }
        it { is_expected.to contain_file("#{dir}/reconcile.gmp.py").with_source('puppet:///modules/openvas/reconcile.gmp.py') }
        it { is_expected.to contain_file('/usr/local/sbin/greenbone-reconcile').with_content(%r{^scan_max_duration=43200$}) }
        it { is_expected.to contain_file('/usr/local/sbin/greenbone-reconcile').with_content(%r{^metrics_file=$}) }

        it 'keeps the password out of the catalogue' do
          is_expected.to contain_exec('greenbone-admin-password').with('command' => '/usr/local/sbin/greenbone-reconcile set-password',
                                                                       'unless' => '/usr/local/sbin/greenbone-reconcile auth')
        end

        it 'shows what the password reset did, with time for its retries' do
          is_expected.to contain_exec('greenbone-admin-password').with('logoutput' => true, 'timeout' => 900)
        end

        it 'starts no lost scan again' do
          expect(state['retry']).to be(false)
        end

        it 'has no schedules and no purge, no min_hosts, and no new-host scans' do
          expect(state['new_host_scan']).to be(false)
          expect(state['schedules']).to eq([])
          expect(state['purge']).to be(false)
          expect(state).not_to have_key('min_hosts')
          expect(state['tasks'].map { |t| t['schedule'] }).to eq([nil, nil, nil])
        end

        it 'builds a target and task per family, with no credentials' do
          expect(state['credentials']).to eq([])
          expect(state['tasks'].map { |t| t['name'] }).to eq(['Puppet: Debian', 'Puppet: RedHat', 'Puppet: Windows'])
          expect(state['targets'].map { |t| t['ssh_credential'] }).to eq([nil, nil, nil])
          expect(state['targets'].map { |t| t['smb_credential'] }).to eq([nil, nil, nil])
        end
      end

      context 'with a supplied admin password' do
        let(:params) { { 'admin_password' => sensitive('s3cret') } }

        it { is_expected.to contain_file("#{dir}/gvm-admin.conf").with('mode' => '0600', 'owner' => 'root') }
        it { is_expected.not_to contain_exec('greenbone-admin-generate') }
        it { is_expected.to contain_exec('greenbone-admin-password').with_command('/usr/local/sbin/greenbone-reconcile set-password') }

        it 'escapes % for gvm-tools' do
          params['admin_password'] = sensitive('a%b')
          is_expected.to contain_file("#{dir}/gvm-admin.conf").with_content(%r{^password = a%%b$})
        end
      end

      [
        ['a Hash', '{}'],
        ['an empty Array', '[]'],
        ['rows with no address', "[{'certname' => 'a', 'facts.networking.ip' => undef, 'facts.os.family' => 'Debian'}]"],
      ].each do |desc, answer|
        context "when PuppetDB answers with #{desc}" do
          let(:puppetdb_answer) { answer }

          it { is_expected.to compile.with_all_deps }
          it { is_expected.not_to contain_exec('greenbone-reconcile') }
          it { is_expected.not_to contain_file("#{dir}/scan-state.json") }
          it { is_expected.to contain_exec('greenbone-admin-generate') }
          it { is_expected.to contain_exec('greenbone-admin-password') }
        end
      end

      context 'when a row has no OS family' do
        let(:rows) do
          [
            { 'certname' => 'a.example.com', 'facts.networking.ip' => '192.0.2.1', 'facts.os.family' => 'Debian' },
            { 'certname' => 'b.example.com', 'facts.networking.ip' => '192.0.2.2', 'facts.os.family' => nil },
          ]
        end
        let(:puppetdb_answer) { rows.inspect.gsub('nil', 'undef') }

        it { is_expected.to compile.with_all_deps }

        it 'leaves that host out' do
          expect(state['targets'].map { |t| t['hosts'] }).to eq([['192.0.2.1']])
        end
      end

      [' lead', 'trail ', "tab\t"].each do |password|
        context "with an admin password #{password.inspect}, which gvm-tools would strip" do
          let(:params) { { 'admin_password' => sensitive(password) } }

          it { is_expected.to compile.and_raise_error(%r{admin_password}) }
        end
      end

      [{ 'scan_observer_user' => 'reader' }, { 'scan_observer_password' => 'RO' }].each do |half|
        context "with only #{half.keys.first} set" do
          let(:params) { half.transform_values { |v| v == 'RO' ? sensitive(v) : v } }

          it { is_expected.to compile.and_raise_error(%r{scan_observer_user and scan_observer_password}) }
        end
      end

      context 'when puppetdb_query is not available' do
        let(:pre_condition) { 'function node_encrypt::secret($data) { $data }' }

        it { is_expected.to compile.with_all_deps }
        it { is_expected.not_to contain_exec('greenbone-reconcile') }
        it { is_expected.to contain_class('docker') }
      end

      context 'when puppetdb_query raises' do
        let(:pre_condition) do
          <<~PP
            function node_encrypt::secret($data) { $data }
            function puppetdb_query(String $query) { fail('PuppetDB is down') }
          PP
        end

        it { is_expected.to compile.with_all_deps }
        it { is_expected.not_to contain_exec('greenbone-reconcile') }
      end

      context 'with only an SSH key' do
        let(:params) { { 'scan_ssh_private_key' => sensitive('KEY') } }

        it 'has one credential, referenced by Linux targets only' do
          expect(state['credentials'].map { |c| c['name'] }).to eq(['Puppet: SSH openvas'])
          expect(state['targets'].map { |t| t['ssh_credential'] }).to eq(['Puppet: SSH openvas', 'Puppet: SSH openvas', nil])
          expect(state['targets'].map { |t| t['smb_credential'] }).to eq([nil, nil, nil])
        end
      end

      context 'with an excluded certname' do
        let(:params) { { 'scan_exclude' => ['b.example.com'] } }

        it 'leaves it out' do
          expect(state['tasks'].map { |t| t['name'] }).to eq(['Puppet: Debian', 'Puppet: Windows'])
        end
      end

      context 'with a shared address' do
        let(:rows) do
          [
            { 'certname' => 'a.example.com', 'facts.networking.ip' => '192.0.2.1', 'facts.os.family' => 'Debian' },
            { 'certname' => 'b.example.com', 'facts.networking.ip' => '192.0.2.1', 'facts.os.family' => 'Debian' },
            { 'certname' => 'c.example.com', 'facts.networking.ip' => '192.0.2.2', 'facts.os.family' => 'Debian' },
          ]
        end

        it 'leaves it out of the host map' do
          map = JSON.parse(catalogue.resource('file', "#{dir}/scan-hosts.json")[:content])
          expect(map).to eq('192.0.2.2' => 'c.example.com')
        end
      end

      context 'with extra targets' do
        let(:extra) do
          { 'Network gear' => { 'hosts' => { 'switch' => '198.51.100.2', 'nas' => '198.51.100.1' }, 'start' => '20260911T160000Z' },
            'Printers'     => { 'hosts' => { 'printer' => '198.51.100.9' }, 'max_hosts' => 1 } }
        end
        let(:params) do
          { 'scan_schedule_enabled' => true, 'scan_extra_targets' => extra, 'scan_ssh_private_key' => sensitive('KEY'),
            'scan_observer_user' => 'reader', 'scan_observer_password' => sensitive('RO') }
        end
        let(:by_name) { ->(kind, name) { state[kind].find { |x| x['name'] == name } } }

        it { is_expected.to compile.with_all_deps }

        it 'scans each group without a login, named so a new device is noticed' do
          expect(by_name.call('targets', 'Extra: Network gear')).to include(
            'hosts' => ['198.51.100.1', '198.51.100.2'], 'members' => { 'nas' => '198.51.100.1', 'switch' => '198.51.100.2' },
            'ssh_credential' => nil, 'smb_credential' => nil
          )
        end

        it 'hides them from the observer, who still sees the Puppet nodes' do
          expect(by_name.call('tasks', 'Extra: Network gear')['observers']).to eq([])
          expect(by_name.call('tasks', 'Puppet: Debian')['observers']).to eq(['reader'])
        end

        it 'gives each group its own weekly start and host limit' do
          expect(by_name.call('tasks', 'Extra: Network gear')).to include('schedule' => 'Extra: weekly Network gear', 'max_hosts' => 2)
          expect(by_name.call('tasks', 'Extra: Printers')['max_hosts']).to eq(1)
          expect(by_name.call('schedules', 'Extra: weekly Network gear')['icalendar']).to match(%r{^DTSTART:20260911T160000Z$})
          expect(by_name.call('schedules', 'Extra: weekly Network gear')['icalendar']).to match(%r{^UID:puppet-greenbone-extra-network-gear$})
          expect(by_name.call('schedules', 'Extra: weekly Printers')['icalendar']).to match(%r{^DTSTART:20260912T220000Z$})
        end

        it 'keeps them out of the host map' do
          is_expected.to contain_file("#{dir}/scan-hosts.json").without_content(%r{198\.51\.100})
        end
      end

      { 'a subnet' => { 'lan' => '198.51.100.0/24' }, 'a name with a space' => { 'my nas' => '198.51.100.1' }, 'no hosts' => {} }.each do |desc, hosts|
        context "with extra targets holding #{desc}" do
          let(:params) { { 'scan_extra_targets' => { 'Bad' => { 'hosts' => hosts } } } }

          it { is_expected.to compile.and_raise_error(%r{scan_extra_targets}) }
        end
      end

      context 'with only the Windows start moved in Hiera' do
        let(:hiera_config) { 'spec/fixtures/hiera_schedule/hiera.yaml' }

        it 'moves Windows and keeps the other defaults' do
          starts = state['schedules'].to_h { |s| [s['name'], s['icalendar'][%r{DTSTART:(\S+)}, 1]] }
          expect(starts).to eq('Puppet: weekly Debian' => '20260912T180000Z', 'Puppet: weekly RedHat' => '20260912T160000Z',
                               'Puppet: weekly Windows' => '20261110T130000Z')
        end
      end

      # Reconciler digests hash these. A change here recreates objects in gvmd on
      # every existing install, so it has to be deliberate.
      context 'with everything set, pinning the state shape' do
        let(:params) do
          {
            'admin_password' => sensitive('s3cret'),
            'scan_ssh_private_key' => sensitive('KEY'),
            'scan_windows_password' => sensitive('PW'),
            'scan_purge' => true,
            'scan_schedule_enabled' => true,
            'scan_observer_user' => 'reader',
            'scan_observer_password' => sensitive('RO'),
          }
        end

        it 'keeps the Debian target' do
          expect(state['targets'][0]).to eq('name' => 'Puppet: Debian', 'hosts' => ['192.0.2.1'], 'alive_test' => 'Consider Alive',
                                            'ssh_credential' => 'Puppet: SSH openvas', 'ssh_port' => 22, 'smb_credential' => nil,
                                            'members' => { 'a.example.com' => '192.0.2.1' })
        end

        it 'keeps the Windows target' do
          expect(state['targets'][2]).to eq('name' => 'Puppet: Windows', 'hosts' => ['192.0.2.3'], 'alive_test' => 'Consider Alive',
                                            'ssh_credential' => nil, 'ssh_port' => 22, 'smb_credential' => 'Puppet: SMB openvas',
                                            'members' => { 'w.example.com' => '192.0.2.3' })
        end

        it 'keeps the task' do
          expect(state['tasks'][0]).to eq('name' => 'Puppet: Debian', 'target' => 'Puppet: Debian', 'schedule' => 'Puppet: weekly Debian',
                                          'max_hosts' => 20, 'max_checks' => 4, 'observers' => ['reader'])
        end

        it 'keeps the credentials' do
          expect(state['credentials']).to eq([
                                               { 'name' => 'Puppet: SSH openvas', 'type' => 'usk', 'login' => 'openvas', 'private_key' => 'KEY' },
                                               { 'name' => 'Puppet: SMB openvas', 'type' => 'up', 'login' => 'openvas', 'password' => 'PW' },
                                             ])
        end

        it 'keeps the schedule' do
          expect(state['schedules'][0]).to eq(
            'name' => 'Puppet: weekly Debian', 'timezone' => 'UTC',
            'icalendar' => "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//puppet//greenbone//EN\nBEGIN:VEVENT\nDTSTART:20260912T180000Z\n" \
                           "DURATION:PT0S\nRRULE:FREQ=WEEKLY\nUID:puppet-greenbone-debian\nDTSTAMP:20260915T000000Z\nEND:VEVENT\nEND:VCALENDAR"
          )
        end

        it 'creates the observer' do
          expect(state['users']).to eq([{ 'name' => 'reader', 'role' => 'Observer', 'password' => 'RO' }])
        end

        it 'scans new hosts' do
          expect(state['new_host_scan']).to be(true)
        end

        context 'with scan_new_hosts off' do
          let(:params) { super().merge('scan_new_hosts' => false) }

          it { expect(state['new_host_scan']).to be(false) }
        end

        it 'starts a lost scan again' do
          expect(state['retry']).to be(true)
        end

        context 'with scan_retry off' do
          let(:params) { super().merge('scan_retry' => false) }

          it { expect(state['retry']).to be(false) }
        end
      end

      context 'with two hosts in a family, answered out of order' do
        let(:rows) do
          [
            { 'certname' => 'z.example.com', 'facts.networking.ip' => '192.0.2.1', 'facts.os.family' => 'Debian' },
            { 'certname' => 'a.example.com', 'facts.networking.ip' => '192.0.2.9', 'facts.os.family' => 'Debian' },
          ]
        end

        it 'lists the members by certname, so the state does not churn' do
          expect(state['targets'][0]['members'].to_a).to eq([['a.example.com', '192.0.2.9'], ['z.example.com', '192.0.2.1']])
        end
      end

      # Windows members of a domain log in over SMB as a domain account, while
      # SSH keeps scan_login. A filter splits Windows hosts, so only the
      # matching ones are ever offered that credential.
      context 'with scan_windows_login unset' do
        let(:params) { { 'scan_windows_password' => sensitive('PW') } }

        it 'logs in over SMB as scan_login, as before' do
          expect(state['credentials']).to eq([{ 'name' => 'Puppet: SMB openvas', 'type' => 'up', 'login' => 'openvas', 'password' => 'PW' }])
          expect(state['targets'].map { |t| t['name'] }).to eq(['Puppet: Debian', 'Puppet: RedHat', 'Puppet: Windows'])
        end
      end

      context 'with scan_windows_login set' do
        let(:params) do
          { 'scan_ssh_private_key' => sensitive('KEY'), 'scan_windows_password' => sensitive('PW'),
            'scan_windows_login' => 'ALBATROSSFLAVOUR\\svc-lab-scan' }
        end

        it 'logs in over SMB as that account, and over SSH as scan_login' do
          expect(state['credentials']).to eq([
                                               { 'name' => 'Puppet: SSH openvas', 'type' => 'usk', 'login' => 'openvas', 'private_key' => 'KEY' },
                                               { 'name' => 'Puppet: SMB ALBATROSSFLAVOUR\\svc-lab-scan', 'type' => 'up',
                                                 'login' => 'ALBATROSSFLAVOUR\\svc-lab-scan', 'password' => 'PW' },
                                             ])
          expect(state['targets'][2]['smb_credential']).to eq('Puppet: SMB ALBATROSSFLAVOUR\\svc-lab-scan')
        end

        it 'keeps the password Sensitive in the catalogue until the state file renders it' do
          is_expected.to contain_class('openvas').with_scan_windows_password(sensitive('PW'))
        end
      end

      context 'with scan_windows_smb_filter set' do
        let(:rows) do
          [
            { 'certname' => 'a.example.com', 'facts.networking.ip' => '192.0.2.1', 'facts.os.family' => 'Debian' },
            { 'certname' => 'm.example.com', 'facts.networking.ip' => '192.0.2.4', 'facts.os.family' => 'windows' },
            { 'certname' => 'w.example.com', 'facts.networking.ip' => '192.0.2.3', 'facts.os.family' => 'windows' },
          ]
        end
        let(:members) { [{ 'certname' => 'm.example.com' }] }
        let(:pre_condition) do
          <<~PP
            function node_encrypt::secret($data) { $data }
            function puppetdb_query(String $query) {
              if $query =~ /ad_domain_role/ { #{members.inspect} } else { #{rows.inspect} }
            }
          PP
        end
        let(:params) do
          { 'scan_windows_password' => sensitive('PW'), 'scan_windows_login' => 'ALBATROSSFLAVOUR\\svc-lab-scan',
            'scan_windows_smb_filter' => 'facts.ad_domain_role = 3', 'scan_schedule_enabled' => true }
        end

        it 'splits Windows into an authenticated target for the matching hosts and an unauthenticated one for the rest' do
          windows = state['targets'].select { |t| t['name'].start_with?('Puppet: Windows') }
          expect(windows).to eq([
                                  { 'name' => 'Puppet: Windows', 'hosts' => ['192.0.2.4'], 'alive_test' => 'Consider Alive',
                                    'ssh_credential' => nil, 'ssh_port' => 22, 'smb_credential' => 'Puppet: SMB ALBATROSSFLAVOUR\\svc-lab-scan',
                                    'members' => { 'm.example.com' => '192.0.2.4' } },
                                  { 'name' => 'Puppet: Windows unauthenticated', 'hosts' => ['192.0.2.3'], 'alive_test' => 'Consider Alive',
                                    'ssh_credential' => nil, 'ssh_port' => 22, 'smb_credential' => nil,
                                    'members' => { 'w.example.com' => '192.0.2.3' } },
                                ])
        end

        it 'gives each Windows target a task on the weekly Windows schedule' do
          windows = state['tasks'].select { |t| t['name'].start_with?('Puppet: Windows') }
          expect(windows.map { |t| [t['name'], t['target'], t['schedule']] }).to eq([
                                                                                      ['Puppet: Windows', 'Puppet: Windows', 'Puppet: weekly Windows'],
                                                                                      ['Puppet: Windows unauthenticated', 'Puppet: Windows unauthenticated', 'Puppet: weekly Windows'],
                                                                                    ])
        end

        it 'asks PuppetDB for the active Windows nodes the filter matches' do
          expect(state['targets'].map { |t| t['name'] }).to include('Puppet: Windows')
          is_expected.to compile
        end

        context 'when no Windows node matches' do
          let(:members) { [] }

          it 'scans every Windows host unauthenticated, and has no authenticated target' do
            expect(state['targets'].map { |t| [t['name'], t['smb_credential']] }).to include(['Puppet: Windows unauthenticated', nil])
            expect(state['targets'].map { |t| t['name'] }).not_to include('Puppet: Windows')
          end
        end

        context 'when PuppetDB cannot answer the filter' do
          let(:members) { {} }

          it 'offers the SMB credential to no host' do
            expect(state['targets'].map { |t| t['smb_credential'] }.compact).to eq([])
          end
        end
      end

      context 'with scan_windows_smb_filter unset' do
        let(:params) { { 'scan_windows_password' => sensitive('PW') } }

        it 'keeps one Windows target, as before' do
          expect(state['targets'].map { |t| t['name'] }.grep(%r{Windows})).to eq(['Puppet: Windows'])
        end
      end
    end
  end
end
