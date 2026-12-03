"""图片识图：让视觉模型给导入的图片素材写一段概述。

剧本导入时，线索图、玩家 handout、KP 侧的标注地图往往只能拿到 OCR 文本——OCR 只说
「图上有哪些字」，说不出「这张图画的是什么」。KP 打开剧本时因此看不出这张图该在
什么时候交给玩家。本模块把一张图片交给平台的多模态模型，拿回 3–6 句中文概述。

设计要点：

1. **只走 chat/completions**：图片以 ``image_url`` 的 data URI 塞进 user 消息，请求体
   与其它调用共用 :func:`trpg_server.agents.ai_request.build_request_payload`
   （请求模板 + 输出长度策略），不新造一套发送参数；
2. **平台选择优先「声明支持视觉」**：平台用途里勾了 ``vision`` 的按管理员排序优先用，
   失败再顺延到下一个声明了视力的平台。**没有任何平台声明**时做一次保守探测——在
   普通对话平台上试一次，400/不支持立刻返回 ``ok=False`` 并带可读原因，绝不反复重试
   （导入一次可能带十几张图，每张都试三遍会把导入拖成几分钟）；
3. **永不抛异常**：识图是锦上添花。任何失败（没平台、超时、模型看不懂图、响应不是
   JSON）都退化成 ``ok=False`` + 可读 ``reason``，由导入流程记进 warning，图片本身
   照常落盘、照常进剧本。

返回值统一是 ``{"ok": bool, "text": str, "model": str, "reason": str}``：调用方只读
这四个键，不必关心平台差异。
"""
from __future__ import annotations

import base64
import logging
from typing import Any, Mapping

from trpg_server.agents.ai_request import build_request_payload
from trpg_server.agents.http_retry import post_with_retry
from trpg_server.ai_platform_resolver import (
    CAPABILITY_CHAT,
    CAPABILITY_VISION,
    is_platform_available,
    mark_platform_failure,
    mark_platform_success,
    resolve_platform_targets,
)

logger = logging.getLogger(__name__)

# 提示词刻意短而具体：目标是一段「KP 看得懂图里有什么」的说明，不是自由创作。
DEFAULT_PROMPT = (
    "请用 3–6 句中文描述这张图给跑团主持人看：画面主体、可见文字、地点线索、"
    "任何像是给玩家的道具/文件特征；不要编造画面里没有的内容。"
)

# 单张图最多要 400 token：3–6 句中文绰绰有余，超出的部分只会是模型自由发挥。
DESCRIBE_MAX_TOKENS = 400
# 识图超时夹取范围：导入是后台任务，但不能让一张图占住几十秒后还按默认的 60s 重试。
MIN_DESCRIBE_TIMEOUT_SECONDS = 20
MAX_DESCRIBE_TIMEOUT_SECONDS = 90

_MIME_BY_SIGNATURE: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)


class VisionError(RuntimeError):
    """一次识图请求失败；``status_code`` 用于决定平台健康缓存的时长。"""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _result(ok: bool, *, text: str = "", model: str = "", reason: str = "") -> dict[str, Any]:
    return {"ok": bool(ok), "text": str(text or ""), "model": str(model or ""), "reason": str(reason or "")}


def guess_mime(raw: bytes, mime: str = "") -> str:
    """确定图片 MIME：显式 ``image/*`` 优先，其次按文件头魔数，最后兜底 PNG。"""
    declared = str(mime or "").strip().lower()
    if declared.startswith("image/"):
        return declared
    head = bytes(raw or b"")[:16]
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    for signature, value in _MIME_BY_SIGNATURE:
        if head.startswith(signature):
            return value
    return "image/png"


def image_data_uri(raw: bytes, mime: str = "") -> str:
    """``data:image/png;base64,...``：OpenAI 兼容接口的图片入参格式。"""
    encoded = base64.b64encode(bytes(raw or b"")).decode("ascii")
    return f"data:{guess_mime(raw, mime)};base64,{encoded}"


def build_messages(raw: bytes, mime: str = "", prompt: str = "") -> list[dict[str, Any]]:
    """构造识图请求的 messages：一段文字要求 + 一张图（data URI）。"""
    text = str(prompt or "").strip() or DEFAULT_PROMPT
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": image_data_uri(raw, mime)}},
            ],
        }
    ]


