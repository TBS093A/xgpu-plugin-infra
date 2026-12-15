from test_template_runner import CLUSTER

from xgpu_infra import resource_graph, workloads


def test_graph_orders_dependencies_and_isolates_consumers():
    worker = CLUSTER["pools"][1]
    definition = {
        **CLUSTER,
        "provider": "aws",
        "design": {
            "mode": "nat",
            "cidr": "10.0.0.0/16",
            "subnet": "10.0.0.0/20",
            "edge": "10.0.16.0/24",
        },
        "pools": [*CLUSTER["pools"], dict(worker, slot=3, consumer="artex")],
    }
    pins = workloads.resolve(definition, "https://collector.example.com")
    graph = resource_graph.build(definition, pins)
    ids = [node["id"] for node in graph["nodes"]]
    links = {(edge["from"], edge["to"]) for edge in graph["edges"]}
    assert len(ids) == len(set(ids))
    assert all(ids.index(a) < ids.index(b) for a, b in links)
    assert {
        ("edge", "nat"),
        ("nat", "pool3"),
        ("pool3", "cluster"),
        ("cluster", "worker/infra.agent"),
        ("worker/infra.agent", "worker/infra.collector"),
        ("pool3/infra.nvidia", "pool3/infra.toolkit"),
    } <= links
    assert "pool3/infra.agent" not in ids
    definition["pools"].reverse()
    assert graph == resource_graph.build(definition, pins)
