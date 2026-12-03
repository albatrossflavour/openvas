# frozen_string_literal: true

# observability::plugin places no rules without a collector, and a declared one must publish a family. The metrics come
# from node_exporter on the scanner (openvas::metrics_file), so this one polls nothing and publishes nothing.
POBS::PluginLoader.register(
  name: 'openvas',
  contract_version: 1,
  poll: -> { {} },
  families: ->(_data, _ctx) { [] },
)
