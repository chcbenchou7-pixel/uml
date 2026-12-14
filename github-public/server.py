"""
GitHub Repo Microservice
Zero-dependency HTTP wrapper around the `gh` CLI.

Endpoints
---------
GET  /health                 -> {"status":"ok","gh":"<version>"}
GET  /repos                  -> list repos of authenticated user
POST /repos                  -> create repo (+ optional local clone)
POST /repos/clone            -> clone an existing repo locally
POST /repos/push             -> commit & push a working tree

Run
---
python3 server.py                 # :8000
PORT=9000 python3 server.py
"""

import json
import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GH = shutil.which("gh") or "gh"
DEFAULT_ROOT = os.environ.get("REPO_ROOT", os.path.expanduser("~/Projects"))
PORT = int(os.environ.get("PORT", "8000"))


def gh(*args, stdin=None):
    """Run a gh/git command. Returns (returncode, stdout, stderr)."""
    p = subprocess.run(
        [GH, *args],
        capture_output=True,
        text=True,
        input=stdin,
    )
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def create_repo(payload):
    name = payload.get("name")
    if not name:
        return 400, {"error": "name required"}

    visibility = payload.get("visibility", "public")
    args = ["repo", "create", name, f"--{visibility}"]

    if payload.get("description"):
        args += ["--description", payload["description"]]
    if payload.get("remote") and payload["remote"] != "origin":
        args += ["--remote-name", payload["remote"]]

    if payload.get("local", True):
        args += ["--clone"]  # gh clones into cwd

    rc, out, err = gh(*args)
    if rc != 0:
        return 500, {"error": err or out}

    return 201, {
        "name": name,
        "visibility": visibility,
        "url": out.splitlines()[-1] if out else None,
        "stdout": out,
    }


def clone_repo(payload):
    slug = payload.get("repo")  # e.g. "octocat/hello-world"
    if not slug:
        return 400, {"error": "repo required (owner/name)"}

    root = payload.get("root", DEFAULT_ROOT)
    dest = os.path.join(root, slug.split("/")[-1])
    os.makedirs(root, exist_ok=True)

    rc, out, err = gh("repo", "clone", slug, dest)
    if rc != 0:
        return 500, {"error": err or out}
    return 201, {"repo": slug, "path": dest, "stdout": out}


def push_repo(payload):
    path = payload.get("path")
    if not path or not os.path.isdir(os.path.join(path, ".git")):
        return 400, {"error": "path must be a git working tree"}

    message = payload.get("message", "chore: update")
    steps = []
    for cmd in (["git", "add", "-A"], ["git", "commit", "-m", message], ["git", "push"]):
        full = (["git"] if cmd[0] == "git" else cmd) + cmd[1:]
        p = subprocess.run(full, cwd=path, capture_output=True, text=True)
        steps.append({"cmd": " ".join(full), "rc": p.returncode,
                      "out": p.stdout.strip()[-400:], "err": p.stderr.strip()[-400:]})
        if p.returncode != 0:
            return 200, {"path": path, "pushed": False, "steps": steps}

    return 200, {"path": path, "pushed": True, "steps": steps}


ROUTES_POST = {
    "/repos": create_repo,
    "/repos/clone": clone_repo,
    "/repos/push": push_repo,
}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        raw = json.dumps(body, ensure_ascii=False, indent=2).encode()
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
        if self.path == "/health":
            _, ver, _ = gh("--version")
            return self._send(200, {"status": "ok", "gh": ver, "gh_path": GH})
        if self.path == "/repos":
            _, out, err = gh("repo", "list", "--limit", "50",
                             "--json", "name,visibility,url")
            if out == "":
                return self._send(200, {"repos": []})
            return self._send(200, {"repos": json.loads(out)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        fn = ROUTES_POST.get(self.path)
        if not fn:
            return self._send(404, {"error": "not found"})
        code, body = fn(self._read())
        self._send(code, body)

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {fmt % args}")


if __name__ == "__main__":
    if not GH or not shutil.which(GH):
        raise SystemExit("gh CLI not found — install with `brew install gh`")
    print(f"github-repo-svc listening on :{PORT} (REPO_ROOT={DEFAULT_ROOT})")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()