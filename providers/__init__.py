"""Provider 接口层：对话/生图/生视频/语音按能力分档，可混搭。

见 providers/README.md（三套模式对比表与架构口径）。
"""
from .base import (  # noqa: F401
    CAPABILITIES,
    ChatProvider,
    FallbackChatProvider,
    MediaProvider,
    NotConfiguredProvider,
    ProviderError,
    RateLimiter,
    VoiceProvider,
    build_context_messages,
    format_tagged_message,
    load_provider_config,
    select_provider,
)
from .action_parse import parse_reply  # noqa: F401
