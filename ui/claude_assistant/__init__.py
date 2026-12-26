"""ui/claude_assistant/ — Claude Assistant package (Agent SDK).

The widget is imported when it is asked for: logic_image.py, a helper that only draws,
would otherwise load the whole chat with the Agent SDK for each picture.
"""

__all__ = ["ClaudeAssistantWidget"]


def __getattr__(name: str):
    if name == "ClaudeAssistantWidget":
        from ui.claude_assistant.widget import ClaudeAssistantWidget
        return ClaudeAssistantWidget
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
