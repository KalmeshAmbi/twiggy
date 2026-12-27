from types import SimpleNamespace

import pytest
from google.genai import types

from app import agent
from app.agent.conversation import commerce_turn, offline_answer, permits_cart_tools
from app.auth import Principal
from app.config import Settings


@pytest.mark.parametrize(
    ("message", "meal_context", "shopping", "can_edit"),
    [
        ("Explain photosynthesis in two sentences", False, False, False),
        ("How do I cook paneer without dairy?", True, False, False),
        ("Write a message asking to cancel an order", False, False, False),
        ("In what order do I install these packages?", False, False, False),
        ("What's in my bag?", True, True, False),
        ("Where is my food?", True, True, False),
        ("Find something spicy under 300", False, True, False),
        ("Order a spicy dosa under 300", False, True, True),
        ("Make it two", True, True, True),
        ("No peanuts please", True, True, False),
    ],
)
def test_separate_conversation_from_order_changes(message, meal_context, shopping, can_edit):
    assert commerce_turn(message, meal_context) is shopping
    if shopping:
        assert permits_cart_tools(message) is can_edit


def test_offline_app_help():
    assert "Review order" in offline_answer("How do I place an order?")
    assert "Track order" in offline_answer("How do I track delivery?")
    assert "Profile" in offline_answer("Where do I set my diet?")


async def test_general_reply_streams_without_commerce_tools(monkeypatch):
    def unused(*args, **kwargs):
        pytest.fail("General chat should not open an MCP session or change shopping constraints")

    monkeypatch.setattr(agent, "connect", unused)
    monkeypatch.setattr(agent.commerce, "tighten", unused)
    config = Settings.model_validate({"TWIGGY_GEMINI_API_KEY": "test-key"})
    monkeypatch.setattr(agent, "settings", lambda: config)

    async def stream(**kwargs):
        assert not kwargs["config"].tools
        assert [item.role for item in kwargs["contents"]] == ["user", "model", "user"]
        assert kwargs["contents"][-1].parts[0].text == "Can you give me an example?"

        async def chunks():
            yield types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(
                            role="model",
                            parts=[types.Part.from_text(text="For example, [1, 2, 3].")],
                        )
                    )
                ]
            )

        return chunks()

    class Client:
        models = SimpleNamespace(generate_content_stream=stream)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(agent.genai, "Client", lambda **kwargs: SimpleNamespace(aio=Client()))
    request = "Can you give me an example?"
    history = [
        {"role": "user", "content": "What is a Python list?"},
        {"role": "assistant", "content": "A list is an ordered collection."},
        {"role": "user", "content": request},
    ]
    events = [
        event
        async for event in agent.process(
            Principal("test", "test", "browser", None), "test", {}, history, request
        )
    ]
    assert events[0] == ("text", {"delta": "For example, [1, 2, 3]."})
    assert events[-1][0] == "usage"
    assert history[-1]["role"] == "assistant"


async def test_gemini_tool_roundtrip(monkeypatch):
    import json

    import httpx

    from app.mcp_server import mcp

    requests = []

    def transport(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            part = {"functionCall": {"name": "view_cart", "args": {}}}
        else:
            part = {"text": "Your cart is empty."}
        data = {
            "candidates": [{"content": {"role": "model", "parts": [part]}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 3},
        }
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, text=f"data: {json.dumps(data)}\n\n"
        )

    original = agent.genai.Client

    def factory(**kwargs):
        kwargs["http_options"].async_client_args = {"transport": httpx.MockTransport(transport)}
        return original(**kwargs)

    monkeypatch.setattr(agent.genai, "Client", factory)

    async def invoke(name, args):
        assert name == "view_cart" and args == {}
        return SimpleNamespace(isError=False, structuredContent={"items": [], "total": 0})

    tools = await mcp.list_tools()
    declarations = [
        types.FunctionDeclaration(
            name=tool.name, description=tool.description, parameters_json_schema=tool.inputSchema
        )
        for tool in tools
        if tool.name not in agent.SERVER_APPROVAL
    ]
    events = [
        event
        async for event in agent.model_reply(
            "test-key",
            "gemini-3.1-flash-lite",
            [{"role": "user", "content": "Show my cart"}],
            {},
            "Show my cart",
            session=SimpleNamespace(call_tool=invoke),
            definitions=declarations,
        )
    ]
    assert [kind for kind, _ in events] == ["tool", "text", "usage"]
    assert events[-1][1] == {"inputTokens": 20, "outputTokens": 6}
    assert (
        requests[1]["contents"][-1]["parts"][0]["functionResponse"]["response"]["result"]["items"]
        == []
    )
    assert "place_order" not in {
        fn["name"] for fn in requests[0]["tools"][0]["functionDeclarations"]
    }
    assert "test-key" not in json.dumps(requests)
