"""Answer schemas for a Claude model reached over an OpenAI-compatible gateway.

Imported where such a model is built, not at the top of a module: it brings
Anthropic's SDK in, which is slow to import.
"""

from typing import override

from pydantic_ai._json_schema import JsonSchema, JsonSchemaTransformerWithOutputOverride
from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer
from pydantic_ai.providers.anthropic import AnthropicJsonSchemaTransformer


class _AnswerTransformer(AnthropicJsonSchemaTransformer):
    """An answer schema in the subset Claude's structured outputs accept.

    Always the strict rewrite: Claude refuses the whole request over a keyword it
    does not support, whether or not the answer was declared strict. The limits it
    takes out move into the descriptions, and Pydantic still checks the answer
    against them.
    """

    @override
    def walk(self) -> JsonSchema:
        self.strict = True
        return super().walk()


class ClaudeAnswerSchemaTransformer(
    OpenAIJsonSchemaTransformer, JsonSchemaTransformerWithOutputOverride
):
    """Tools go out as on any OpenAI-compatible model; only the answer schema is rewritten."""

    output_object_transformer = _AnswerTransformer
