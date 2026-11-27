"""Retention policy primitives for build artifact stores.

Invariants enforced by :func:`plan` and :func:`purge`:

* an artifact referenced by any consumer is never cleaned up;
* the newest version of every artifact name is always retained;
* a single cleanup run never deletes more than ``max_delete`` artifacts;
* every deletion performed by :func:`purge` is recorded in an audit log.
"""

DAY_SECONDS = 86400


def _as_int(value, default=0):
    """Best-effort integer coercion that never raises on bad data."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_policy(policy):
    """Normalize a retention policy mapping."""
    if not isinstance(policy, dict):
        policy = {}
    retention_days = _as_int(policy.get("retention_days", 0))
    max_delete = _as_int(policy.get("max_delete", 0))
    reference_rule = policy.get("reference_rule") or ""
    return {
        "retention_days": retention_days,
        "max_delete": max_delete,
        "reference_rule": str(reference_rule),
    }


def check_referenced(artifact, refs):
    """Return whether an artifact is referenced by any consumer.

    Matching is exact on the artifact id. A reference key only counts when
    it carries at least one consumer, so empty consumer lists do not pin an
    artifact. A prefix match is intentionally not used: ``svc-1`` must not
    pin ``svc-10``.
    """
    if not isinstance(refs, dict):
        return False
    artifact_id = str(artifact.get("id", ""))
    for key, consumers in refs.items():
        if consumers and artifact_id == str(key):
            return True
    return False


def check_age(artifact, now, policy):
    """Return whether an artifact is old enough to be considered.

    A non-positive ``retention_days`` disables age-based cleanup, so such
    policies never make an artifact eligible for deletion.
    """
    retention_days = _as_int(policy.get("retention_days", 0))
    if retention_days <= 0:
        return False
    created_at = artifact.get("created_at")
    if created_at is None:
        created_at = now
    try:
        age = now - created_at
    except TypeError:
        return False
    return age >= retention_days * DAY_SECONDS


def _group_key(artifact):
    """Grouping key: artifacts of the same name are versioned together."""
    name = artifact.get("name")
    if name is None:
        return ("id", str(artifact.get("id", "")))
    return ("name", str(name))


def check_latest(artifact, versions):
    """Return whether the artifact is the newest version among ``versions``.

    ``versions`` is the set of artifacts belonging to the same artifact name.
    On a version tie every tied artifact is treated as latest, so deletion
    can never remove every copy of the newest build.
    """
    if not versions:
        return True
    highest = max(_as_int(other.get("version", 0)) for other in versions)
    return _as_int(artifact.get("version", 0)) == highest


def plan(artifacts, refs, now, policy):
    """Build a deletion plan for the supplied artifacts.

    An artifact becomes a deletion candidate only when all of the following
    hold: it is older than the retention window, no consumer references it,
    and it is not the newest version of its artifact name. Candidates are
    handled oldest first, and at most ``max_delete`` of them are actually
    deleted in this run; the rest stay in ``candidates`` / ``keep`` for a
    later run. Each repository is planned independently by the caller via
    :func:`retention_batch`.
    """
    normalized = parse_policy(policy)
    max_delete = normalized["max_delete"]

    artifacts = list(artifacts or [])

    # Newest version per artifact name, so the latest build of every name is
    # always retained even when several names share a repository.
    groups = {}
    for index, artifact in enumerate(artifacts):
        groups.setdefault(_group_key(artifact), []).append(artifact)
    latest_versions = {
        key: max(_as_int(a.get("version", 0)) for a in members)
        for key, members in groups.items()
    }

    keep = []
    candidates = []
    for index, artifact in enumerate(artifacts):
        artifact_id = artifact.get("id")
        is_old = check_age(artifact, now, normalized)
        is_referenced = check_referenced(artifact, refs)
        is_latest = (
            _as_int(artifact.get("version", 0))
            == latest_versions[_group_key(artifact)]
        )
        if is_old and not is_referenced and not is_latest:
            candidates.append(
                {
                    "id": artifact_id,
                    "created_at": artifact.get("created_at", now),
                    "index": index,
                }
            )
        else:
            keep.append(artifact_id)

    # Oldest artifacts are cleaned first; original order breaks ties so the
    # plan is deterministic for equal timestamps.
    candidates.sort(key=lambda item: (item["created_at"], item["index"]))
    candidate_ids = [item["id"] for item in candidates]

    if max_delete > 0:
        delete_ids = candidate_ids[:max_delete]
        batches = [
            candidate_ids[offset : offset + max_delete]
            for offset in range(0, len(candidate_ids), max_delete)
        ]
    else:
        # No cap means no deletions are permitted.
        delete_ids = []
        batches = []

    # Anything not actually deleted this run is retained (including
    # candidates held back by the max_delete cap).
    delete_set = set(delete_ids)
    keep_ids = [artifact.get("id") for artifact in artifacts if artifact.get("id") not in delete_set]

    return {
        "delete": delete_ids,
        "batches": batches,
        "keep": keep_ids,
        "candidates": candidate_ids,
        "max_delete": max_delete,
    }


def purge(store, plan, now):
    """Remove planned artifacts from a store and leave an audit trail.

    Only ids listed in ``plan['delete']`` are removed, so a plan that was
    truncated by the retention cap cannot delete more than it announced.
    Every deletion is appended to ``store['audit_log']``; the log is
    append-only across runs and never rewritten.
    """
    delete = list(plan.get("delete", []) or [])
    delete_set = set(delete)
    remaining = [
        artifact
        for artifact in store.get("artifacts", [])
        if artifact.get("id") not in delete_set
    ]
    store["artifacts"] = remaining

    audit_log = store.setdefault("audit_log", [])
    if not isinstance(audit_log, list):
        audit_log = []
        store["audit_log"] = audit_log
    for artifact_id in delete:
        audit_log.append(
            {
                "action": "delete",
                "id": artifact_id,
                "at": now,
                "reason": "retention_policy",
            }
        )

    return {
        "deleted": delete,
        "remaining": len(remaining),
        "audit": list(audit_log),
    }


def validate_policy(policy):
    """Return a list of problems found in a retention policy."""
    if not isinstance(policy, dict):
        policy = {}
    problems = []
    retention_days = _as_int(policy.get("retention_days", 0))
    max_delete = _as_int(policy.get("max_delete", 0))
    if retention_days <= 0:
        problems.append("retention_days must be a positive number of days")
    if max_delete <= 0:
        problems.append("max_delete must be a positive batch size")
    return problems


def retention_batch(repos, now, policy):
    """Build retention plans for several repositories independently.

    Each repository is planned against its own artifacts and reference set
    and receives its own ``max_delete`` budget; no ids, refs or quotas are
    shared between repositories.
    """
    result = {}
    for name, repo in (repos or {}).items():
        repo = repo or {}
        result[name] = plan(
            repo.get("artifacts", []),
            repo.get("refs", {}),
            now,
            policy,
        )
    return result
