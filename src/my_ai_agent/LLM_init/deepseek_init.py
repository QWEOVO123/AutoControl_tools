import os
from typing import Literal

from dotenv import load_dotenv
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_deepseek import ChatDeepSeek

from ..deepseek_api import ATTACHMENT_REFERENCES

ReasoningEffort = Literal["none", "low", "high", "max"]
DEFAULT_REASONING_EFFORT: ReasoningEffort = "high"
OutputMode = Literal["text", "json"]


class AgentChatDeepSeek(ChatDeepSeek):
    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        messages = self._convert_input(input_)
        payload = super()._get_request_payload(messages, stop=stop, **kwargs)
        references = ATTACHMENT_REFERENCES.get() or {}
        replay_reasoning = payload.get("tools") and payload.get("reasoning_effort") != "none"
        for original, outgoing in zip(messages.to_messages(), payload["messages"], strict=True):
            if replay_reasoning and isinstance(original, AIMessage):
                # DeepSeek needs reasoning from earlier assistant messages when tools are supplied.
                outgoing["reasoning_content"] = original.additional_kwargs.get("reasoning_content") or ""
            if outgoing["role"] != "user":
                continue
            files = [
                {"type": "file", "file_id": references[key]}
                for key in original.additional_kwargs.get("attachment_ids", ())
                if key in references
            ]
            if files:
                content = outgoing["content"]
                text_blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
                outgoing["content"] = [*files, *text_blocks]
        if self.model_name in {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"}:
            self._attach_local_images(messages.to_messages(), payload)
        return payload

    @staticmethod
    def _attach_local_images(messages, payload):
        from pathlib import Path

        from ..Tools._common import is_sensitive
        from ..Tools.local_harness import image_data_url

        images = []
        for message in reversed(messages):
            if not isinstance(message, ToolMessage):
                break
            artifact = message.artifact
            if not isinstance(artifact, dict) or not artifact.get("local_image"):
                continue
            try:
                path = Path(artifact["local_image"]).resolve(strict=True)
                if not is_sensitive(path):
                    url = image_data_url(path)
                    images.append({"type": "image_url", "image_url": {"url": url}})
            except (OSError, ValueError):
                continue
            if len(images) >= 4:
                break
        if images:
            payload["messages"].append({"role": "user", "content": [
                {"type": "text", "text": "以下是刚才的本地图片工具返回的图片。请按原任务继续。"},
                *reversed(images),
            ]})


def LLM_init(
    *, check_connection: bool = True, reasoning_effort: ReasoningEffort = DEFAULT_REASONING_EFFORT,
    output_mode: OutputMode = "text",
) -> BaseChatModel:
    load_dotenv()
    api_key = os.getenv("DEEPSEEK_API_KEY")

    if not api_key:
        raise ValueError("请在env文件中配置deepseek_api_key")
    print("正在初始化")
    llm = AgentChatDeepSeek(
        model=os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
        api_key=api_key,
        timeout=60,
        use_responses_api=False,
        stream_usage=True,
        reasoning_effort=reasoning_effort,
        model_kwargs={"response_format": {"type": "json_object"}} if output_mode == "json" else {},
    )
    if check_connection:
        try:
            response = llm.invoke("仅回复OK")
        except Exception as e:
            raise RuntimeError(f"LLM API 测试失败: {e}") from e
        print(f"[LLM] 测试响应: {response.content}")
    print("[LLM] 模型初始化成功")
    return llm
