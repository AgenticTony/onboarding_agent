"""One implementation of the ``LLMClient`` protocol per provider.

Exactly two exist: :class:`~app.llm.providers.anthropic_client.AnthropicLLMClient`
through the official SDK and :class:`~app.llm.providers.fake_client.FakeLLMClient`
for tests. The registry (:mod:`app.llm.registry`) is the only code that
constructs either; nothing else may.
"""
