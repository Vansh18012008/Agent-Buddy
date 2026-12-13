# Phase 8: Additional Language Plugin (Go) & Local Graph Viewer

## Status

Implemented and unit-tested (`tests/test_go_plugin_and_viewer.py`); not yet evaluated on a large external Go repository.

## Deliverables

- **Go Plugin ([agent_buddy/plugins/go_plugin.py](agent_buddy/plugins/go_plugin.py)):** Tree-sitter Go extractor for packages, imports, structs, interfaces, methods, functions, static/dynamic calls, and `_test.go` `Test*` nodes.
- **Local HTTP Graph Viewer ([agent_buddy/viewer.py](agent_buddy/viewer.py)):** `agent-buddy view <db>` serving an HTML explorer and `/api/graph` JSON endpoint with XSS escaping and `404` handling.
- **Tests:** `test_go_plugin_structs_methods_imports_calls_and_tests` and `test_viewer_http_endpoints` / `test_viewer_404_and_xss_escaping` pass in `pytest`.
