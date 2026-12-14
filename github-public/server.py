"""
GitHub Repo Microservice — multi-tenant.

Every request may carry its own identity:
  * `owner`  -> which account/org receives the repo
  * `token`  -> per-request GitHub token (GH_TOKEN), so callers push as themselves

Zero dependencies: stdlib + `gh` CLI (+ `git` for archive mode).

Endpoints
---------
GET  /health         -> {"status":"ok","gh":"<version>"}
GET  /repos          -> list repos (?owner=..&token=.., or JSON body)
POST /repos          -> create repo (owner-aware)
POST /repos/clone    -> clone a repo into a server directory
POST /repos/push     -> commit & push, from `path` OR from an inline `archive`

Run
---
python3 server.py            # :8000
PORT=9000 python3 server.py
"""

import base64
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

GH = shutil.which("gh") or "gh"
GIT = shutil.which("git") or "git"
DEFAULT_ROOT = os.environ.get("REPO_ROOT", os.path.expanduser("~/Projects"))
DEFAULT_BRANCH = os.environ.get("DEFAULT_BRANCH", "main")
PORT = int(os.environ.get("PORT", "8000"))


# ---------------------------------------------------------------- helpers

def gh(*args, token=None, cwd=None):
    """Run gh. Per-request `token` overrides the server's own login."""
    env = dict(os.environ)
    if token:
        env["GH_TOKEN"] = token
        env.pop("GITHUB_TOKEN", None)
    p = subprocess.run([GH, *args], capture_output=True, text=True,
                       cwd=cwd, env=env)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def git(*args, cwd=None, token=None):
    """Run git. Injects credentials via a one-shot env for private repos."""
    env = dict(os.environ)
    if token:
        env["GIT_ASKPASS"] = "echo"
        env["GH_TOKEN"] = token
    p = subprocess.run([GIT, *args], capture_output=True, text=True,
                       cwd=cwd, env=env)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def auth_url(owner, name, token=None):
    """HTTPS remote that carries the caller's token."""
    if not token:
        return f"https://github.com/{owner}/{name}.git"
    return f"https://x-access-token:{token}@github.com/{owner}/{name}.git"


def slug_of(payload):
    """owner/name when owner given, else bare name (gh uses the login)."""
    name = (payload.get("name") or "").strip()
    owner = (payload.get("owner") or "").strip().strip("/")
    if not name:
        return None
    return f"{owner}/{name}" if owner else name


def repo_parts(repo, token=None):
    """Split "owner/name"; resolve the login when owner is omitted."""
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return owner, name
    rc, login, _ = gh("api", "user", "--jq", ".login", token=token)
    return (login if rc == 0 and login else None), repo


def tail(s, n=400):
    return s[-n:] if s else s


def identity_args(payload):
    """Commit identity: caller-supplied, or a service default when git has none."""
    if payload.get("author_name") or payload.get("author_email"):
        return ["-c", f"user.name={payload.get('author_name') or 'github-public-svc'}",
                "-c", f"user.email={payload.get('author_email') or 'svc@localhost'}"]
    rc, out, _ = git("config", "user.email")
    if rc == 0 and out:
        return []
    return ["-c", "user.name=github-public-svc", "-c", "user.email=svc@localhost"]


# ---------------------------------------------------------------- handlers

def create_repo(payload):
    slug = slug_of(payload)
    if not slug:
        return 400, {"error": "name required"}

    visibility = payload.get("visibility", "public")
    if visibility not in ("public", "private", "internal"):
        return 400, {"error": f"visibility must be public/private/internal, got {visibility}"}

    token = payload.get("token")
    args = ["repo", "create", slug, f"--{visibility}"]
    if payload.get("description"):
        args += ["--description", payload["description"]]

    if payload.get("local", False):
        args += ["--clone"]

    rc, out, err = gh(*args, token=token)
    if rc != 0:
        return 500, {"error": tail(err or out), "slug": slug}

    url = out.splitlines()[-1] if out else None
    return 201, {"slug": slug, "visibility": visibility, "url": url}


def list_repos(payload):
    owner = payload.get("owner")
    args = ["repo", "list"]
    if owner:
        args.append(owner)
    args += ["--limit", str(payload.get("limit", 50)),
             "--json", "name,visibility,url"]
    rc, out, err = gh(*args, token=payload.get("token"))
    if rc != 0:
        return 500, {"error": tail(err or out)}
    if not out:
        return 200, {"repos": []}
    return 200, {"repos": json.loads(out)}


def clone_repo(payload):
    repo = payload.get("repo")            # "owner/name" or "name"
    if not repo:
        return 400, {"error": "repo required (owner/name or name)"}

    root = os.path.expanduser(payload.get("root", DEFAULT_ROOT))
    dest = os.path.join(root, repo.split("/")[-1])
    os.makedirs(root, exist_ok=True)

    rc, out, err = gh("repo", "clone", repo, dest, token=payload.get("token"))
    if rc != 0:
        return 500, {"error": tail(err or out)}
    return 201, {"repo": repo, "path": dest}


