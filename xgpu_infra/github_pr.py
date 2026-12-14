def open_pr(api, repo, branch, pid, plan):
    head = f"feat/xgpu-p{pid}-{plan['digest'][:16]}"
    existing = api(
        "GET",
        "pulls",
        params={
            "state": "open",
            "head": repo.split("/")[0] + ":" + head,
            "base": branch,
        },
    )
    if existing:
        return existing[0]["number"]
    base = api("GET", "commits/" + branch)
    tree = api(
        "POST",
        "git/trees",
        json={
            "base_tree": base["commit"]["tree"]["sha"],
            "tree": [
                {"path": p, "mode": "100644", "type": "blob", "content": v}
                for p, v in plan["files"].items()
            ],
        },
    )
    if tree["sha"] == base["commit"]["tree"]["sha"]:
        raise ValueError("Repository already matches the design")
    title = f"Infra · {plan['root']} · {plan['version']}"
    commit = api(
        "POST",
        "git/commits",
        json={"message": title, "tree": tree["sha"], "parents": [base["sha"]]},
    )
    api("POST", "git/refs", json={"ref": "refs/heads/" + head, "sha": commit["sha"]})
    return api(
        "POST",
        "pulls",
        json={
            "base": branch,
            "head": head,
            "title": title,
            "draft": True,
            "body": "Review generated HCL and validation workflows. No automatic apply. Bundle "
            + plan["digest"],
        },
    )["number"]
