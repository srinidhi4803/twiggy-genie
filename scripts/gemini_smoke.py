import json
from importlib.metadata import version

from google import genai
from google.genai.errors import APIError

from backend.config import get_settings


def main():
    settings = get_settings()

    if settings.gemini_api_key is None:
        raise SystemExit("Gemini API key is not configured")

    print("SDK:", version("google-genai"))
    model = (
        settings.genie_model_name
        if settings.genie_model_provider == "gemini"
        else "gemini-3.8-flash"
    )
    print("Provider: gemini")
    print("Model:", model)

    client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())

    tools = [
        {
            "type": "function",
            "name": "lookup_dish",
            "description": "Retrieve the current catalogue price of a dish.",
            "parameters": {
                "type": "object",
                "properties": {
                    "dish_name": {"type": "string"},
                },
                "required": ["dish_name"],
            },
        }
    ]

    history = [
        {
            "type": "user_input",
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Use lookup_dish to find the current price "
                        "of Masala Dosa. Do not guess the price."
                    ),
                }
            ],
        }
    ]

    try:
        interaction = client.interactions.create(
            model=model,
            store=False,
            input=history,
            tools=tools,
        )

        calls = [step for step in interaction.steps if step.type == "function_call"]

        assert len(calls) == 1

        call = calls[0]

        assert call.name == "lookup_dish"
        assert "dosa" in call.arguments["dish_name"].lower()

        print("PASS: Native function calling")
        print("Selected tool:", call.name)
        print("Arguments:", call.arguments)

        history.extend(step.model_dump() for step in interaction.steps)

        # Synthetic result for connectivity testing only.
        result = {
            "dish_name": "Masala Dosa",
            "price": 272,
            "currency": "INR",
        }

        history.append(
            {
                "type": "function_result",
                "name": call.name,
                "call_id": call.id,
                "result": [
                    {
                        "type": "text",
                        "text": json.dumps(result),
                    }
                ],
            }
        )

        final = client.interactions.create(
            model=model,
            store=False,
            input=history,
            tools=tools,
        )

        assert final.output_text
        assert "272" in final.output_text

        print("Model response:", final.output_text)
        print("PASS: Model consumed the manual tool result")
        print("PASS: Stateless Gemini agent compatibility")

    except APIError as exc:
        print("Gemini API error status:", exc.code)
        raise SystemExit("Check API key, free-tier quota and model availability.") from None

    finally:
        client.close()


if __name__ == "__main__":
    main()
