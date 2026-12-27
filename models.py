"""Groq modelləri: birinin limiti dolanda və ya xəta verəndə avtomatik növbətisinə keçir."""
import os

from groq import APIError
from langchain_groq import ChatGroq

MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")
# .env-də vergüllə bir neçə model yazmaq olar: GROQ_FALLBACK_MODEL=model1,model2
_FALLBACKS = os.getenv("GROQ_FALLBACK_MODEL") or "openai/gpt-oss-120b,openai/gpt-oss-20b"


def model_names(cheap_first: bool = False) -> list[str]:
    names = list(dict.fromkeys(n.strip() for n in [MODEL, *_FALLBACKS.split(",")] if n.strip()))
    # Kiçik yoxlamalar əsas modelin limitini yeməsin deyə ehtiyatlardan başlayır
    return names[1:] + names[:1] if cheap_first else names


def chat_llm(tools: list | None = None, temperature: float = 0.3, timeout: int = 30,
             cheap_first: bool = False):
    llms = [ChatGroq(model=name, temperature=temperature, timeout=timeout, max_retries=0)
            for name in model_names(cheap_first)]
    if tools:
        llms = [llm.bind_tools(tools) for llm in llms]
    return llms[0].with_fallbacks(llms[1:], exceptions_to_handle=(APIError,))