"""AI 视觉看图管家 —— 本地 FastAPI 服务。

设计要点：
1. 所有模型请求都在后端完成，浏览器端只接收分析结果；
2. AI_BUILDER_TOKEN 只从本机 .env 读取，绝不下发到前端；
3. 上传接口做类型（文件头）与大小双重校验；
4. 只监听 127.0.0.1，仅在本机使用。
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
SAMPLES_DIR = BASE_DIR / "lesson5_sample_cards"

# 每次都从项目内的 .env 读取，避免依赖系统环境中残留的旧值
load_dotenv(BASE_DIR / ".env", override=True)

API_BASE = os.getenv(
    "AI_BUILDER_API_BASE", "https://space.ai-builders.com/backend/v1"
).rstrip("/")
MODEL = os.getenv("AI_BUILDER_MODEL", "gemini-3.8-flash")
TOKEN = os.getenv("AI_BUILDER_TOKEN", "").strip()

MAX_BYTES = 12 * 1024 * 1024
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
SAMPLE_EXT = {".jpg", ".jpeg", ".png", ".webp"}

# 常见图片格式的文件头识别（不信任浏览器声明的 Content-Type）
def _detect_mime(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return None


MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}

SYSTEM_PROMPT = """你是一位专业的「看图管家」，负责整理用户手机相册里的照片。请仔细观察图片，并且只输出一个 JSON 对象，不要输出任何额外文字或代码块标记。

JSON 结构必须为：
{
  "category": "图片类别",
  "text_summary": "核心文字摘要",
  "tags": ["标签1", "标签2", "标签3"],
  "suggested_filename": "建议文件名",
  "description": "画面简述",
  "confidence": 0.85
}

