"""Negotiate a text-generation interface without guessing capabilities from model names."""

import json
import os
import re
from datetime import UTC, datetime, timedelta

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from pydantic import Field

from .models import Model


class Action(Model):
    name: str
    arguments: dict


class Actions(Model):
    actions: list[Action] = Field(min_length=1, max_length=8)


def provider():
    return os.getenv("TRAVEL_LLM_PROVIDER", "groq").strip().lower()


def default_model():
    if provider() == "groq":
        return os.getenv("GROQ_MODEL") or "openai/gpt-oss-20b"
    if provider() == "ollama":
        return os.getenv("OLLAMA_MODEL")
    return os.getenv("OPENAI_MODEL") or "gpt-4.1-mini"


def client():
    if provider() == "groq":
        key = os.getenv("GROQ_API_KEY", "").strip()
        if not key:
            raise ValueError("The server is missing its Groq configuration.")
        return OpenAI(
            api_key=key,
            base_url="https://api.groq.com/openai/v1",
            timeout=30,
            max_retries=1,
        )
    if provider() == "ollama":
        return OpenAI(
            api_key="ollama",
            base_url="http://127.0.0.1:11434/v1",
            timeout=65,
            max_retries=1,
        )
    if provider() != "openai":
        raise ValueError("Unknown TRAVEL_LLM_PROVIDER.")
    if not os.getenv("OPENAI_API_KEY"):
        raise ValueError("Configure OPENAI_API_KEY on the backend.")
    return OpenAI(timeout=30, max_retries=1)


def compact_schema(schema):
    """Keep constraints, inline local Pydantic refs and trim descriptive metadata."""
    root = schema["parameters"]

    def clean(node):
        if isinstance(node, list):
            return [clean(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return clean(root["$defs"][node["$ref"].split("/")[-1]])
        return {
            k: clean(v)
            for k, v in node.items()
            if k not in {"$defs", "title", "default"}
        }

    parameters = clean(root)
    if schema["name"] == "interpret_trip" and "budget" in parameters.get(
        "properties", {}
    ):
        # Pydantic's Decimal schema also permits arbitrary strings like "USD 1500".
        parameters["properties"]["budget"] = {
            "anyOf": [{"type": "number", "exclusiveMinimum": 0}, {"type": "null"}],
            "description": "Party budget as a number. Put the ISO currency code in currency.",
        }
    return schema | {"parameters": parameters}


class Dialogue:
    def __init__(self, ai, model, system, context, schemas):
        self.ai, self.model, self.system, self.schemas = ai, model, system, schemas
        self.modes = ["responses", "chat", "responses-json", "chat-json"]
        self.groq = provider() == "groq"
        self.completion_limit = int(os.getenv("TRAVEL_MAX_COMPLETION_TOKENS", "1600"))
        if not 1 <= self.completion_limit <= 8192:
            raise ValueError("TRAVEL_MAX_COMPLETION_TOKENS must be between 1 and 8192")
        if self.groq:
            self.modes = ["chat"]
        elif provider() == "ollama":
            self.modes = ["chat", "chat-json"]
        requested = "auto" if self.groq else os.getenv("OPENAI_API_MODE", "auto")
        if requested != "auto":
            if requested not in self.modes:
                raise ValueError("Unknown OPENAI_API_MODE for this provider.")
            self.modes = [requested]
        self.context = [
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)}
        ]
        self.previous = None
        self.outputs = []
        self.messages = []
        self.mode = None

    def step(self):
        while self.modes:
            mode = self.modes[0]
            if self.mode != mode:
                self.previous = None
                self.messages = [
                    {"role": "system", "content": self.system},
                    *self.context,
                ]
                self.mode = mode
            try:
                if mode == "responses":
                    payload = (
                        {"previous_response_id": self.previous, "input": self.outputs}
                        if self.previous
                        else {"input": self.context}
                    )
                    reply = self.ai.responses.create(
                        model=self.model,
                        instructions=self.system,
                        tools=[
                            {"type": "function", **s, "strict": False}
                            for s in self.schemas
                        ],
                        tool_choice="required",
                        **payload,
                    )
                    self.previous = reply.id
                    self.outputs = []
                    return [
                        (c.call_id, c.name, c.arguments)
                        for c in reply.output
                        if c.type == "function_call"
                    ]
                if mode == "chat":
                    r = self.ai.chat.completions.create(
                        model=self.model,
                        messages=self.messages,
                        **(
                            {
                                "tool_choice": "required",
                                "parallel_tool_calls": False,
                                "reasoning_effort": "low",
                                "max_completion_tokens": self.completion_limit,
                            }
                            if self.groq
                            else {
                                "tool_choice": "required",
                                "parallel_tool_calls": False,
                                "max_completion_tokens": self.completion_limit,
                            }
                            if provider() == "openai"
                            else {}
                        ),
                        tools=[
                            {
                                "type": "function",
                                "function": compact_schema(s) if self.groq else s,
                            }
                            for s in self.schemas
                        ],
                    )
                    usage = getattr(r, "usage", None)
                    self.response_model = getattr(r, "model", None)
                    self.usage = (
                        usage.model_dump(
                            include={
                                "prompt_tokens",
                                "completion_tokens",
                                "total_tokens",
                            }
                        )
                        if usage
                        else None
                    )
                    msg = r.choices[0].message
                    self.messages.append(
                        msg.model_dump(
                            include={"role", "content", "tool_calls"}, exclude_none=True
                        )
                    )
                    return [
                        (c.id, c.function.name, c.function.arguments)
                        for c in msg.tool_calls or []
                    ]
                instruction = (
                    self.system
                    + ' Return JSON only: {"actions":[{"name":"tool","arguments":{}}]}. Tools: '
                    + json.dumps(self.schemas)
                )
                # A user-only transcript also works for older models without a system role.
                prompt = (
                    instruction
                    + "\nConversation and executed tool results:\n"
                    + json.dumps(self.context)
                )
                if mode == "responses-json":
                    content = self.ai.responses.create(
                        model=self.model, input=prompt
                    ).output_text
                else:
                    content = (
                        self.ai.chat.completions.create(
                            model=self.model,
                            messages=[{"role": "user", "content": prompt}],
                        )
                        .choices[0]
                        .message.content
                    )
                try:
                    raw = (content or "").strip()
                    if raw.startswith("```") and raw.endswith("```"):
                        raw = raw.partition("\n")[2][:-3].strip()
                    actions = Actions.model_validate_json(raw).actions
                except ValueError:
                    self.feedback("Invalid JSON. Return the required actions object.")
                    return []
                return [
                    (str(i), a.name, json.dumps(a.arguments))
                    for i, a in enumerate(actions)
                ]
            except APIStatusError as exc:
                if self.groq:
                    if exc.code == "tool_use_failed":
                        self.feedback(
                            "Retry with one valid tool call matching its JSON schema."
                        )
                        return []
                    raise
                if exc.status_code not in (400, 404, 405, 422):
                    raise
                self.modes.pop(0)
        raise ValueError(
            "Selected model rejected all supported text and function-calling interfaces."
        )

    def feedback(self, message):
        entry = {"role": "user", "content": message}
        self.context.append(entry)
        self.messages.append(entry)
        self.outputs.append(entry)

    def accept(self, call, result):
        cid, name, args = call
        content = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        self.context.append(
            {
                "role": "user",
                "content": json.dumps(
                    {"executed": name, "arguments": args, "result": result}
                ),
            }
        )
        if self.mode == "responses":
            self.outputs.append(
                {"type": "function_call_output", "call_id": cid, "output": content}
            )
        elif self.mode == "chat":
            self.messages.append(
                {"role": "tool", "tool_call_id": cid, "content": content}
            )


