# -*- coding: utf-8 -*-
"""
MIT License

Is this clone of the P1150 repository behind the published one?

Everything that touches the instrument -- the driver binaries in pxxxx/, the
firmware images embedded in them, and this server -- arrives by `git pull` and
by nothing else.  There is no installer to nag and no package version to bump,
so a customer who cloned once and never pulled again keeps running a driver
that may since have been fixed, and the first sign of it is a capture that
disagrees with the web GUI (which is always current, being served fresh).  The
check below turns that into a line in p1150_start instead of a support ticket.

Three decisions worth knowing before changing it:

* It asks the PUBLIC repository, not `origin`.  The README tells customers to
  make a private clone, so `origin` is frequently their own repo, carrying
  their own scripts, and comparing against it would report "up to date"
  forever.  The canonical URL is what a new driver is published to.

* It uses `git ls-remote`, which only reads.  A `git fetch` would rewrite the
  user's remote-tracking refs behind their back, and pulling is out of the
  question: on Windows the running server has pxxxx.dll open, so git cannot
  replace it, and on any platform the new code is not what this process is
  running until it restarts.  The check reports; the developer pulls.

* It never blocks or fails anything.  It runs on a background thread started
  with the server, gives up after a few seconds, and every failure -- no git,
  a zip download rather than a clone, no network on an isolated bench -- comes
  back as state "unknown" with the reason.  P1150_UPDATE_CHECK=0 turns it off
  for a bench that must make no outbound connection at all.
"""
import os
import subprocess
import threading

UPSTREAM_URL = "https://github.com/sistemicorp/P1150.git"
UPSTREAM_BRANCH = "main"

# The repository root: this file is p1150_mcp/repo.py.  Not the working
# directory, which is wherever the MCP client happened to start the server.
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ls-remote is one HTTPS round trip; anything much past this is a network
# that is not going to answer, and p1150_start should not wait on it.
_TIMEOUT_S = 8.0

_result = None
_thread = None
_lock = threading.Lock()


def _git(*args) -> str:
    """Run git in the repository and return stdout, raising on failure.

    GIT_TERMINAL_PROMPT=0 matters: a public URL should never ask for
    credentials, but if something in the user's git config rewrites it to one
    that does, a prompt would wait on a stdin nobody is attached to.  On
    Windows, CREATE_NO_WINDOW stops a console flashing up for each call.
    """
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run(["git", "-C", _REPO, *args], capture_output=True,
                       text=True, timeout=_TIMEOUT_S, env=env,
                       stdin=subprocess.DEVNULL, creationflags=flags)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip() or
                           f"git {args[0]} exited {p.returncode}")
    return p.stdout.strip()


def _has_commit(sha: str) -> bool:
    try:
        _git("cat-file", "-e", sha + "^{commit}")
        return True
    except Exception:
        return False


def _check() -> dict:
    out = {"upstream": f"{UPSTREAM_URL} {UPSTREAM_BRANCH}"}
    try:
        local = _git("rev-parse", "HEAD")
    except FileNotFoundError:
        return dict(out, state="unknown", reason="git is not installed")
    except Exception as e:
        return dict(out, state="unknown",
                    reason=f"not a git clone ({e}); cannot tell whether it "
                           f"is current")
    out["local_commit"] = local[:12]
    try:
        line = _git("ls-remote", UPSTREAM_URL, f"refs/heads/{UPSTREAM_BRANCH}")
    except Exception as e:
        return dict(out, state="unknown",
                    reason=f"could not reach the public repository: {e}")
    if not line:
        return dict(out, state="unknown",
                    reason=f"the public repository has no "
                           f"'{UPSTREAM_BRANCH}' branch")
    remote = line.split()[0]
    out["upstream_commit"] = remote[:12]

    # HEAD containing the published commit is current, even with the
    # developer's own commits on top -- the private-clone workflow the README
    # recommends produces exactly that.
    if remote == local:
        return dict(out, state="current")
    if _has_commit(remote):
        try:
            _git("merge-base", "--is-ancestor", remote, "HEAD")
            return dict(out, state="current")
        except Exception:
            pass
        # Fetched but not merged: here the gap can be counted.
        try:
            out["commits_behind"] = int(_git("rev-list", "--count",
                                             f"HEAD..{remote}"))
        except Exception:
            pass
    # Otherwise the published commit is not in this clone at all, which is
    # what "never pulled since" looks like.  How far behind cannot be known
    # without fetching, and fetching is what this deliberately does not do.
    return dict(out, state="behind")


def _run():
    global _result
    try:
        r = _check()
    except Exception as e:                       # never let a thread die loud
        r = {"state": "unknown", "reason": str(e)}
    with _lock:
        _result = r


def start_check() -> None:
    """Begin the check in the background.  Called once, as the server starts,
    so the answer is normally ready before the agent's first p1150_start."""
    global _thread, _result
    if os.environ.get("P1150_UPDATE_CHECK", "1").strip() in ("0", "false",
                                                              "no", "off"):
        _result = {"state": "disabled",
                   "reason": "P1150_UPDATE_CHECK=0 in the environment"}
        return
    if _thread is None:
        _thread = threading.Thread(target=_run, daemon=True,
                                   name="p1150-update-check")
        _thread.start()


def status(wait_s: float = _TIMEOUT_S + 1.0) -> dict:
    """The result of the check, waiting for it briefly if it is still going.

    Held for the life of the process: the code this server runs cannot change
    until it restarts, so neither can whether it is current.
    """
    if _thread is None and _result is None:
        start_check()
    if _thread is not None:
        _thread.join(wait_s)
    with _lock:
        if _result is None:
            return {"state": "unknown", "reason": "the check is still running"}
        return dict(_result)
