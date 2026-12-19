"""Keep nightly history on an orphan results branch, never on main.

`restore` copies results/ from the branch into the working copy. `publish`
builds a commit from the restored tree plus the named paths, using a private
index so the checkout's own index, HEAD and branches are never touched, and
pushes it without force. If another job pushed first, the push is rejected and
nothing is overwritten. The token, when given, travels to git as an HTTP header
in environment-only config, so it never appears in arguments or on disk.
"""

import base64
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from . import _archive
from ._errors import ReportingError

BOT_NAME = "GroundTruth nightly"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
PROTECTED = frozenset({"main", "master"})


def _relative(path: str) -> PurePosixPath:
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts or pure.parts[0] != "results":
        raise ReportingError(f"Only paths under results/ may be published, not {path!r}.")
    return pure


def _replace(source: Path, target: Path) -> None:
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    elif target.exists() or target.is_symlink():
        target.unlink()
    if source.is_dir():
        shutil.copytree(source, target)
    elif source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


class GitResultsBranch:
    archived = True  # completed runs are stored as archives and the database is rebuilt from them

    def __init__(self, repo: Path | str, branch: str, *, remote: str = "origin", token: str | None = None,
                 server_url: str = "https://github.com", env: Mapping[str, str] | None = None):
        if branch in PROTECTED:
            raise ReportingError(f"Nightly history never goes to {branch!r}; choose a separate results branch.")
        self.repo = Path(repo)
        self.branch = branch
        self.remote = remote
        self.history: list[list[str]] = []
        self._token = token or None
        self._server = server_url.rstrip("/")
        self._env = dict(os.environ if env is None else env)
        self._scratch: Path | None = None
        self._parent: str | None = None
        self._restored = False

    def git_environment(self) -> dict[str, str]:
        env = {**self._env, "GIT_TERMINAL_PROMPT": "0"}
        if self._token:
            credential = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
            env.update({
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"http.{self._server}/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {credential}",
            })
        return env

    def _git(self, *args: str, cwd: Path | None = None, extra: Mapping[str, str] | None = None,
             check: bool = True) -> subprocess.CompletedProcess:
        argv = ["git", *args]
        self.history.append(argv)
        result = subprocess.run(
            argv, cwd=cwd or self.repo, env={**self.git_environment(), **(extra or {})},
            capture_output=True, text=True,
        )
        if check and result.returncode:
            raise self._fail(f"git {args[0]} failed: {self._output(result)}")
        return result

    def _redact(self, text: str) -> str:
        """`text` without the token in any form."""
        if self._token:
            credential = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
            for secret in (self._token, credential):
                text = text.replace(secret, "[redacted]")
        return text

    def _fail(self, message: str) -> ReportingError:
        return ReportingError(self._redact(message))

    def _output(self, result: subprocess.CompletedProcess) -> str:
        """The end of git's message, without the token in any form. Redact first, then shorten."""
        return self._redact((result.stderr or result.stdout or "").strip())[-600:]

    def _check_tree(self, commit: str) -> None:
        """Refuse a branch that holds anything but plain files under results/.

        checkout-index writes a symlink entry as a link, and copying the restored
        tree would then follow it, so a link to /proc/self/environ could publish
        the job's environment. Submodules and paths outside results/ are refused too.
        """
        listing = self._git("ls-tree", "-r", "-z", "--full-tree", commit).stdout
        for entry in filter(None, listing.split("\0")):
            header, _, path = entry.partition("\t")
            mode = header.split(" ", 1)[0]
            if mode in ("120000", "160000"):
                kind = "a symlink" if mode == "120000" else "a submodule"
                raise self._fail(f"{self.branch} holds {path!r}, {kind}; only plain files are restored.")
            if mode not in ("100644", "100755") or not path.startswith("results/"):
                raise self._fail(f"{self.branch} holds {path!r} outside results/; refusing to restore it.")

    def _check_default_branch(self) -> None:
        """Refuse to treat the repository's default branch as the results branch."""
        head = self._git("ls-remote", "--symref", self.remote, "HEAD", check=False)
        if head.returncode:
            raise self._fail(f"Could not read {self.remote}: {self._output(head)}")
        for line in head.stdout.splitlines():
            if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                default = line[len("ref: refs/heads/"):-len("\tHEAD")]
                if default == self.branch:
                    raise self._fail(
                        f"{self.branch!r} is the default branch of {self.remote}; nightly history needs its own branch."
                    )

    @property
    def _staging(self) -> Path:
        assert self._scratch is not None
        return self._scratch / "tree"

    def restore(self, root: Path) -> bool:
        """Copy the branch's results/ into `root`. Return False when the branch does not exist yet."""
        self.close()
        self._scratch = Path(tempfile.mkdtemp(prefix="groundtruth-results-"))
        self._staging.mkdir()
        self._check_default_branch()
        found = self._git("ls-remote", "--exit-code", "--heads", self.remote, f"refs/heads/{self.branch}",
                          check=False)
        if found.returncode == 2:
            self._parent = None
            self._restored = True
            return False
        if found.returncode:
            raise self._fail(f"Could not read {self.remote}/{self.branch}: {self._output(found)}")
        tracking = f"refs/remotes/{self.remote}/{self.branch}"
        self._git("fetch", "--no-tags", "--depth=1", self.remote, f"+refs/heads/{self.branch}:{tracking}")
        parent = self._git("rev-parse", "--verify", f"{tracking}^{{commit}}").stdout.strip()
        self._check_tree(parent)
        index = {"GIT_INDEX_FILE": str(self._scratch / "restore-index")}
        self._git("read-tree", parent, extra=index)
        self._git("checkout-index", "--all", "--force", f"--prefix={self._staging}/", extra=index)
        saved = self._staging / "results"
        if saved.is_dir():
            shutil.copytree(saved, Path(root) / "results", symlinks=True, dirs_exist_ok=True)
        self._parent = parent
        self._restored = True
        return True

    def publish(self, root: Path, paths: Sequence[str], message: str) -> str | None:
        """Commit the restored tree plus `paths` from `root` and push it. Return the commit, or None if unchanged."""
        if not self._restored:
            raise ReportingError("Restore the results branch before publishing to it.")
        relatives = [_relative(path) for path in paths]
        refused, _ = _archive.oversized(Path(root), [r.as_posix() for r in relatives])
        if refused:
            listed = ", ".join(f"{name} ({_archive.megabytes(size)})" for name, size in refused)
            limit = _archive.megabytes(_archive.MAX_FILE_BYTES)
            raise ReportingError(f"Refusing to push files over {limit}: {listed}.")
        for relative in relatives:
            _replace(Path(root) / relative, self._staging / relative)
        git_dir = self._git("rev-parse", "--absolute-git-dir").stdout.strip()
        index = {"GIT_INDEX_FILE": str(self._scratch / "publish-index")}
        Path(index["GIT_INDEX_FILE"]).unlink(missing_ok=True)
        self._git(f"--git-dir={git_dir}", "--work-tree=.", "add", "--all", "--force", "--", ".",
                  cwd=self._staging, extra=index)
        tree = self._git(f"--git-dir={git_dir}", "write-tree", cwd=self._staging, extra=index).stdout.strip()
        if self._parent is not None and tree == self._git("rev-parse", f"{self._parent}^{{tree}}").stdout.strip():
            return None
        identity = {"GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
                    "GIT_COMMITTER_NAME": BOT_NAME, "GIT_COMMITTER_EMAIL": BOT_EMAIL}
        parents = ["-p", self._parent] if self._parent else []
        commit = self._git("commit-tree", "--no-gpg-sign", tree, *parents, "-m", message, extra=identity).stdout.strip()
        pushed = self._git("push", "--no-verify", self.remote, f"{commit}:refs/heads/{self.branch}", check=False)
        if pushed.returncode:
            detail = self._output(pushed)
            raise self._fail(
                f"Could not push {self.branch}; another job may have pushed first, "
                f"and nothing was overwritten. {detail}"
            )
        self._parent = commit
        return commit

    def close(self) -> None:
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)
            self._scratch = None
        self._restored = False


class LocalResults:
    """Keep results in the working copy only, for a manual run outside CI."""

    archived = False  # run directories stay as they are and the local database is kept

    def restore(self, root: Path) -> bool:
        return False

    def publish(self, root: Path, paths: Sequence[str], message: str) -> None:
        return None

    def close(self) -> None:
        return None