def failure_reason(exc):
    """Expose the provider limit category, never account names or upstream text."""
    status = getattr(exc, "status_code", None)
    if status == 429:
        category = re.search(
            r"(tokens|requests) per (minute|day)", str(exc), re.IGNORECASE
        )
        message = (
            f"Model rate limit (429, {category[0].lower() if category else 'quota'})."
        )
        response = getattr(exc, "response", None)
        delay = (
            response.headers.get("retry-after", "").strip()
            if response is not None
            else ""
        )
        if re.fullmatch(r"[0-9]{1,7}", delay) and int(delay) > 0:
            if int(delay) < 60:
                return f"{message} The provider suggests retrying in {delay} seconds."
            # Round up so the displayed minute never precedes the provider's delay.
            retry_at = datetime.now(UTC) + timedelta(seconds=int(delay))
            if retry_at.second or retry_at.microsecond:
                retry_at = retry_at.replace(second=0, microsecond=0) + timedelta(
                    minutes=1
                )
            return f"{message} The provider suggests retrying at {retry_at:%H:%M UTC on %b %d}."
        return f"{message} Retry after replenishment."
    if isinstance(exc, APITimeoutError):
        return "The planning model took too long to respond. Try again shortly."
    if isinstance(exc, APIConnectionError):
        return "The planning model could not be reached. Try again shortly."
    return f"Model request failed ({status or type(exc).__name__}). Check access and quota."


def recoverable(exc):
    status = getattr(exc, "status_code", 0) or 0
    return (
        isinstance(exc, APIConnectionError)
        or status in {408, 413, 429}
        or status >= 500
    )
