"""Collect GitHub.com PR review evidence without judging merge readiness."""

import argparse
import json
import re
import subprocess

THREADS = """
query($owner:String!, $repo:String!, $number:Int!, $endCursor:String) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid
      reviewThreads(first:100, after:$endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { id isResolved isOutdated comments(first:1) {
          totalCount nodes { url author { login } }
        } }
      }
    }
  }
}
"""


def api(*args):
    return json.loads(
        subprocess.check_output(
            ["gh", "api", "--hostname", "github.com", *args], text=True
        )
    )


def collect(repo, number):
    owner, name = repo.split("/")
    prefix = f"repos/{repo}"
    path = f"{prefix}/pulls/{number}"
    pr = api(path)
    head = pr["head"]["sha"]
    pages = api(
        "graphql",
        "--paginate",
        "--slurp",
        "-f",
        f"query={THREADS}",
        "-f",
        f"owner={owner}",
        "-f",
        f"repo={name}",
        "-F",
        f"number={number}",
    )
    unresolved = []
    if not pages:
        raise ValueError("Missing review thread data")
    for page in pages:
        current = page["data"]["repository"]["pullRequest"]
        if current["headRefOid"] != head:
            raise ValueError("Head changed while reading threads. Collect again.")
        for thread in current["reviewThreads"]["nodes"]:
            if thread["isResolved"]:
                continue
            comments = thread["comments"]
            first = next(iter(comments["nodes"]), {})
            unresolved.append(
                {
                    "id": thread["id"],
                    "outdated": thread["isOutdated"],
                    "comments": comments["totalCount"],
                    "author": (first.get("author") or {}).get("login"),
                    "url": first.get("url"),
                }
            )
    reviews = [
        {
            "login": (review["user"] or {}).get("login"),
            "state": review["state"],
            "submitted": review.get("submitted_at"),
            "commit": review.get("commit_id"),
            "on_head": review.get("commit_id") == head,
            "url": review["html_url"],
        }
        for page in api("--paginate", "--slurp", f"{path}/reviews?per_page=100")
        for review in page
    ]
    checks = [
        {
            "name": check["name"],
            "app_id": (check["app"] or {}).get("id"),
            "status": check["status"],
            "conclusion": check["conclusion"],
            "url": check["html_url"],
        }
        for page in api(
            "--paginate", "--slurp", f"{prefix}/commits/{head}/check-runs?per_page=100"
        )
        for check in page["check_runs"]
    ]
    latest = api(path)
    if latest["head"]["sha"] != head or latest["base"]["ref"] != pr["base"]["ref"]:
        raise ValueError("PR changed during collection. Collect again.")
    return {
        "url": latest["html_url"],
        "head": head,
        "base": latest["base"]["ref"],
        "state": latest["state"],
        "draft": latest["draft"],
        "reviews": reviews,
        "unresolved_count": len(unresolved),
        "unresolved": unresolved,
        "head_check_runs": checks,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", help="OWNER/REPO")
    parser.add_argument("number", type=int)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", args.repo) or args.number < 1:
        parser.error("Expected OWNER/REPO and a positive PR number")
    try:
        print(json.dumps(collect(args.repo, args.number), indent=2))
    except (
        subprocess.CalledProcessError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        parser.exit(
            1,
            f"Could not collect complete evidence ({type(exc).__name__}). Check access and retry.\n",
        )
