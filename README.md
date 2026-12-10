# 看图管家 · Photo Steward

一个既可在本地运行、也可部署到 `ai-builders.space` 的 AI 视觉看图管家：上传一张照片，后端调用 `gemini-3.8-flash` 视觉模型，返回：

- 图片类别
- 核心文字摘要
- 结构化标签
- 文件重命名建议

## 隐私设计

- 所有模型请求都在 **FastAPI 后端**完成，前端页面（`static/index.html`）只有普通 `fetch` 调用，不包含、也拿不到 `AI_BUILDER_TOKEN`。
- 密钥只放在项目根目录的 `.env` 中，由 `python-dotenv` 读取。
- `.gitignore` 已排除 `.env`、`.mcp.json`、`.venv/` 和所有测试图片（含 `lesson5_sample_cards/`）。
- 服务在本地开发时默认只监听 `127.0.0.1`，不对外网开放；云端由平台注入 `PORT` 并通过平台入口访问。

## 目录结构

```
l5_photo_steward/
├── app.py                  # FastAPI 后端（模型调用、上传校验、结果规范化）
├── static/
│   └── index.html          # 浏览器前端（单文件，无外部依赖）
├── lesson5_sample_cards/   # 随课测试图（已被 git 忽略）
├── .env                    # 你的真实密钥（已被 git 忽略，不要提交）
├── .env.example            # 不含真实密钥的模板
├── .gitignore
├── pyproject.toml
└── README.md
```

## 首次配置

1. 安装依赖（uv 会自动创建 `.venv/`）：

   ```bash
   cd "D:/AI/超线性学院/AI_coding/l5_photo_steward"
   uv sync
   ```

2. 配置密钥：

   ```bash
   cp .env.example .env
   # 编辑 .env，把 AI_BUILDER_TOKEN 替换为你的真实密钥
   ```

## 启动

```bash
uv run uvicorn app:app --host 127.0.0.1 --port 8000
```

浏览器打开 <http://127.0.0.1:8000>，即可上传图片或点击页面里的「随课样图」直接自测。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 健康检查，只返回模型名与「密钥是否已配置」，不泄露密钥 |
| `GET` | `/api/samples` | 列出 `lesson5_sample_cards/` 中的样图 |
| `GET` | `/api/samples/{name}` | 读取单张样图（白名单校验，防路径穿越） |
| `POST` | `/api/analyze` | 接收 `multipart/form-data` 的 `file`，返回结构化分析结果 |

`/api/analyze` 的响应示例：

```json
{
  "ok": true,
  "model": "gemini-3.8-flash",
  "category": "收据/票据",
  "text_summary": "某超市 2026-12-10 消费 128.50 元，含 3 件商品。",
  "tags": ["收据", "超市", "日常消费", "报销凭证"],
  "suggested_filename": "2026-12-10_receipt_supermarket_12850.jpg",
  "description": "一张超市购物小票的照片，背景为木质桌面。",
  "confidence": 0.93,
  "usage": { "prompt_tokens": 1234, "completion_tokens": 210, "total_tokens": 1444 },
  "elapsed_ms": 4120,
  "original_filename": "sample_receipt.jpg"
}
```

## 云端部署（ai-builders.space）

仓库根目录已包含部署所需配置：

- `Dockerfile`：基于 `python:3.11-slim`，只复制 `app.py` 与 `static/`，以 shell 形式启动并展开 `${PORT:-8000}`。
- `requirements.txt`：与本地 uv 环境一致的固定版本依赖。
- `.dockerignore`：把 `.env`、`.mcp.json`、`.venv/`、测试图片全部排除在镜像构建上下文之外。

云端运行时，平台会自动注入 `AI_BUILDER_TOKEN`，**不需要也不应该**把密钥写进仓库或部署请求的 `env_vars`。前端仍只访问本地同源接口，密钥不会进入浏览器。

部署前请确认：

1. GitHub 仓库是 **Public**（平台只支持公开仓库）；
2. 所有改动已提交并推送；
3. 提交历史中没有 `.env`、含凭证的 `.mcp.json`、任何照片文件。

## 安全与限制

- 上传大小上限 12 MB；只接受 JPG / PNG / WEBP / GIF / BMP，并通过文件头校验真实类型。
- 密钥不会出现在页面、接口响应或错误信息中（错误文本会做脱敏处理）。
- 模型返回的 JSON 会经过兜底校验与文件名清洗，避免非法字符或路径穿越。
- 本应用仅用于本地自测，请勿将端口暴露到公网。
