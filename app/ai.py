"""AI generation of flashcards and multiple-choice questions.

Provider is chosen with the AI_PROVIDER environment variable.

FREE providers:
  gemini      -> Google Gemini free tier. Key from https://aistudio.google.com/apikey  (GEMINI_API_KEY)
  groq        -> Groq free tier, very fast.  Key from https://console.groq.com/keys     (GROQ_API_KEY)
  openrouter  -> OpenRouter ':free' models.  Key from https://openrouter.ai/keys        (OPENROUTER_API_KEY)
  ollama      -> runs on your own computer, no key, no internet (https://ollama.com)
  mock        -> no key; builds simple fill-in-the-blank cards (for testing)
Paid providers:
  anthropic   -> ANTHROPIC_API_KEY
  openai      -> OPENAI_API_KEY (or any OpenAI-compatible API via OPENAI_BASE_URL)

Several providers can be chained, e.g. AI_PROVIDER=gemini,groq,ollama
If one fails (for example its free daily limit is used up), the next one is tried.
"""
import json
import os
import random
import re
import time

import requests

MAX_INPUT_CHARS = 20000

PROMPT = """You are an expert teacher who writes high-quality study material.
From the STUDY MATERIAL below, create:
- {n_cards} flashcards that test the most important facts and concepts (one idea per card, short question on the front, concise answer on the back)
- {n_q} multiple-choice questions, each with exactly 4 options, one correct answer, plausible distractors, and a one-sentence explanation.

Write everything in {language}. Use only information supported by the material.
Return ONLY valid JSON, no markdown fences, in this exact shape:
{{"title": "short deck title",
  "cards": [{{"front": "...", "back": "..."}}],
  "questions": [{{"question": "...", "options": ["A", "B", "C", "D"], "answer_index": 0, "explanation": "..."}}]}}

STUDY MATERIAL:
\"\"\"
{text}
\"\"\""""


class AIError(Exception):
    pass


def extract_pdf_text(file_storage):
    from pypdf import PdfReader

    reader = PdfReader(file_storage)
    pages = [(p.extract_text() or "") for p in reader.pages]
    return "\n".join(pages).strip()


def _parse_json(raw):
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        raise AIError("AI response was not JSON")
    return json.loads(raw[start:end + 1])


def _clean(data, n_cards, n_q):
    cards = [
        {"front": str(c["front"]).strip(), "back": str(c["back"]).strip()}
        for c in data.get("cards", [])
        if c.get("front") and c.get("back")
    ][:n_cards]
    questions = []
    for q in data.get("questions", []):
        opts = [str(o).strip() for o in q.get("options", [])]
        idx = q.get("answer_index")
        if q.get("question") and len(opts) >= 2 and isinstance(idx, int) and 0 <= idx < len(opts):
            questions.append({
                "question": str(q["question"]).strip(),
                "options": opts,
                "answer_index": idx,
                "explanation": str(q.get("explanation", "")).strip(),
            })
    if not cards:
        raise AIError("No flashcards were generated")
    return {"title": str(data.get("title", "")).strip(), "cards": cards, "questions": questions[:n_q]}


def _call_anthropic(prompt):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise AIError("ANTHROPIC_API_KEY is not set")
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={
            "model": os.environ.get("AI_MODEL", "claude-sonnet-5-5"),
            "max_tokens": 8000,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=180,
    )
    if r.status_code != 200:
        raise AIError(f"Anthropic API error {r.status_code}: {r.text[:300]}")
    return "".join(b.get("text", "") for b in r.json()["content"])


# OpenAI-compatible providers: name -> (base URL env, default base URL, key env, models to try in order)
COMPATIBLE = {
    "openai": ("OPENAI_BASE_URL", "https://api.openai.com/v1", "OPENAI_API_KEY", ["gpt-4o-mini"]),
    "gemini": ("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai",
               "GEMINI_API_KEY", ["gemini-flash-latest", "gemini-flash-lite-latest"]),
    "groq": ("GROQ_BASE_URL", "https://api.groq.com/openai/v1", "GROQ_API_KEY",
             ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "openai/gpt-oss-20b", "llama-3.1-8b-instant"]),
    "openrouter": ("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
                   ["meta-llama/llama-3.3-70b-instruct:free", "openai/gpt-oss-20b:free"]),
    "ollama": ("OLLAMA_BASE_URL", "http://localhost:11434/v1", None, ["qwen2.5:7b"]),
}
RETRY_STATUS = {429, 500, 502, 503, 504}   # busy / temporary errors: wait and retry
SKIP_WORDS = ("whisper", "guard", "tts", "orpheus", "embed", "image", "audio", "vision", "moderation")


