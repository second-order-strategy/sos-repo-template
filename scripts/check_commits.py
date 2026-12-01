"""Check pull request commits (CS-04.2, CS-04.4, CS-08.2).

Every commit message names its Linear issue, except GitHub-verified Dependabot
commits on Dependabot pull requests. Commits by the sos-agents-app GitHub App
also carry an "Agent:" trailer naming the agent that acted.
"""

import json
import os
import re
import subprocess
import sys

AGENT_LOGIN = "sos-agents-app[bot]"
AGENT_NAMES = {AGENT_LOGIN, "sos-agents[bot]"}
AGENT_EMAIL = f"356798463+{AGENT_LOGIN}@users.noreply.github.com"
DEPENDABOT_LOGIN = "dependabot[bot]"
DEPENDABOT_EMAIL = f"49699333+{DEPENDABOT_LOGIN}@users.noreply.github.com"
GITHUB_COMMITTER = ("GitHub", "noreply@github.com")


def list_commits(base: str, head: str) -> list[tuple[str, str, str]]:
    """Return (sha, author name, full message) for non-merge commits in base..head."""
    out = subprocess.run(
        [
            "git",
            "log",
            "-z",
            "--no-merges",
            "--format=%H%x00%an%x00%ae%x00%cn%x00%ce%x00%B",
            f"{base}..{head}",
            "--",
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    ).stdout
    if not out:
        return []
    fields = out.removesuffix("\0").split("\0")
    commits = []
    for i in range(0, len(fields), 6):
        sha, author, email, committer, committer_email, message = fields[i : i + 6]
        if committer in AGENT_NAMES or AGENT_EMAIL in (email, committer_email):
            author = AGENT_LOGIN
        elif author == DEPENDABOT_LOGIN and (
            email != DEPENDABOT_EMAIL or (committer, committer_email) != GITHUB_COMMITTER
        ):
            # Prevent forged Git author names from matching Dependabot's identity.
            author = f"unverified:{author}"
        commits.append((sha, author, message))
    return commits


def is_verified_dependabot(sha: str) -> bool:
    """Confirm via GitHub's commit API that sha is a verified Dependabot commit.

    Inputs: 40-character commit SHA; reads PR_AUTHOR, GITHUB_REPOSITORY and GH_TOKEN.
    Outputs: True only on a dependabot[bot] PR when GitHub verifies the web-flow signature.
    Failure cases: returns False when env vars are missing/mismatched, gh fails, or the
    commit is unsigned, unverified, or authored by any identity other than dependabot[bot].
    """
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not (
        os.environ.get("PR_AUTHOR") == DEPENDABOT_LOGIN
        and os.environ.get("GH_TOKEN")
        and re.fullmatch(r"[0-9a-f]{40}", sha)
        and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
    ):
        return False
    try:
        done = subprocess.run(
            ["gh", "api", f"repos/{repo}/commits/{sha}"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    if done.returncode != 0:
        return False
    try:
        data = json.loads(done.stdout)
    except json.JSONDecodeError:
        return False
    if not isinstance(data, dict):
        return False
    return (
        (data.get("author") or {}).get("login") == DEPENDABOT_LOGIN
        and (data.get("committer") or {}).get("login") == "web-flow"
        and ((data.get("commit") or {}).get("verification") or {}).get("verified") is True
    )


def check_commit(
    author: str,
    message: str,
    team_key: str,
    *,
    dependabot_verified: bool = False,
) -> list[str]:
    """Return the problems with one commit; empty means it passes."""
    if author == DEPENDABOT_LOGIN and dependabot_verified:
        return []
    problems = []
    if not re.search(rf"\b{re.escape(team_key)}-[0-9]+\b", message):
        problems.append(f"no Linear issue ({team_key}-123) in the message")
    if author in AGENT_NAMES:
        trailers = subprocess.run(
            ["git", "-c", "trailer.agent.key=Agent", "interpret-trailers", "--parse"],
            input=message,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        if not re.search(r"^Agent: [^\s].*$", trailers, re.MULTILINE):
            problems.append("agent commit without an 'Agent: <name>' trailer")
    return problems


def main(base: str, head: str, team_key: str) -> int:
    """Check every commit in the range and fail if any has a problem."""
    failed = False
    for sha, author, message in list_commits(base, head):
        verified = author == DEPENDABOT_LOGIN and is_verified_dependabot(sha)
        for problem in check_commit(author, message, team_key, dependabot_verified=verified):
            print(f"::error::{sha[:10]} {problem}")
            failed = True
    if not failed:
        print("All commits link a Linear issue or come from verified Dependabot.")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("usage: check_commits.py BASE HEAD TEAM_KEY")
    sys.exit(main(*sys.argv[1:]))
