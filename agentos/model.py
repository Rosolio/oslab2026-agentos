"""模型接口。

第一版只暴露一个 `complete(system, user) -> str` 接口：
- LocalModel：离线、确定性的抽取式实现，方便无网络演示与故障实验。
- AnthropicModel：通过官方 Anthropic SDK 调用 Claude，设置 AGENTOS_MODEL=anthropic 启用。
"""

import os
import re
import time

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

    def __init__(self, model_id: str = None, max_tokens: int = 4096):
        import anthropic  # 延迟导入，未安装时不影响离线模式

        self.client = anthropic.Anthropic()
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
        return "".join(block.text for block in response.content if block.type == "text")


def build_model():
    kind = os.environ.get("AGENTOS_MODEL", "local").lower()
    if kind == "anthropic":
        return AnthropicModel()
    if kind != "local":
        raise ValueError(f"未知的模型后端: {kind}（可选 local / anthropic）")
    return LocalModel()
