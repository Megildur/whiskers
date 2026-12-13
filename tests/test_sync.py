"""The start-up update follows the host's BRANCH variable."""

import subprocess

import main

GIT_IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.com"]


def git(cwd, *args):
    return subprocess.run(
        ["git", *GIT_IDENTITY, "-C", str(cwd), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_a_server_on_another_branch_moves_to_the_branch_the_host_names(tmp_path, monkeypatch, capsys):
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "old", str(seed)], check=True)
    git(seed, "remote", "add", "origin", str(remote))
    (seed / "version.txt").write_text("old")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "old")
    git(seed, "push", "-q", "origin", "old")
    git(seed, "checkout", "-q", "-b", "main")
    (seed / "version.txt").write_text("new")
    git(seed, "commit", "-q", "-am", "new")
    git(seed, "push", "-q", "origin", "main")

    server = tmp_path / "server"
    subprocess.run(["git", "clone", "-q", "-b", "old", str(remote), str(server)], check=True)
    monkeypatch.setattr(main, "ROOT", server)
    monkeypatch.setenv("SYNC_WITH_GIT", "true")

    monkeypatch.delenv("BRANCH", raising=False)
    main.sync_with_git()
    assert (server / "version.txt").read_text() == "old"  # nothing says otherwise: it stays where it was

    monkeypatch.setenv("BRANCH", "main")
    main.sync_with_git()
    assert git(server, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(server, "rev-parse", "--abbrev-ref", "@{u}") == "origin/main"
    assert (server / "version.txt").read_text() == "new"
    assert "Switched to the branch main" in capsys.readouterr().out

    main.sync_with_git()  # already there: just matches it
    assert (server / "version.txt").read_text() == "new"


def test_an_unknown_branch_leaves_the_code_alone(tmp_path, monkeypatch, capsys):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "old", str(seed)], check=True)
    git(seed, "remote", "add", "origin", str(remote))
    (seed / "version.txt").write_text("old")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "old")
    git(seed, "push", "-q", "origin", "old")
    server = tmp_path / "server"
    subprocess.run(["git", "clone", "-q", "-b", "old", str(remote), str(server)], check=True)
    monkeypatch.setattr(main, "ROOT", server)
    monkeypatch.setenv("SYNC_WITH_GIT", "true")
    monkeypatch.setenv("BRANCH", "nope")
    main.sync_with_git()
    assert git(server, "rev-parse", "--abbrev-ref", "HEAD") == "old"
    assert "Couldn't switch to the branch nope" in capsys.readouterr().out
