"""Public retention behaviour tests."""

from artret.policy import (
    check_age,
    check_referenced,
    parse_policy,
    plan,
    retention_batch,
)

DAY = 86400
NOW = 1_700_000_000
OLD = NOW - 40 * DAY
POLICY = {
    "retention_days": 30,
    "max_delete": 2,
    "reference_rule": "keep referenced artifacts",
}


def artifact(artifact_id, name, version, created_at):
    return {
        "id": artifact_id,
        "name": name,
        "version": version,
        "created_at": created_at,
    }


def test_parse_policy_keeps_days_limit_and_rule():
    parsed = parse_policy(
        {
            "retention_days": 30,
            "max_delete": 4,
            "reference_rule": "keep referenced artifacts",
        }
    )
    assert parsed["retention_days"] == 30
    assert parsed["max_delete"] == 4
    assert parsed["reference_rule"] == "keep referenced artifacts"


def test_check_referenced_matches_exact_artifact_ids():
    refs = {"svc-1": ["production"]}
    assert check_referenced({"id": "svc-1"}, refs) is True
    assert check_referenced({"id": "svc-10"}, refs) is False


def test_check_age_uses_the_retention_window():
    old = {"id": "a1", "created_at": NOW - 40 * DAY}
    young = {"id": "a2", "created_at": NOW - 5 * DAY}
    assert check_age(old, NOW, POLICY) is True
    assert check_age(young, NOW, POLICY) is False
    zero_days = dict(POLICY, retention_days=0)
    assert check_age(old, NOW, zero_days) is False


def test_plan_keeps_referenced_and_latest_artifacts():
    artifacts = [
        artifact("a1", "app", 1, OLD),
        artifact("a2", "app", 2, OLD),
        artifact("a3", "app", 3, OLD),
        artifact("a4", "worker", 1, NOW - 2 * DAY),
    ]
    plan_result = plan(artifacts, {"a1": ["production"]}, NOW, POLICY)
    assert plan_result["delete"] == ["a2"]
    assert "a1" in plan_result["keep"]
    assert "a3" in plan_result["keep"]


def test_batch_plans_each_repository_independently():
    repos = {
        "repo-a": {
            "artifacts": [
                artifact("a1", "app", 1, OLD),
                artifact("a2", "app", 2, OLD),
            ],
            "refs": {},
        },
        "repo-b": {
            "artifacts": [
                artifact("b1", "app", 1, OLD),
                artifact("b2", "app", 2, OLD),
            ],
            "refs": {},
        },
    }
    result = retention_batch(repos, NOW, POLICY)
    assert result["repo-a"]["delete"] == ["a1"]
    assert result["repo-b"]["delete"] == ["b1"]