"""模型接口。

模型后端统一暴露 `complete(system, user) -> str` 接口：
- LocalModel：离线、确定性的抽取式实现，方便无网络演示与故障实验。
- AnthropicModel：通过官方 Anthropic SDK 调用 Claude，设置 AGENTOS_MODEL=anthropic 启用。
- DeepSeekModel：通过 DeepSeek Chat Completions API 生成内容。
"""

import json
import os
import re
import time
import threading
import urllib.error
import urllib.request

from . import config

SYSTEM_SUMMARY = (
    "你是课程资料整理助手。请用不超过 150 字提炼给定课程文本的要点，"
    "只输出摘要正文，不要添加标题或解释。"
)
SYSTEM_QUESTIONS = (
    "你是课程资料整理助手。请根据给定课程文本生成两道带答案的复习题，"
    "格式为“问题：...\\n答案：...”，只输出题目和答案。"
)

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "is", "are", "was", "were",
    "be", "been", "it", "this", "that", "for", "on", "with", "as", "by", "at",
    "from", "which", "can", "will", "each", "its", "their", "also", "into",
    "when", "than", "then", "there", "these", "those", "has", "have", "not",
}


def _sentences(text: str):
    return [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", text) if s.strip()]


def _score(sentence: str):
    words = re.findall(r"[A-Za-z][A-Za-z0-9_-]+", sentence.lower())
    return sum(1 for w in words if w not in _STOPWORDS and len(w) > 2)


def _top_sentences(text: str, limit: int = 3):
    sentences = _sentences(text)
    if not sentences:
        return [text.strip()[:300]] if text.strip() else []
    ranked = sorted(range(len(sentences)), key=lambda i: _score(sentences[i]), reverse=True)
    picked = sorted(ranked[:limit])
    return [sentences[i] for i in picked]


class LocalModel:
    """离线抽取式模型：句子打分选摘要，再用关键句模板生成复习题。"""

    def complete(self, system: str, user: str) -> str:
        slow = float(os.environ.get("AGENTOS_INJECT_SLOW", "0") or 0)
        if slow > 0:
            time.sleep(slow)
        if "复习题" in system:
            return self._questions(user)
        return self._summary(user)

    def _summary(self, text: str) -> str:
        picked = _top_sentences(text, 3)
        summary = " ".join(picked)
        return summary[:600] if summary else "（本段没有可提炼的内容）"

    def _questions(self, text: str) -> str:
        picked = _top_sentences(text, 2)
        lines = []
        for i, sentence in enumerate(picked, 1):
            words = [
                w for w in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", sentence)
                if w.lower() not in _STOPWORDS
            ]
            keyword = words[0] if words else sentence[:12]
            lines.append(f"问题{i}：{keyword} 在课程资料中指什么？")
            lines.append(f"答案{i}：{sentence}")
        return "\n".join(lines) if lines else "（本段没有足够内容生成复习题）"


class AnthropicModel:
    """可选的真实模型后端，使用官方 anthropic SDK。"""

    def __init__(self, model_id: str = None, max_tokens: int = config.OUTPUT_LIMIT):
        import anthropic  # 延迟导入，未安装时不影响离线模式

        self.client = anthropic.Anthropic(max_retries=0)
        self.model_id = model_id or os.environ.get("AGENTOS_MODEL_ID", "claude-opus-5-5")
        self.max_tokens = max_tokens

    def __getstate__(self):
        return {"model_id": self.model_id, "max_tokens": self.max_tokens}

    def __setstate__(self, state):
        self.__init__(model_id=state["model_id"], max_tokens=state["max_tokens"])

    def complete(self, system: str, user: str) -> str:
        response = self.client.messages.create(
            model=self.model_id,
            max_tokens=self.max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        self.usage = (response.usage.input_tokens, response.usage.output_tokens)
        return "".join(block.text for block in response.content if block.type == "text")


class DeepSeekAuthError(RuntimeError):
    """服务明确拒绝本次凭证。"""


class DeepSeekModel:
    """DeepSeek OpenAI-compatible chat completions backend."""

    API_URL = "https://api.deepseek.com/chat/completions"

    def __init__(self, api_key: str, model_id: str = None, timeout: float = 60):
        if not api_key:
            raise ValueError("使用 DeepSeek 时必须提供 API Key")
        self.api_key = api_key
        self.model_id = model_id or os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
        self.timeout = timeout

    def __getstate__(self):
        # ToolRuntime runs model calls in a child process. The key is copied only
        # through process memory and is never written to the task database.
        return {
            "api_key": self.api_key,
            "model_id": self.model_id,
            "timeout": self.timeout,
        }

    def __setstate__(self, state):
        self.__init__(**state)

    def validate_credentials(self):
        """Check the API key with the model-list endpoint without sending document text."""
        request = urllib.request.Request(
            "https://api.deepseek.com/models",
            headers={"Authorization": f"Bearer {self.api_key}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403}:
                raise DeepSeekAuthError(
                    "DeepSeek API Key 无效或无权访问。请检查完整密钥后重试。"
                ) from exc
            raise RuntimeError(
                f"DeepSeek API 验证失败（HTTP {exc.code}）"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"无法连接 DeepSeek API：{exc.reason}") from exc

        if not isinstance(payload.get("data"), list):
            raise RuntimeError("DeepSeek API 验证响应格式异常")
        return True

    def complete(self, system: str, user: str) -> str:
        body = json.dumps(
            {
                "model": self.model_id,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "temperature": 0.2,
                "max_tokens": config.OUTPUT_LIMIT,
                "stream": False,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            self.API_URL,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403}:
                raise DeepSeekAuthError("DeepSeek 拒绝了当前密钥，请重新验证。") from exc
            raise RuntimeError(
                f"DeepSeek API 请求失败（HTTP {exc.code}）"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"无法连接 DeepSeek API：{exc.reason}") from exc
        except (TimeoutError, OSError) as exc:
            raise RuntimeError(f"DeepSeek API 网络请求失败：{exc}") from exc

        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("DeepSeek API 返回内容格式异常") from exc
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("DeepSeek API 返回了空内容")
        usage = payload.get("usage") or {}
        self.usage = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
        return content.strip()


class DeepSeekSession:
    """GUI 会话只共享已验证的客户端。隔离进程只接收单次请求的客户端。"""

    def __init__(self):
        self.model_id = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
        self.name = f"DeepSeekModel/{self.model_id}"
        self._lock = threading.Lock()
        self._client = None
        self._use_env = True

    def current(self):
        with self._lock:
            return self._client

    def set_verified(self, client):
        if client.model_id != self.model_id:
            raise ValueError("模型已变化，请重新审批")
        with self._lock:
            self._client = client

    def clear(self):
        with self._lock:
            self._client = None
            self._use_env = False

    def environment_key(self):
        with self._lock:
            return os.getenv("DEEPSEEK_API_KEY", "").strip() if self._use_env else ""


def build_model(api_key: str = None, prompt_for_key: bool = True):
    kind = os.environ.get("AGENTOS_MODEL", "local").lower()
    if kind == "anthropic":
        return AnthropicModel()
    if kind == "deepseek":
        key = api_key or os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not key and prompt_for_key:
            from getpass import getpass

            key = getpass("请输入 DeepSeek API Key（输入不会显示）: ").strip()
        if not key:
            raise ValueError("没有输入 DeepSeek API Key，已取消任务处理")
        return DeepSeekModel(key)
    if kind != "local":
        raise ValueError(f"未知的模型后端: {kind}（可选 local / anthropic / deepseek）")
    return LocalModel()