def _models_for(provider, defaults):
    # per-provider override (GEMINI_MODEL, GROQ_MODEL, ...) or AI_MODEL goes first, then the built-in list
    override = os.environ.get(f"{provider.upper()}_MODEL") or os.environ.get("AI_MODEL")
    return ([override] if override else []) + [m for m in defaults if m != override]


def _list_models(base, headers):
    """Ask the provider which chat models this account can use (used when every known model is missing)."""
    try:
        r = requests.get(f"{base}/models", headers=headers, timeout=20)
        ids = [m.get("id", "") for m in r.json().get("data", [])] if r.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return []
    return [i.split("/", 1)[1] if i.startswith("models/") else i
            for i in ids if i and not any(w in i.lower() for w in SKIP_WORDS)]


def _is_model_missing(r):
    if r.status_code == 404:
        return True
    text = r.text.lower()
    return r.status_code == 400 and ("model_not_found" in text or "decommissioned" in text or "does not exist" in text)


def _post_chat(base, headers, model, prompt, want_json):
    """One model: retries busy errors, drops JSON mode if unsupported. Returns the final response."""
    body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
    if want_json:
        body["response_format"] = {"type": "json_object"}
    r = None
    for attempt in range(3):
        r = requests.post(f"{base}/chat/completions", headers=headers, json=body, timeout=240)
        if r.status_code == 400 and "response_format" in body and not _is_model_missing(r):
            body.pop("response_format")  # model doesn't support JSON mode; we still parse JSON from the text
            continue
        if r.status_code in RETRY_STATUS and attempt < 2:
            time.sleep(2 * (attempt + 1))
            continue
        break
    return r


def _call_compatible(provider, prompt, want_json=True):
    base_env, base_default, key_env, defaults = COMPATIBLE[provider]
    base = os.environ.get(base_env, base_default).rstrip("/")
    headers = {"Content-Type": "application/json"}
    if key_env:
        key = os.environ.get(key_env)
        if not key:
            raise AIError(f"{key_env} is not set")
        headers["Authorization"] = f"Bearer {key}"

    tried, last_error = [], ""
    candidates = _models_for(provider, defaults)
    discovered, any_missing = False, False
    while candidates:
        model = candidates.pop(0)
        if model in tried:
            continue
        tried.append(model)
        try:
            r = _post_chat(base, headers, model, prompt, want_json)
        except requests.ConnectionError:
            hint = f" (is Ollama running? run: ollama pull {model})" if provider == "ollama" else ""
            raise AIError(f"Can't reach {provider} at {base}{hint}")
        if r.status_code == 200:
            content = r.json()["choices"][0]["message"].get("content") or ""
            # some reasoning models wrap their thinking in <think> tags
            return re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
        last_error = f"{provider} {model} error {r.status_code}: {r.text[:200]}"
        if r.status_code in (401, 403) and not _is_model_missing(r):
            break  # bad key: other models won't help
        any_missing = any_missing or _is_model_missing(r)
        if not candidates and not discovered and any_missing:
            discovered = True
            candidates = [m for m in _list_models(base, headers) if m not in tried][:3]
    raise AIError(last_error or f"{provider}: no model available")


