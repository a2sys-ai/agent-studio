from studio.core.config import Settings
from studio.services import execution_clusters

PROD = {
    "name": "agent-studio-prod",
    "endpoint": "gke-x.asia-northeast3.gke.goog",
    "max_workflow_runs": 50,
    "harbor_gke_project": "example-project",
    "harbor_gke_region": "us-central1",
    "harbor_gke_cluster": "agent-studio-prod",
    "max_total_concurrent_trials": 100,
}


def settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_names_put_in_cluster_first():
    assert execution_clusters.names(settings(execution_clusters=[PROD])) == [
        "in-cluster",
        "agent-studio-prod",
    ]
