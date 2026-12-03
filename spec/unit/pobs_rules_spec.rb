# frozen_string_literal: true

require 'spec_helper'
require 'fileutils'
require 'open3'
require 'tmpdir'
require 'yaml'

describe 'the Puppet Observability plugin rules' do
  let(:rules) { YAML.safe_load_file(File.expand_path('../../files/pobs/rules.yaml', __dir__)) }
  let(:alerts) { rules.values.reduce(:merge) }

  it 'writes each description as the eight runbook sections, in order' do
    sections = ['What is wrong', 'Risk', 'Severity and why', 'When to act', 'What to do', 'Finding the rest', 'Escalate', 'Known noise']
    alerts.each do |name, rule|
      expect(rule['annotations']['description'].scan(%r{^\*\*(.+)\*\*$}).flatten).to eq(sections), name
    end
  end

  # Annotations are left out, so the cases only pin when an alert fires.
  def promtool_rules
    groups = rules.map do |group, defs|
      { 'name' => group, 'rules' => defs.map { |name, rule| rule.slice('expr', 'for', 'labels').merge('alert' => name) } }
    end
    YAML.dump('groups' => groups)
  end

  it 'passes the promtool cases' do
    Dir.mktmpdir('pobs-rules') do |dir|
      File.write(File.join(dir, 'rules.yaml'), promtool_rules)
      FileUtils.cp(File.expand_path('../pobs/scans.yaml', __dir__), dir)
      out, status = Open3.capture2e('promtool', 'test', 'rules', 'scans.yaml', chdir: dir)
      expect(status).to be_success, out
    end
  end
end
