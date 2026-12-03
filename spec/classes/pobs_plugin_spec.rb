# frozen_string_literal: true

require 'spec_helper'

describe 'openvas::pobs_plugin' do
  # The observability module is private, so its define is stubbed.
  let(:pre_condition) { 'define observability::plugin ($source, $ensure) { }' }

  it { is_expected.to compile.with_all_deps }
  it { is_expected.to contain_observability__plugin('openvas').with(ensure: 'present', source: 'openvas/pobs') }

  context 'with ensure absent' do
    let(:params) { { 'ensure' => 'absent' } }

    it { is_expected.to contain_observability__plugin('openvas').with_ensure('absent') }
  end
end
