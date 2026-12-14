# Phase 8 repository migration

A local developer submits files or a ZIP, inspects a source-bound dependency plan, and requests a bounded migration. The service preserves the original snapshot, processes dependencies before their consumers, stages strongly connected components atomically, and exports a reviewable patch, ZIP, and evidence reports. It supports Python 2 and JavaScript within documented local module and sandbox boundaries. Unknown imports and verification gaps remain explicit.
