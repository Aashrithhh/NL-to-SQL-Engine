from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from openai import APIError, AuthenticationError, AzureOpenAI, OpenAI


BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _load_env() -> None:
    load_dotenv(BACKEND_DIR / ".env", override=False)


def _bool_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _endpoint_host(endpoint: str) -> str:
    if not endpoint:
        return "<not set>"
    parsed = urlparse(endpoint)
    return parsed.netloc or endpoint


def _build_client():
    use_azure = _bool_env("USE_AZURE_OPENAI")
    openai_api_key = os.getenv("OPENAI_API_KEY", "").strip()
    azure_api_key = os.getenv("AZURE_OPENAI_API_KEY", "").strip()

    if use_azure:
        endpoint = os.getenv("AZURE_OPENAI_ENDPOINT", "").strip()
        deployment = os.getenv("AZURE_OPENAI_DEPLOYMENT", "").strip()
        api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-12-01-preview").strip()
        api_key = openai_api_key or azure_api_key

        missing = [
            name
            for name, value in {
                "OPENAI_API_KEY or AZURE_OPENAI_API_KEY": api_key,
                "AZURE_OPENAI_ENDPOINT": endpoint,
                "AZURE_OPENAI_DEPLOYMENT": deployment,
                "AZURE_OPENAI_API_VERSION": api_version,
            }.items()
            if not value
        ]
        if missing:
            raise RuntimeError("Missing required setting(s): " + ", ".join(missing))

        client = AzureOpenAI(
            api_key=api_key,
            api_version=api_version,
            azure_endpoint=endpoint.rstrip("/"),
        )
        return client, deployment, {
            "provider": "azure-openai",
            "endpoint": _endpoint_host(endpoint),
            "deployment": deployment,
            "api_version": api_version,
        }

    if not openai_api_key:
        raise RuntimeError("Missing required setting: OPENAI_API_KEY")

    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
    return OpenAI(api_key=openai_api_key), model, {
        "provider": "openai",
        "model": model,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify the configured OpenAI or Azure OpenAI API key with a small question."
    )
    parser.add_argument(
        "--question",
        default="In one short sentence, what is 2 + 2?",
        help="Question to send to the configured model.",
    )
    args = parser.parse_args()

    _load_env()
    client, model, details = _build_client()

    print("Checking configured LLM endpoint...")
    for key, value in details.items():
        print(f"{key}={value}")
    print(f"question={args.question}")

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "Answer briefly and directly."},
                {"role": "user", "content": args.question},
            ],
            max_tokens=60,
            temperature=0,
        )
    except AuthenticationError as exc:
        print("key_status=failed")
        print(f"error=authentication failed: {exc}")
        return 1
    except APIError as exc:
        print("key_status=failed")
        print(f"error=api error: {exc}")
        return 1

    answer = (response.choices[0].message.content or "").strip()
    print("key_status=working")
    print(f"answer={answer}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
