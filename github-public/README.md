# github-public

把「建立 GitHub 專案」包成 **microservice**:一支零依賴的 HTTP 服務,包住 `gh` CLI。
**多租戶** — 每個請求自帶 `owner` / `token`,不必共用服務端的 GitHub 帳號。

## 為什麼是 microservice

| 面向 | 做法 |
|---|---|
| 介面 | HTTP/JSON,不是 shell |
| 部署 | 單行程常駐,可放 Docker / systemd / k8s |
| 狀態 | `archive` 模式完全無狀態(temp dir 即用即棄) |
| 呼叫端 | 任何語言 `curl` 即可,不必裝 gh |

原本的手動動作:

```bash
gh repo create uml --public --add-readme
gh repo clone chcbenchou7-pixel/uml
```

拆成服務後:

```bash
curl -X POST :8000/repos -d '{"name":"uml","owner":"alice","token":"ghp_..."}'
```

## 跑起來

```bash
cd github-public
python3 server.py                          # :8000
PORT=9000 REPO_ROOT=~/Projects python3 server.py
```

需求:`gh` CLI + `git`。Python **只用標準函式庫**。

| 環境變數 | 預設 | 用途 |
|---|---|---|
| `PORT` | `8000` | 監聽埠 |
| `REPO_ROOT` | `~/Projects` | `clone` 的落地目錄 |
| `DEFAULT_BRANCH` | `main` | push 的預設分支 |

## 多租戶:兩個參數

```jsonc
{
  "owner": "alice",     // repo 掛到誰名下(省略 = gh 登入帳號)
  "token": "ghp_..."    // 該請求的 GitHub token(省略 = 服務端登入)
}
```

`token` 走 `GH_TOKEN` 注入子行程 → **同一台服务可同时服务多人**,
坏 token 直接 401,不會偷偷 fallback 到服務端帳號。

## API

### `GET /health`
```bash
curl localhost:8000/health
# {"status":"ok","gh":"gh version 2.107.0","gh_path":"/opt/homebrew/bin/gh","default_branch":"main"}
```

### `GET /repos` — 列 repo
支援 query string:`?owner=alice&limit=10&token=ghp_...`

### `POST /repos` — 建立 repo
```bash
curl -X POST localhost:8000/repos -H 'Content-Type: application/json' \
  -d '{"name":"my-svc","owner":"alice","visibility":"public","description":"demo"}'
# {"slug":"alice/my-svc","visibility":"public","url":"https://github.com/alice/my-svc"}
```

| 欄位 | 預設 | 說明 |
|---|---|---|
| `name` | 必填 | repo 名稱 |
| `owner` | gh 登入帳號 | 账号或 org |
| `visibility` | `public` | `public` / `private` / `internal` |
| `description` | — | 說明 |
| `local` | `false` | 順手 clone 到服務端 `REPO_ROOT` |
| `token` | 服務端登入 | 該請求的憑證 |

### `POST /repos/list`
同 `GET /repos`,但收 JSON body(要傳 token 時方便)。

### `POST /repos/clone`
```bash
curl -X POST localhost:8000/repos/clone \
  -d '{"repo":"octocat/hello-world","root":"~/work","token":"ghp_..."}'
# {"repo":"octocat/hello-world","path":"/Users/bob/work/hello-world"}
```

### `POST /repos/push` — 兩種模式

**A. `archive`(推薦,無狀態)** — base64 zip/tar 直接送进来:

```bash
python3 -c "
import base64,json,urllib.request
b64 = base64.b64encode(open('proj.zip','rb').read()).decode()
body = json.dumps({'archive': b64, 'repo':'alice/my-svc',
                   'message':'feat: x', 'branch':'main'}).encode()
urllib.request.urlopen(urllib.request.Request(
    'http://localhost:8000/repos/push', body,
    {'Content-Type':'application/json'})).read()"
```

流程:`temp dir` → 解壓 → `git init` → `remote add`(帶 token)→ `add` →
`commit` → `branch -M` → `fetch` → `push --force-with-lease`(失败则 `--force`)→ **清空 temp dir**。

可选:`encoding`(`zip`/`tar`/`auto`)、`branch`、`author_name`/`author_email`
(服務端沒設 git identity 時自動補 `github-public-svc <svc@localhost>`)。

**B. `path`(本機 working tree)**:

```bash
curl -X POST localhost:8000/repos/push \
  -d '{"path":"/Users/alice/proj","message":"fix: y"}'
```

兩種模式都回傳每一步的 `rc` / `out` / `err`,方便除錯。

## 結構

```
github-public/
├── server.py     # 全部邏輯(stdlib only)
├── test_api.sh   # 端點 smoke test
└── README.md
```

## 容器化(可選)

```dockerfile
FROM python:3.12-slim
RUN apt-get update && apt-get install -y git gh \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server.py .
ENV PORT=8000
EXPOSE 8000
CMD ["python3", "server.py"]
```

```bash
docker build -t github-public .
docker run -p 8000:8000 github-public
```

## 踩過的兩個坑

1. **`subprocess` 沒傳 `cwd`** → git 在服務端 cwd 跑,把服務本身的檔案 push 進目標 repo,
   還在 `github-public/` 生出巢狀 `.git`。所有 step 都必須明確帶 `cwd`。
2. **`--force-with-lease` 在 fresh temp dir 會 `stale info`** → 因為沒有 remote-tracking ref。
   解法:先 `fetch origin <branch>`,失敗再 fallback `--force`。