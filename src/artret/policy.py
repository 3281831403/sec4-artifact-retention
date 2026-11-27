"""Retention policy primitives for build artifact stores."""

DAY_SECONDS = 86400


def parse_policy(policy):
    """Normalize a retention policy mapping."""
    if not isinstance(policy, dict):
        policy = {}
    try:
        retention_days = int(policy.get("retention_days", 0))
    except (TypeError, ValueError):
        retention_days = 0
    reference_rule = policy.get("reference_rule") or ""
    return {
        "retention_days": retention_days,
        "reference_rule": str(reference_rule),
    }


def check_referenced(artifact, refs):
    """Return whether an artifact is referenced by any consumer."""
    if not isinstance(refs, dict):
        return False
    artifact_id = str(artifact.get("id", ""))
    for key, consumers in refs.items():
        if consumers and artifact_id.startswith(str(key)):
            return True
    return False


def check_age(artifact, now, policy):
    """Return whether an artifact is old enough to be considered."""
    retention_days = int(policy.get("retention_days", 0))
    if retention_days <= 0:
        return True
    created_at = artifact.get("created_at", now)
    return (now - created_at) >= retention_days * DAY_SECONDS


def check_latest(artifact, versions):
    """Return whether the artifact is the newest of its versions."""
    if not versions:
        return True
    highest = max(int(other.get("version", 0)) for other in versions)
    return int(artifact.get("version", 0)) == highest


def plan(artifacts, refs, now, policy):
    """Build a deletion plan for the supplied artifacts."""
    normalized = parse_policy(policy)
    keep = []
    candidates = []
    for artifact in artifacts:
        if check_age(artifact, now, normalized):
            candidates.append(artifact.get("id"))
        else:
            keep.append(artifact.get("id"))
    return {
        "delete": candidates,
        "batches": [candidates] if candidates else [],
        "keep": keep,
        "candidates": candidates,
        "max_delete": normalized.get("max_delete", 0),
    }


def purge(store, plan, now):
    """Remove planned artifacts from a store."""
    delete = list(plan.get("delete", []) or [])
    delete_set = set(delete)
    remaining = [
        artifact
        for artifact in store.get("artifacts", [])
        if artifact.get("id") not in delete_set
    ]
    store["artifacts"] = remaining
    return {"deleted": delete, "remaining": len(remaining)}


def validate_policy(policy):
    """Return a list of problems found in a retention policy."""
    if not isinstance(policy, dict):
        policy = {}
    problems = []
    try:
        retention_days = int(policy.get("retention_days", 0))
    except (TypeError, ValueError):
        retention_days = 0
    try:
        max_delete = int(policy.get("max_delete", 0))
    except (TypeError, ValueError):
        max_delete = 0
    if retention_days <= 0:
        problems.append("retention_days must be a positive number of days")
    if max_delete <= 0:
        problems.append("max_delete must be a positive batch size")
    return problems


def retention_batch(repos, now, policy):
    """Build retention plans for several repositories."""
    names = list(repos or {})
    if not names:
        return {}
    first = repos[names[0]]
    shared = plan(first.get("artifacts", []), first.get("refs", {}), now, policy)
    return {name: shared for name in names}