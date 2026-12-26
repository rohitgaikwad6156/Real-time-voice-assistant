"""Service layer. Lazy public exports avoid registry/session import cycles.

Feature routers and tools can import their own submodules without eagerly
creating the Gemini registry or opening any provider connection.
"""
from importlib import import_module

_EXPORTS = {
    **{name: 'gemini_client' for name in (
        'GeminiError', 'GeminiConfigError', 'GeminiConnectionError',
        'GeminiLiveConfig', 'GeminiLiveSession', 'GeminiLiveClient',
        'get_gemini_config', 'get_gemini_client')},
    **{name: 'session_manager' for name in (
        'SessionManager', 'VoiceSession', 'handle_voice_websocket',
        'session_manager', 'validate_message')},
    **{name: 'tool_executor' for name in ('ToolExecutor', 'get_default_tool_executor')},
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module(f'{__name__}.{_EXPORTS[name]}'), name)
    globals()[name] = value
    return value