def _mock(text, n_cards, n_q):
    """Offline generator: turns sentences into cloze cards so the app runs without an API key."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!؟?])\s+|\n+", text) if len(s.split()) >= 4]
    if not sentences:
        raise AIError("Text is too short")
    cards, questions = [], []
    all_words = [w for s in sentences for w in re.findall(r"\w{4,}", s)]
    for s in sentences[:n_cards]:
        words = re.findall(r"\w{4,}", s)
        key = max(words, key=len) if words else s.split()[-1]
        cards.append({"front": s.replace(key, "_____", 1), "back": key})
    for c in cards[:n_q]:
        distractors = list({w for w in all_words if w != c["back"]})
        random.shuffle(distractors)
        opts = distractors[:3] + [c["back"]]
        random.shuffle(opts)
        questions.append({"question": c["front"], "options": opts,
                          "answer_index": opts.index(c["back"]), "explanation": ""})
    return {"title": sentences[0][:60], "cards": cards, "questions": questions}


def providers():
    return [p.strip().lower() for p in os.environ.get("AI_PROVIDER", "mock").split(",") if p.strip()]


def provider_name():
    return providers()[0] if providers() else "mock"


def _complete(prompt, want_json=False):
    """Try each configured provider in order; move to the next one if a provider fails."""
    errors = []
    for provider in providers():
        try:
            if provider == "anthropic":
                return _call_anthropic(prompt)
            if provider in COMPATIBLE:
                return _call_compatible(provider, prompt, want_json)
            if provider != "mock":
                errors.append(f"unknown provider '{provider}'")
        except (AIError, requests.RequestException) as e:
            errors.append(str(e))
    raise AIError(" | ".join(errors) or "No AI provider configured")


def generate(text, n_cards=15, n_q=8, language="ar"):
    text = (text or "").strip()[:MAX_INPUT_CHARS]
    if len(text) < 40:
        raise AIError("Text is too short")
    if provider_name() == "mock":
        return _clean(_mock(text, n_cards, n_q), n_cards, n_q)
    lang_name = "Arabic" if language == "ar" else "English"
    prompt = PROMPT.format(n_cards=n_cards, n_q=n_q, language=lang_name, text=text)
    try:
        raw = _complete(prompt, want_json=True)
    except AIError:
        if "mock" in providers():  # e.g. AI_PROVIDER=gemini,mock -> offline fallback
            return _clean(_mock(text, n_cards, n_q), n_cards, n_q)
        raise
    try:
        data = _parse_json(raw)
    except (json.JSONDecodeError, AIError) as e:
        raise AIError(f"Could not read AI response: {e}")
    return _clean(data, n_cards, n_q)


# ---------------- "Explain it to me" ----------------

EXPLAIN_PROMPT = """You are a friendly, patient tutor. A student is studying and needs help.
{context}
Explain the correct answer clearly in {language}, in 3-6 short sentences: why it is correct,
{wrong_part}and one memorable tip or example to remember it. Plain text, no markdown headings."""


def explain(question, correct_answer, chosen_answer=None, language="ar"):
    lang_name = "Arabic" if language == "ar" else "English"
    if provider_name() == "mock":
        if language == "ar":
            msg = f"الإجابة الصحيحة هي «{correct_answer}»."
            if chosen_answer and chosen_answer != correct_answer:
                msg += f" اخترت «{chosen_answer}» وهي غير صحيحة هنا."
            return msg + " (هذا شرح تجريبي. فعّل مزود ذكاء اصطناعي في ملف .env للحصول على شرح حقيقي.)"
        msg = f"The correct answer is \"{correct_answer}\"."
        if chosen_answer and chosen_answer != correct_answer:
            msg += f" You chose \"{chosen_answer}\", which isn't right here."
        return msg + " (Demo explanation: set an AI provider in .env for real explanations.)"
    context = f"Question: {question}\nCorrect answer: {correct_answer}"
    wrong_part = ""
    if chosen_answer and chosen_answer != correct_answer:
        context += f"\nThe student answered: {chosen_answer}"
        wrong_part = "why the student's answer is wrong, "
    try:
        return _complete(EXPLAIN_PROMPT.format(context=context, language=lang_name, wrong_part=wrong_part)).strip()
    except AIError:
        if "mock" in providers():
            return f"{correct_answer}"
        raise


# ---------------- YouTube ----------------

YT_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")


def youtube_id(url):
    url = (url or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url):
        return url
    m = YT_RE.search(url)
    return m.group(1) if m else None


def youtube_transcript(url):
    """Return the video's transcript text (Arabic or English preferred, else any language)."""
    from youtube_transcript_api import YouTubeTranscriptApi

    vid = youtube_id(url)
    if not vid:
        raise AIError("Invalid YouTube link")
    api = YouTubeTranscriptApi()
    try:
        fetched = api.fetch(vid, languages=["ar", "en"])
    except Exception:
        try:
            transcript = next(iter(api.list(vid)))
            fetched = transcript.fetch()
        except Exception as e:
            raise AIError(f"No transcript available for this video ({type(e).__name__})")
    text = " ".join(s.text for s in fetched).strip()
    if not text:
        raise AIError("Transcript is empty")
    return text


# ---------------- Import (Quizlet / Anki / CSV) ----------------

def parse_import(raw):
    """One card per line. Separator: tab (Quizlet/Anki export), ' - ', ' : ', ';' or ','."""
    cards = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        for sep in ("\t", " - ", " – ", " : ", ";", ","):
            if sep in line:
                front, back = line.split(sep, 1)
                if front.strip() and back.strip():
                    cards.append({"front": front.strip(), "back": back.strip()})
                break
    return cards


def cards_to_questions(cards, n=10):
    """Build multiple-choice questions from cards, using other cards' answers as distractors (no AI)."""
    if len(cards) < 2:
        return []
    picked = random.sample(cards, min(n, len(cards)))
    questions = []
    for c in picked:
        others = list({o["back"] for o in cards if o["back"] != c["back"]})
        random.shuffle(others)
        opts = others[:3] + [c["back"]]
        random.shuffle(opts)
        questions.append({"question": c["front"], "options": opts,
                          "answer_index": opts.index(c["back"]), "explanation": ""})
    return questions