def extract_text(payload: Any) -> str:
    """从 chat/completions 响应里取正文。

    兼容两种常见形态：``message.content`` 是字符串；或是分段数组
    （``[{"type": "text", "text": "..."}]``，部分多模态网关这么回）。模型把答案
    写进 ``reasoning_content`` 时也接受——有内容总比空描述强。
    """
    choices = payload.get("choices") if isinstance(payload, Mapping) else None
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], Mapping) else None
    if not isinstance(message, Mapping):
        return ""
    content = message.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping):
                value = item.get("text") if item.get("text") is not None else item.get("content")
                if isinstance(value, str) and value.strip():
                    parts.append(value.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        content = "\n".join(parts)
    text = str(content or "").strip()
    if text:
        return text
    return str(message.get("reasoning_content") or "").strip()


def _clamp_timeout(value: Any) -> int:
    try:
        timeout = int(value)
    except (TypeError, ValueError):
        timeout = MAX_DESCRIBE_TIMEOUT_SECONDS
    return max(MIN_DESCRIBE_TIMEOUT_SECONDS, min(MAX_DESCRIBE_TIMEOUT_SECONDS, timeout))


def _response_excerpt(response: Any, limit: int = 160) -> str:
    try:
        body = str(getattr(response, "text", "") or "")
    except Exception:  # noqa: BLE001 - 读响应正文失败不该盖住真正的错误
        body = ""
    body = " ".join(body.split())
    return body[:limit]


_UNSUPPORTED_IMAGE_HINTS = {
    400: "平台拒绝了这个请求（HTTP 400），该模型可能不支持图片输入",
    404: "接口或模型不存在（HTTP 404）",
    413: "图片太大被拒（HTTP 413）",
    415: "不支持该图片类型（HTTP 415）",
    422: "平台无法解析这次请求（HTTP 422）",
}


def _status_reason(status: int, response: Any) -> str:
    hint = _UNSUPPORTED_IMAGE_HINTS.get(status)
    if hint is None:
        if status in {401, 403}:
            hint = f"平台鉴权失败（HTTP {status}），请检查 API Key"
        else:
            hint = f"平台返回 HTTP {status}"
    excerpt = _response_excerpt(response)
    return f"{hint}：{excerpt}" if excerpt else hint


def _post_describe(
    target: Mapping[str, Any],
    raw: bytes,
    mime: str,
    prompt: str,
    *,
    config_dir: Any,
) -> str:
    """对一个平台发一次识图请求，成功返回正文，失败抛 :class:`VisionError`。"""
    from trpg_server.agents.config import load_ai_runtime_config

    platform = str(target.get("platform") or "")
    model = str(target.get("model") or "")
    payload = build_request_payload(
        platform,
        model,
        build_messages(raw, mime, prompt),
        runtime_config=load_ai_runtime_config(config_dir),
        config_dir=config_dir,
        params={"temperature": 0.2},
    )
    headers = {str(key): str(value) for key, value in dict(target.get("headers") or {}).items()}
    headers.setdefault("Content-Type", "application/json")
    has_auth = any(str(key).lower() == "authorization" for key in headers)
    if target.get("api_key") and not has_auth:
        headers["Authorization"] = f"Bearer {target['api_key']}"
    response = post_with_retry(
        str(target.get("endpoint") or ""),
        headers=headers,
        payload=payload,
        timeout=_clamp_timeout(target.get("timeout")),
        # 刻意不重试：识图失败只损失一段描写，反复重试会把导入拖慢且照样失败。
        max_retries=0,
        label="vision_describe",
        platform=platform or None,
    )
    status = int(getattr(response, "status_code", 0) or 0)
    if status >= 400:
        raise VisionError(_status_reason(status, response), status_code=status)
    try:
        data = response.json()
    except Exception as exc:  # noqa: BLE001 - 网关错误页/HTML 也会走到这里
        raise VisionError(f"平台响应不是合法 JSON：{exc}") from exc
    text = extract_text(data)
    if not text:
        raise VisionError("平台没有返回任何描述")
    return text


def _candidate_targets(config_dir: Any) -> tuple[list[tuple[dict[str, Any], bool]], list[str]]:
    """候选平台，按尝试顺序返回 ``(candidates, cooling_down)``。

    ``candidates`` 是 ``[(target, declared)]``：``declared=True`` 表示该平台在用途里
    明确声明了视觉能力；``declared=False`` 的是**保守探测**平台（普通对话平台），最多
    一个、只试一次——没有平台声明视觉时的兜底。

    ``cooling_down`` 是因为「最近识图失败」被跳过的普通对话平台 id：没有任何候选时，
    用它给出比「没有可用的 AI 平台」更准确的原因。
    """
    declared = resolve_platform_targets(config_dir, CAPABILITY_VISION)
    candidates: list[tuple[dict[str, Any], bool]] = [(target, True) for target in declared]
    declared_ids = {str(target.get("platform") or "") for target in declared}
    cooling_down: list[str] = []
    for target in resolve_platform_targets(config_dir, CAPABILITY_CHAT):
        platform_id = str(target.get("platform") or "")
        if platform_id in declared_ids:
            continue
        # 该平台最近识图就失败过（健康缓存里记着）：不再探测，直接当作不可用，
        # 免得多张图片各自撞一次同样的 400。
        if not is_platform_available(platform_id, CAPABILITY_VISION):
            cooling_down.append(platform_id)
            continue
        candidates.append((target, False))
        break
    return candidates, cooling_down


def describe_image(
    raw: bytes,
    mime: str,
    *,
    prompt: str = "",
    config_dir: Any = None,
) -> dict[str, Any]:
    """让视觉模型概述一张图片。

    Args:
        raw: 图片原始字节。
        mime: 图片 MIME（``""`` 时按文件头推断）。
        prompt: 覆盖默认提示词的额外要求；留空用 :data:`DEFAULT_PROMPT`。
        config_dir: 平台配置根目录；``None`` 时按运行时约定解析。

    Returns:
        ``{"ok": bool, "text": str, "model": str, "reason": str}``。任何失败都返回
        ``ok=False`` 并给出可读 ``reason``，**绝不抛异常**。
    """
    try:
        if not raw:
            return _result(False, reason="图片内容为空")
        candidates, cooling_down = _candidate_targets(config_dir)
        if not candidates:
            if cooling_down:
                # 平台在，只是最近识图失败过（健康缓存里记着）：说清楚是哪家，别让用户
                # 以为「根本没配平台」。
                return _result(
                    False,
                    reason=(
                        f"平台「{'、'.join(cooling_down)}」最近识图失败过，本次导入跳过；"
                        "可在设置里改用支持图片的模型，或稍后重新导入"
                    ),
                )
            return _result(
                False,
                reason="没有可用的 AI 平台（需启用平台并勾选「对话 / KP」用途）",
            )
        reasons: list[str] = []
        for target, declared in candidates:
            platform = str(target.get("platform") or "")
            model = str(target.get("model") or "")
            try:
                text = _post_describe(target, raw, mime, prompt, config_dir=config_dir)
            except Exception as exc:  # noqa: BLE001 - 任何失败都只降级，不中断导入
                reason = str(exc).strip() or exc.__class__.__name__
                reasons.append(f"{platform or '未命名平台'}：{reason}")
                mark_platform_failure(
                    platform,
                    CAPABILITY_VISION,
                    status_code=getattr(exc, "status_code", None),
                )
                logger.info(
                    "vision_describe_failed platform=%s model=%s declared=%s error=%s",
                    platform,
                    model,
                    declared,
                    reason,
                )
                # 探测平台只试一次：没有平台声明视觉时，一次失败就等于「这个平台不行」。
                continue
            mark_platform_success(platform, CAPABILITY_VISION)
            return _result(True, text=text, model=model)
        reason = "；".join(reasons[-2:]) if reasons else "识图失败"
        return _result(False, reason=reason)
    except Exception as exc:  # noqa: BLE001 - 兜底：识图绝不能让导入流程看见异常
        logger.warning("vision_describe_crashed error=%s", exc)
        return _result(False, reason=f"识图异常：{exc}")


def make_vision_callback(config_dir: Any = None, *, prompt: str = "") -> Any:
    """给导入流程用的回调：``(raw, mime) -> describe_image(...)``。

    导入流程只关心「给我一个可调用对象，签名是 (bytes, str) -> dict」，不关心平台
    解析细节；需要换实现（测试替身、其它供应商）时在外面换掉这个回调即可。
    """

    def describe(raw: bytes, mime: str = "") -> dict[str, Any]:
        return describe_image(raw, mime, prompt=prompt, config_dir=config_dir)

    return describe


__all__ = [
    "DEFAULT_PROMPT",
    "DESCRIBE_MAX_TOKENS",
    "VisionError",
    "build_messages",
    "describe_image",
    "extract_text",
    "guess_mime",
    "image_data_uri",
    "make_vision_callback",
]