def _unpack(archive, dest, encoding):
    """Write a base64 payload to disk and extract it into dest."""
    raw = base64.b64decode(archive)

    if encoding == "zip":
        is_tar = False
    elif encoding == "tar":
        is_tar = True
    else:
        is_tar = tarfile.is_tarfile(io.BytesIO(raw))

    path = os.path.join(dest, "payload.tar" if is_tar else "payload.zip")
    with open(path, "wb") as fh:
        fh.write(raw)

    if is_tar:
        with tarfile.open(path) as tf:
            try:
                tf.extractall(dest, filter="data")   # py3.12+
            except TypeError:                        # py<3.12 has no filter kwarg
                tf.extractall(dest)
    else:
        with zipfile.ZipFile(path) as zf:
            zf.extractall(dest)

    os.remove(path)


def push_repo(payload):
    """Two modes: server-local `path`, or inline `archive` (stateless)."""
    message = payload.get("message", "chore: update")
    token = payload.get("token")
    steps = []

    def step(*cmd, cwd=None):
        rc, out, err = git(*cmd, cwd=cwd)
        steps.append({"cmd": " ".join(cmd), "rc": rc,
                      "out": tail(out), "err": tail(err)})
        return rc == 0

    # ---- mode A: inline archive (no server filesystem state) -------------
    if payload.get("archive"):
        owner = payload.get("owner")
        name = payload.get("name")
        repo = payload.get("repo") or (f"{owner}/{name}" if owner and name else None)
        if not repo:
            return 400, {"error": "archive mode needs repo, or owner+name"}

        branch = payload.get("branch", DEFAULT_BRANCH)
        owner_resolved, name = repo_parts(repo, token)
        if not owner_resolved:
            return 400, {"error": "cannot resolve owner — pass owner or a token"}
        remote = auth_url(owner_resolved, name, token)

        with tempfile.TemporaryDirectory(prefix="ghsvc-") as tmp:
            _unpack(payload["archive"], tmp, payload.get("encoding", "auto"))

            if os.path.isdir(os.path.join(tmp, ".git")):
                step("remote", "set-url", "origin", remote, cwd=tmp) or \
                    step("remote", "add", "origin", remote, cwd=tmp)
            else:
                if not step("init", "-b", branch, cwd=tmp):
                    step("init", cwd=tmp)
                step("remote", "add", "origin", remote, cwd=tmp)

            step("add", "-A", cwd=tmp)
            if not step(*identity_args(payload), "commit", "-m", message,
                        "--allow-empty", cwd=tmp):
                return 200, {"repo": repo, "pushed": False, "steps": steps}

            step("branch", "-M", branch, cwd=tmp)
            # Fresh temp clone has no remote-tracking ref, so --force-with-lease
            # reports "stale info". Fetch first; fall back to --force.
            step("fetch", "origin", branch, cwd=tmp)
            if step("push", "-u", "origin", branch, "--force-with-lease", cwd=tmp):
                return 200, {"repo": repo, "branch": branch, "pushed": True,
                             "commit": steps[-1]["out"], "steps": steps}
            if step("push", "-u", "origin", branch, "--force", cwd=tmp):
                return 200, {"repo": repo, "branch": branch, "pushed": True,
                             "forced": True, "commit": steps[-1]["out"], "steps": steps}
            return 200, {"repo": repo, "pushed": False, "steps": steps}

    # ---- mode B: server-local working tree -------------------------------
    path = payload.get("path")
    if not path or not os.path.isdir(os.path.join(os.path.expanduser(path), ".git")):
        return 400, {"error": "provide `path` (git tree) or `archive` (base64 zip/tar)"}
    path = os.path.expanduser(path)

    step("add", "-A")
    if not step("commit", "-m", message):
        return 200, {"path": path, "pushed": False, "steps": steps}
    if not step("push"):
        return 200, {"path": path, "pushed": False, "steps": steps}
    return 200, {"path": path, "pushed": True, "steps": steps}


ROUTES_POST = {
    "/repos": create_repo,
    "/repos/list": list_repos,
    "/repos/clone": clone_repo,
    "/repos/push": push_repo,
}


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        raw = json.dumps(body, ensure_ascii=False, indent=2, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}

        if u.path == "/health":
            _, ver, _ = gh("--version")
            return self._send(200, {"status": "ok", "gh": ver.splitlines()[0] if ver else None,
                                    "gh_path": GH, "default_branch": DEFAULT_BRANCH})
        if u.path == "/repos":
            code, body = list_repos(q)
            return self._send(code, body)
        self._send(404, {"error": "not found"})

    def do_POST(self):
        fn = ROUTES_POST.get(urlparse(self.path).path)
        if not fn:
            return self._send(404, {"error": "not found"})
        code, body = fn(self._read())
        self._send(code, body)

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {fmt % args}")


if __name__ == "__main__":
    if not shutil.which(GH):
        raise SystemExit("gh CLI not found — `brew install gh`")
    print(f"github-repo-svc :{PORT}  REPO_ROOT={DEFAULT_ROOT}  branch={DEFAULT_BRANCH}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()