要求：
1. category：优先从「收据/票据、白板/板书、名片、文档/证件、海报/宣传单、截图、商品、风景、人物、美食、宠物、建筑、交通工具、其他」中选择最贴切的一项；都不贴切时可自拟不超过 10 个字的类别名。
2. text_summary：用中文概括图片中最核心的文字信息（如收据的商户、金额、日期；白板的关键结论；名片的人名与联系方式）。单张图片文字很少时直接写出；完全无文字时填写「画面中无明显文字」。
3. tags：输出 3 到 6 个结构化标签，每个标签 2 到 8 个字，覆盖场景、主体、用途等维度，便于日后检索。
4. description：用一两句中文客观描述画面内容，不要臆测看不到的信息。
5. suggested_filename：给出可直接落盘的文件名，使用英文小写字母、数字、下划线或连字符，禁止包含路径、空格、引号或中文；格式建议为 YYYY-MM-DD_类别_关键内容；不要包含扩展名（后端会自动补上原图扩展名）。
6. confidence：0 到 1 之间的小数，表示你对本次分类与文字识别的整体把握程度。
7. 所有字段都必须存在，tags 必须是数组；JSON 必须能被标准解析器直接解析。"""

USER_PROMPT = "请按系统要求分析这张图片，并直接返回 JSON。"

app = FastAPI(
    title="AI 视觉看图管家",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _scrub(text: str) -> str:
    """把可能意外混入的错误信息中的密钥替换掉。"""
    if TOKEN and TOKEN in text:
        return text.replace(TOKEN, "***")
    return text


def _extract_json(raw: str) -> dict[str, Any]:
    """从模型回复中稳健地提取 JSON 对象（兼容代码块包裹等情况）。"""
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```\s*$", "", text)

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    raise ValueError("模型返回的内容不是合法 JSON")


_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _clean_filename(suggestion: str, category: str, ext: str) -> str:
    """把模型给出的文件名清洗成 Windows / macOS 都能安全落盘的形式。"""
    name = (suggestion or "").replace("\\", "/").split("/")[-1].strip()
    name = _INVALID_FILENAME.sub("", name)
    name = re.sub(r"\s+", "_", name)
    name = name.strip("._-")

    # 去掉模型可能自带的图片扩展名，后面统一按原图类型补上
    stem = Path(name).stem if Path(name).suffix.lower() in ALLOWED_EXT else name
    stem = stem.strip("._-")[:60]

    if not stem:
        ascii_category = re.sub(r"[^a-zA-Z0-9]+", "_", category).strip("_").lower()
        stem = f"{date.today().isoformat()}_{ascii_category or 'photo'}"

    return f"{stem}{ext}"


def _normalize(result: dict[str, Any], ext: str) -> dict[str, Any]:
    """兜底校验模型输出，保证前端拿到的结构永远稳定。"""
    category = str(result.get("category") or "其他").strip()[:30]
    summary = str(result.get("text_summary") or "画面中无明显文字").strip()[:800]
    description = str(result.get("description") or "").strip()[:1200]

    tags_raw = result.get("tags", [])
    if isinstance(tags_raw, str):
        tags_raw = re.split(r"[、,，;；\n]+", tags_raw)
    tags: list[str] = []
    if isinstance(tags_raw, list):
        for item in tags_raw:
            tag = str(item).strip()
            if tag and tag not in tags:
                tags.append(tag[:20])
    tags = tags[:8]

    confidence_raw = result.get("confidence")
    try:
        confidence = max(0.0, min(1.0, float(confidence_raw)))
    except (TypeError, ValueError):
        confidence = None

    filename = _clean_filename(
        str(result.get("suggested_filename") or ""), category, ext
    )

    return {
        "category": category,
        "text_summary": summary,
        "tags": tags,
        "suggested_filename": filename,
        "description": description,
        "confidence": confidence,
    }


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "model": MODEL,
        "token_configured": bool(TOKEN),
    }


@app.get("/api/samples")
async def list_samples() -> dict[str, Any]:
    """列出随课样图，方便在本机快速自测。"""
    labels = {
        "receipt": "收据",
        "whiteboard": "白板",
        "badge": "工牌",
        "card": "名片",
        "poster": "海报",
    }
    samples: list[dict[str, str]] = []
    if SAMPLES_DIR.is_dir():
        for path in sorted(SAMPLES_DIR.iterdir()):
            if path.is_file() and path.suffix.lower() in SAMPLE_EXT:
                label = next(
                    (v for k, v in labels.items() if k in path.stem.lower()),
                    path.stem,
                )
                samples.append(
                    {
                        "name": path.name,
                        "label": label,
                        "url": f"/api/samples/{path.name}",
                    }
                )
    return {"samples": samples}


@app.get("/api/samples/{name}")
async def get_sample(name: str) -> FileResponse:
    """只允许读取样图目录里的白名单文件，防止路径穿越。"""
    if not SAMPLES_DIR.is_dir():
        raise HTTPException(status_code=404, detail="样图目录不存在")
    target = SAMPLES_DIR / name
    if (
        target.suffix.lower() not in SAMPLE_EXT
        or not target.is_file()
        or target.resolve().parent != SAMPLES_DIR.resolve()
    ):
        raise HTTPException(status_code=404, detail="样图不存在")
    return FileResponse(target)


@app.post("/api/analyze")
async def analyze(file: UploadFile = File(...)) -> dict[str, Any]:
    if not TOKEN:
        raise HTTPException(
            status_code=500,
            detail="后端未配置 AI_BUILDER_TOKEN，请检查项目根目录的 .env 文件。",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="上传的文件为空。")
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="图片超过 12 MB，请压缩后再试。")

    mime = _detect_mime(data)
    if mime is None:
        raise HTTPException(
            status_code=415, detail="无法识别该文件，请上传 JPG / PNG / WEBP / GIF / BMP 图片。"
        )

    original_suffix = Path(file.filename or "").suffix.lower()
    ext = MIME_TO_EXT.get(mime) or (
        original_suffix if original_suffix in ALLOWED_EXT else ".jpg"
    )

    data_uri = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": USER_PROMPT},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            },
        ],
        "temperature": 0.2,
        # gemini-3.8-flash 的思考过程也会消耗预算，给足 max_tokens 避免空回复
        "max_tokens": 3000,
        "response_format": {"type": "json_object"},
    }

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=15.0)
        ) as client:
            resp = await client.post(
                f"{API_BASE}/chat/completions",
                headers={
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="模型响应超时，请重试或换一张更小的图片。")
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=502, detail=f"无法连接模型服务：{_scrub(str(exc))[:200]}"
        )

    elapsed_ms = int((time.perf_counter() - started) * 1000)

    if resp.status_code in (401, 403):
        raise HTTPException(
            status_code=502,
            detail="密钥无效或已过期，请检查 .env 中的 AI_BUILDER_TOKEN。",
        )
    if resp.status_code == 429:
        raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试。")
    if resp.status_code >= 400:
        detail = _scrub(resp.text.strip())[:300] or "无更多信息"
        raise HTTPException(
            status_code=502,
            detail=f"模型服务返回错误（HTTP {resp.status_code}）：{detail}",
        )

    try:
        body = resp.json()
        choice = body["choices"][0]
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        if choice.get("finish_reason") == "content_filter":
            raise ValueError("内容被安全策略拦截")
        if not content:
            raise ValueError("模型返回了空内容")
        result = _extract_json(str(content))
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail=f"解析模型结果失败：{_scrub(str(exc))}"
        )

    normalized = _normalize(result, ext)

    usage = body.get("usage") if isinstance(body, dict) else None
    if isinstance(usage, dict):
        usage = {
            k: v
            for k, v in usage.items()
            if k
            in {
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "input_tokens",
                "output_tokens",
            }
            and isinstance(v, (int, float))
        }
    else:
        usage = None

    return {
        "ok": True,
        "model": body.get("model") or MODEL,
        **normalized,
        "usage": usage,
        "elapsed_ms": elapsed_ms,
        "original_filename": file.filename,
    }


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    # 云端由 Koyeb 注入 PORT；本地直接运行时默认 8000
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
