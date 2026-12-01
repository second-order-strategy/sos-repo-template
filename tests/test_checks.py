"""Exercise the manifest and commit checks at their CI entry points."""

import json
import os
import subprocess

import pytest
import yaml
from check_commits import main as check_range
from check_manifest import main as check_manifest
from test_starter import VALID


@pytest.mark.parametrize(
    ("profile", "floor"), [("sandbox", 0), ("production", 80), ("consequential", 80)]
)
def test_manifest_outputs_the_profile_floor(tmp_path, capsys, profile, floor):
    manifest = tmp_path / "project.yml"
    manifest.write_text(yaml.safe_dump({**VALID, "profile": profile}))
    assert check_manifest(str(manifest)) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"profile={profile}",
        f"coverage_min={floor}",
        "linear_key=SOS",
    ]
    assert check_manifest(str(manifest), coverage_only=True) == 0
    assert capsys.readouterr().out.strip() == str(floor)


@pytest.mark.parametrize("contents", ["", "owners: [", "expiry: 2027-02-30", "profile: invalid"])
def test_bad_manifest_cannot_emit_ci_outputs(tmp_path, capsys, contents):
    manifest = tmp_path / "project.yml"
    manifest.write_text(contents)
    assert check_manifest(str(manifest)) == 1
    output = capsys.readouterr()
    assert not output.out and output.err


def test_duplicate_profile_cannot_silently_replace_the_coverage_floor(tmp_path, capsys):
    manifest = tmp_path / "project.yml"
    manifest.write_text(yaml.safe_dump({**VALID, "profile": "production"}) + "profile: sandbox\n")
    assert check_manifest(str(manifest)) == 1
    output = capsys.readouterr()
    assert not output.out and output.err


def test_commit_gate_checks_the_whole_pr_range(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        """Run Git in the disposable repo and return its output, raising on failure."""
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Contributor")
    git("config", "user.email", "contributor@example.org")
    git("config", "commit.gpgsign", "false")
    git("commit", "--allow-empty", "-qm", "Base predates the issue rule")
    base = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "SOS-12 Add parser\n\nContext\x1econtinues")
    assert check_range(base, "HEAD", "SOS") == 0
    git("config", "user.name", "sos-agents-app[bot]")
    git(
        "commit",
        "--allow-empty",
        "--author",
        "Contributor <contributor@example.org>",
        "-qm",
        "SOS-12 Work",
    )
    invalid = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "SOS-12 Finalize\n\nAgent: builder")
    assert check_range(base, "HEAD", "SOS") == 1
    assert invalid[:10] in capsys.readouterr().out


def test_commit_gate_skips_merge_commits_from_updating_a_branch(tmp_path, monkeypatch):
    """The ruleset makes a branch catch up with main; that merge has no issue of its own."""
    monkeypatch.chdir(tmp_path)

    def git(*args):
        """Run Git in the disposable repo and return its output, raising on failure."""
        return subprocess.run(  # noqa: S603
            ["git", "-c", "commit.gpgsign=false", *args],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Contributor")
    git("config", "user.email", "contributor@example.org")
    git("commit", "--allow-empty", "-qm", "Base predates the issue rule")
    base = git("rev-parse", "HEAD")
    git("checkout", "-qb", "work")
    git("commit", "--allow-empty", "-qm", "SOS-12 Add parser")
    git("checkout", "-q", "main")
    git("commit", "--allow-empty", "-qm", "SOS-13 Unrelated change on main")
    git("checkout", "-q", "work")
    git("merge", "-q", "--no-ff", "-m", "Merge branch 'main' into work", "main")
    assert check_range(base, "HEAD", "SOS") == 0
    git("commit", "--allow-empty", "-qm", "No issue named")
    assert check_range(base, "HEAD", "SOS") == 1


def test_commit_gate_verifies_dependabot_commits_and_blocks_spoofing(tmp_path, monkeypatch):
    """Dependabot commits pass only when GitHub verifies web-flow signed them on a Dependabot PR."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.chdir(repo_dir)

    def git(*args, **extra_env):
        """Run Git in the disposable repo with optional identity overrides."""
        return subprocess.run(  # noqa: S603
            ["git", "-c", "commit.gpgsign=false", *args],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, **extra_env},
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Contributor")
    git("config", "user.email", "contributor@example.org")
    git("commit", "--allow-empty", "-qm", "Initial")
    base = git("rev-parse", "HEAD")

    # Spoofed Dependabot author with wrong committer is rejected before any API check.
    git(
        "commit",
        "--allow-empty",
        "--author",
        "dependabot[bot] <49699333+dependabot[bot]@users.noreply.github.com>",
        "-qm",
        "deps: spoofed bump",
    )
    assert check_range(base, "HEAD", "SOS") == 1

    # Reset and create a commit with exact Dependabot + GitHub web-flow headers.
    git("reset", "--hard", "-q", base)
    git(
        "commit",
        "--allow-empty",
        "-qm",
        "deps: bump pyyaml from 6.0.3 to 6.0.4",
        GIT_AUTHOR_NAME="dependabot[bot]",
        GIT_AUTHOR_EMAIL="49699333+dependabot[bot]@users.noreply.github.com",
        GIT_COMMITTER_NAME="GitHub",
        GIT_COMMITTER_EMAIL="noreply@github.com",
    )
    dep_sha = git("rev-parse", "HEAD")

    # Without GitHub env / verification, even matching Git headers fail closed.
    assert check_range(base, "HEAD", "SOS") == 1

    gh = bin_dir / "gh"
    payload = {
        "author": {"login": "dependabot[bot]"},
        "committer": {"login": "web-flow"},
        "commit": {"verification": {"verified": True}},
    }
    gh.write_text(
        "#!/bin/sh\n"
        f'if [ "$2" = "repos/org/repo/commits/{dep_sha}" ]; then\n'
        f"  printf '%s\\n' '{json.dumps(payload)}'\n"
        "  exit 0\n"
        "fi\n"
        "exit 1\n"
    )
    gh.chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("GITHUB_REPOSITORY", "org/repo")
    monkeypatch.setenv("GH_TOKEN", "token")

    # Non-Dependabot PR author still cannot replay a verified Dependabot commit.
    monkeypatch.setenv("PR_AUTHOR", "contributor")
    assert check_range(base, "HEAD", "SOS") == 1

    # Genuine Dependabot PR with GitHub-verified web-flow signature passes.
    monkeypatch.setenv("PR_AUTHOR", "dependabot[bot]")
    assert check_range(base, "HEAD", "SOS") == 0

    # An unverified extra commit pushed onto the Dependabot branch still fails.
    git("commit", "--allow-empty", "-qm", "Sneaky extra commit without issue")
    assert check_range(base, "HEAD", "SOS") == 1
