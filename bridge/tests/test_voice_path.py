from afk_mode_bridge.voice_path import _spoken_prompt


def test_spoken_prompt_includes_short_context_label():
    assert _spoken_prompt("What should we do?", "  billing   migration ", "Alex") == (
        "Hi Alex, this is your agent working on billing migration. "
        "I had a question for you. What should we do?"
    )


def test_spoken_prompt_without_context_label():
    assert _spoken_prompt("What should we do?", "  ", "") == (
        "Hi, your agent has a question for you. What should we do?"
    )
