# github-public

把「建立 GitHub 專案」這個動作包成 **microservice**:一支零依賴的 HTTP 服務,
包住 `gh` CLI,任何語言都能用 HTTP 呼叫它。

## 為什麼是 microservice

原本的动作是手動指令:

```bash
gh repo create uml --public --add-readme
gh repo clone chcbenchou7-pixel/uml
```

拆成 service 後:

| 面向 | 做法 |
|---|---|
| 介面 | HTTP/JSON,不是 shell |
| 部署 | 單行程、常駐、可放 Docker / systemd / k8s |
| 狀態 | 無狀態(狀態只在 GitHub 與檔案系統) |
| 呼叫端 | 任何語言 `curl` 即可,不必裝 gh |

## 跑起來

```bash
cd github-public
python3 server.py            # :8000
PORT=9000 REPO_ROOT=~/Projects python3 server.py
```

需求:`gh` CLI 已登入(`gh auth login`)。Python 只用標準函式庫。

## API

### `GET /health`
```bash
curl localhost:8000/health
# {"status":"ok","gh":"gh version 2.x.x","gh_path":"/opt/homebrew/bin/gh"}
```

### `GET /repos`
列出 authenticated user 的 repo(name / visibility / url)。

### `POST /repos` — 建立新 repo
```bash
curl -X POST localhost:8000/repos \
  -H 'Content-Type: application/json' \
  -d '{"name":"my-svc","visibility":"public","description":"demo","local":true}'
```
| 欄位 | 預設 | 說明 |
|---|---|---|
| `name` | 必填 | repo 名稱 |
| `visibility` | `public` | `public` / `private` |
| `description` | — | 說明 |
| `local` | `true` | 順手 clone 到服務端 cwd |

### `POST /repos/clone`
```bash
curl -X POST localhost:8000/repos/clone \
  -d '{"repo":"octocat/hello-world","root":"~/work"}'
```

### `POST /repos/push` — commit & push 工作樹
```bash
curl -X POST localhost:8000/repos/push \
  -d '{"path":"/Users/chcben/uml","message":"feat: add svc"}'
```
回傳每一步的 `rc` / `out` / `err`,方便除錯。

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
docker run -p 8000:8000 -v "$HOME/.config/gh:/root/.config/gh" github-public
```