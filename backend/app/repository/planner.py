"""Dependency edges point from consumers to their prerequisites."""

from collections import Counter
from hashlib import sha256
import json
from time import monotonic

import networkx as nx

from app.repository.ingestion import Snapshot
from app.repository.models import Analysis, Batch, Impact, Plan
from app.repository.scanner import dependencies, manifest_packages, scan_file


def graph_for(analysis):
    graph = nx.DiGraph()
    graph.add_nodes_from(file.path for file in analysis.files if file.language)
    graph.add_edges_from((edge.source, edge.target) for edge in analysis.dependencies if edge.status == "local")
    return graph


def _components(graph):
    groups = sorted((tuple(sorted(group)) for group in nx.strongly_connected_components(graph)))
    dag = nx.condensation(graph, scc=[set(group) for group in groups])
    order = list(nx.lexicographical_topological_sort(dag.reverse(), key=lambda key: groups[key]))
    return groups, dag.reverse(), order


def analyze_snapshot(repository_id: str, snapshot: Snapshot) -> Analysis:
    start = monotonic()
    packages = manifest_packages(snapshot.files)
    scanned = [(scan_file(path, source)) for path, source in sorted(snapshot.files.items())]
    files = [item for item, _ in scanned]
    edges = [edge for file, root in scanned if root is not None
             for edge in dependencies(file.path, root, file.language, snapshot.files, packages)]
    by_language, by_rule, by_severity = Counter(), Counter(), Counter()
    for file in files:
        for finding in file.findings:
            by_language[file.language] += 1
            by_rule[finding.rule_id] += 1
            by_severity[finding.severity] += 1
    migrating = tuple(file.path for file in files if file.kind in {"source", "package"}
                      and (file.findings or file.semantic_review))
    result = Analysis(
        repository_id=repository_id, source_sha256=snapshot.source_sha256,
        total_files=len(files) + len(snapshot.excluded), supported_source_files=sum(f.language is not None for f in files),
        files_requiring_migration=migrating,
        files_without_detected_issues=tuple(f.path for f in files if f.language and not f.findings and not f.semantic_review),
        excluded=snapshot.excluded, unsupported_files=tuple(f.path for f in snapshot.excluded if f.reason.startswith("Unsupported")),
        files=files, dependencies=edges, impacts=(), findings_by_language=dict(by_language),
        findings_by_rule=dict(by_rule), findings_by_severity=dict(by_severity),
        manifests=tuple(f.path for f in files if f.kind == "manifest"), duration_s=0,
    )
    graph = graph_for(result)
    group, _, _ = _components(graph)
    cycles = {path for cluster in group if len(cluster) > 1 or graph.has_edge(cluster[0], cluster[0]) for path in cluster}
    uncertain = {edge.source for edge in edges if edge.status in {"unresolved", "external", "dynamic"}}
    tests = {f.path for f in files if f.kind == "test"}
    impacts = []
    for file in files:
        if not file.language:
            continue
        direct = tuple(sorted(set(graph.predecessors(file.path)) - {file.path}))
        transitive = tuple(sorted(nx.ancestors(graph, file.path) - {file.path}))
        cyclic = file.path in cycles
        reasons = []
        if cyclic:
            reasons.append("Participates in a circular dependency.")
        if len(direct) > 1:
            reasons.append("Shared dependency with multiple direct consumers.")
        if file.path in uncertain:
            reasons.append("Has unresolved, dynamic, or external imports.")
        if file.exports and transitive:
            reasons.append("Public bindings have downstream consumers.")
        if file.findings or file.semantic_review:
            reasons.append("Has detected legacy or semantic review findings.")
        reasons.append("A test module imports this dependency." if tests.intersection(transitive)
                       else "No statically linked test module was found.")
        impacts.append(Impact(
            path=file.path, direct_dependents=direct, transitive_dependents=transitive,
            cycle=cyclic, risk="high" if cyclic or len(direct) > 1 or file.path in uncertain
            else "medium" if transitive or file.findings or file.semantic_review else "low", reasons=reasons,
        ))
    return result.model_copy(update={"impacts": tuple(impacts), "duration_s": round(monotonic() - start, 4)})


def create_plan(analysis: Analysis) -> Plan:
    graph = graph_for(analysis)
    groups, dag, ordered = _components(graph)
    sequence = {key: i + 1 for i, key in enumerate(ordered)}
    changed = set(analysis.files_requiring_migration)
    batches = tuple(Batch(
        id=sequence[key], files=groups[key], migrate=tuple(path for path in groups[key] if path in changed),
        depends_on=tuple(sorted(sequence[parent] for parent in dag.predecessors(key))),
        cyclic=len(groups[key]) > 1 or graph.has_edge(groups[key][0], groups[key][0]),
    ) for key in ordered)
    impacted = changed | {path for item in analysis.impacts if item.path in changed for path in item.transitive_dependents}
    warnings = tuple(
        f"{edge.source}:{edge.line} {edge.status} {edge.reference}" for edge in analysis.dependencies
        if edge.status in {"unresolved", "dynamic", "external"}
    )
    layers = tuple(tuple(sorted(sequence[key] for key in layer)) for layer in nx.topological_generations(dag))
    data = Plan(
        plan_id="", repository_id=analysis.repository_id, source_sha256=analysis.source_sha256, batches=batches,
        order=tuple(path for batch in batches for path in batch.files), parallel_layers=layers,
        migration_files=tuple(path for batch in batches for path in batch.migrate), affected_files=tuple(sorted(impacted)),
        cycles=tuple(batch.files for batch in batches if batch.cyclic), dependencies=analysis.dependencies,
        impacts=analysis.impacts, workload={"files": len(changed), "affected": len(impacted),
            "legacy_findings": sum(analysis.findings_by_rule.values()), "dependency_edges": graph.number_of_edges()},
        required_verification=("Target syntax and stable module interfaces", "Applicable repository tests and original behavior replay"),
        warnings=warnings,
    )
    digest = sha256(json.dumps(data.model_dump(mode="json", exclude={"plan_id"}), sort_keys=True).encode()).hexdigest()
    return data.model_copy(update={"plan_id": digest})
