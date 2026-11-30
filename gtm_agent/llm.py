"""One structured Claude call: a system prompt, a user prompt, a Pydantic shape back, and its cost.

Used for every single-shot writing step (style notes, outreach drafts, learning from edits); the
agent's own loop runs on the Claude Agent SDK instead. The model is settings.STYLE_MODEL (the
agent's MODEL), and the cost uses that model's list prices.
"""

from pydantic import BaseModel

from settings import STYLE_MODEL

# Sonnet 5.5 list prices, dollars per token.
PRICE_PER_TOKEN = {"input": 2.00 / 1e6, "output": 10.00 / 1e6, "cache_read": 0.10 / 1e6}


async def structured(system: str, prompt: str, output: type[BaseModel], max_tokens: int = 4_000):
    """Returns (parsed output, cost in dollars). Raises if Claude declines or returns nothing."""
    import anthropic

    client = anthropic.AsyncAnthropic()
    response = await client.messages.parse(
        model=STYLE_MODEL, max_tokens=max_tokens, system=system,
        messages=[{"role": "user", "content": prompt}], output_format=output,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise RuntimeError("Claude didn't return a result")
    usage = response.usage
    cost = (usage.input_tokens * PRICE_PER_TOKEN["input"] + usage.output_tokens * PRICE_PER_TOKEN["output"]
            + (usage.cache_read_input_tokens or 0) * PRICE_PER_TOKEN["cache_read"])
    return response.parsed_output, cost
