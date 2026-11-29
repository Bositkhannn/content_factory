import os
import re
import requests
from google import genai
from google.genai import types
import config

USED_TOPICS_FILE = os.path.join(config.BASE_DIR, "used_topics.txt")


def load_used_topics(path: str = USED_TOPICS_FILE) -> list[str]:
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def save_used_topic(topic: str, path: str = USED_TOPICS_FILE) -> None:
    clean = " ".join(topic.split()).strip()
    if not clean:
        return
    existing = {t.lower() for t in load_used_topics(path)}
    if clean.lower() in existing:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(clean + "\n")


def _build_topic_prompt(used_topics: list[str]) -> str:
    recent = used_topics[-120:]
    used_block = "\n".join(f"- {t}" for t in recent) if recent else "- (список пока пуст)"

    return f"""
Придумай ОДНУ новую, острую и вирусную тему для русскоязычного YouTube Shorts (35–50 секунд) в нише тёмной психологии, манипуляций, чтения людей, скрытых мотивов, власти и жёсткой правды об отношениях.

ТРЕБОВАНИЯ:
- Тема должна быть сформулирована как готовый грамматически идеальный цепляющий заголовок-вопрос или интрига (6–13 слов).
- Никаких кавычек, нумерации, эмодзи, хештегов и пояснений — верни ТОЛЬКО одну строку с темой.
- Не повторяй и не перефразируй темы, которые уже были использованы ниже.

УЖЕ ИСПОЛЬЗОВАННЫЕ ТЕМЫ (запрещено повторять):
{used_block}
""".strip()


def _clean_topic_line(raw: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    first_line = re.sub(r"^[\d\.\)\-\*\s]+", "", first_line)
    first_line = first_line.strip(' "\'«»`')
    return " ".join(first_line.split())


def _call_groq_topic(prompt: str) -> str:
    if not config.GROQ_API_KEY:
        raise RuntimeError("Не задан GROQ_API_KEY")

    payload = {
        "model": config.GROQ_MODEL,
        "messages": [
            {"role": "system", "content": "Ты продюсер вирусных YouTube Shorts. Отвечай строго одной строкой — только формулировка темы."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 1.0,
        "max_completion_tokens": 200,
    }
    if "gpt-oss" in config.GROQ_MODEL:
        payload["reasoning_effort"] = "low"

    res = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {config.GROQ_API_KEY}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=30,
    )
    if res.status_code != 200:
        raise RuntimeError(f"HTTP {res.status_code}: {res.text[:200]}")

    return _clean_topic_line(res.json()["choices"][0]["message"]["content"])


def _call_gemini_topic(prompt: str) -> str:
    if not config.GEMINI_API_KEY:
        raise RuntimeError("Не задан GEMINI_API_KEY")

    client = genai.Client(
        api_key=config.GEMINI_API_KEY,
        http_options=types.HttpOptions(timeout=25000),
    )
    res = client.models.generate_content(
        model=config.GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=1.0),
    )
    return _clean_topic_line(res.text)


def generate_unique_topic(path: str = USED_TOPICS_FILE) -> str:
    used_topics = load_used_topics(path)
    used_lower = {t.lower() for t in used_topics}
    prompt = _build_topic_prompt(used_topics)

    providers = {"groq": _call_groq_topic, "gemini": _call_gemini_topic}
    order = ["groq", "gemini"] if config.PRIMARY_SCRIPT_PROVIDER == "groq" else ["gemini", "groq"]

    errors = []
    for name in order:
        try:
            topic = providers[name](prompt)
            if topic and topic.lower() not in used_lower:
                print(f"[TOPIC] Новая тема от {name}: {topic}")
                return topic
            raise ValueError(f"Пустая или дублирующая тема: {topic!r}")
        except Exception as e:
            print(f"[TOPIC] {name} не сработал: {e}")
            errors.append(f"{name}: {e}")

    raise RuntimeError("Не удалось сгенерировать уникальную тему -> " + " | ".join(errors))
