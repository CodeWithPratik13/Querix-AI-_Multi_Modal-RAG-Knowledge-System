# query_core.py

import numpy as np
import requests
import faiss
import json
import os
import re
import hashlib
from difflib import SequenceMatcher
from threading import Lock

EMBED_MODEL = "bge-m3"
LLM_MODEL = "llama3.2"
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
EMBED_TIMEOUT_SEC = float(os.getenv("OLLAMA_EMBED_TIMEOUT_SEC", "60"))
GENERATE_TIMEOUT_SEC = float(os.getenv("OLLAMA_GENERATE_TIMEOUT_SEC", "180"))

TOP_K = 3
SIM_THRESHOLD = 0.58
MIN_AVG_SIM = 0.56
VIDEO_SIM_THRESHOLD = 0.48
VIDEO_MIN_AVG_SIM = 0.46
HIGH_CONFIDENCE_SIM = 0.72
MIN_KEYWORD_COVERAGE = 0.20
OUT_OF_SCOPE_REPLY = "This topic is not covered in the provided content."
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_ROOT = os.path.join(BASE_DIR, "faiss_index")
USER_INDEX_ROOT = os.path.join(INDEX_ROOT, "users")
_INDEX_CACHE = {}
_INDEX_CACHE_LOCK = Lock()
_OLLAMA_SESSION = requests.Session()

GREETING_PATTERNS = {
    "hi", "hii", "hello", "hey", "good morning", "good afternoon", "good evening"
}
GREETING_EXTRAS = {"ai", "assistant", "there", "buddy", "team"}
THANKS_PATTERNS = {
    "thanks", "thank you", "thanks a lot", "thank you so much", "thx"
}
FAREWELL_PATTERNS = {
    "bye", "goodbye", "see you", "see you later", "take care"
}

KEYWORD_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "did", "do", "does", "for",
    "from", "how", "in", "is", "it", "its", "me", "of", "on", "or", "that", "the", "their",
    "them", "there", "these", "this", "those", "to", "was", "were", "what", "when", "where",
    "which", "who", "why", "will", "with", "would", "you", "your"
}

def control_phrase_tokens(text):
    return {
        token
        for token in re.findall(r"[a-z0-9]+", str(text or "").lower())
        if len(token) >= 3 and not token.isdigit()
    }


def compile_phrase_pattern(phrase):
    escaped = re.escape(str(phrase or "").strip().lower())
    escaped = escaped.replace(r"\ ", r"\s+")
    return re.compile(rf"\b{escaped}\b", flags=re.IGNORECASE)


QUERY_INTENT_TOKENS = {
    "about", "advantage", "advantages", "application", "applications", "benefit",
    "benefits", "compare", "comparison", "define", "definition", "describe",
    "description", "detail", "details", "difference", "differences",
    "disadvantage", "disadvantages", "example", "examples", "explain",
    "explanation", "feature", "features", "important", "introduction", "key",
    "list", "meaning", "overview", "point", "points", "process", "pros",
    "summary", "summarize", "topic", "topics", "use", "uses"
}

DIAGRAM_CUE_RE = re.compile(
    r"\b(diagram|figure|fig\.?|flowchart|block\s+diagram|architecture\s+diagram|"
    r"sequence\s+diagram|uml|erd|entity[-\s]?relationship)\b",
    flags=re.IGNORECASE,
)

RESPONSE_SECTION_SPECS = {
    "definition": {
        "heading": "Definition",
        "phrases": ("define", "definition", "meaning of"),
        "prototypes": (
            "give the definition only",
            "define the topic",
            "meaning of the topic",
        ),
        "format_lines": (
            "- Write 2 to 3 short lines defining only the asked topic.",
        ),
    },
    "explanation": {
        "heading": "Explanation",
        "phrases": (
            "explain", "explanation", "describe", "description",
            "elaborate", "detailed explanation", "in detail",
        ),
        "prototypes": (
            "explain the topic only",
            "give a detailed explanation",
            "describe the topic clearly",
        ),
        "format_lines": (
            "- Write 1 to 3 short paragraphs in simple language.",
        ),
    },
    "features": {
        "heading": "Features",
        "phrases": (
            "features", "feature of", "characteristics",
            "attributes", "properties",
        ),
        "prototypes": (
            "list the features only",
            "main features of the topic",
            "key characteristics of the topic",
        ),
        "format_lines": (
            "- Give 3 to 6 concise bullet points based only on the transcript.",
        ),
    },
    "advantages": {
        "heading": "Advantages",
        "phrases": (
            "advantage", "advantages", "benefit", "benefits", "pros",
            "merit", "merits", "positive points", "strengths",
        ),
        "prototypes": (
            "list the advantages only",
            "benefits of the topic",
            "pros of the topic",
        ),
        "format_lines": (
            "- Give 3 to 6 concise bullet points based only on the transcript.",
        ),
    },
    "disadvantages": {
        "heading": "Disadvantages",
        "phrases": (
            "disadvantage", "disadvantages", "drawback", "drawbacks",
            "limitation", "limitations", "cons", "demerit", "demerits",
            "negative points", "weaknesses",
        ),
        "prototypes": (
            "list the disadvantages only",
            "drawbacks of the topic",
            "limitations of the topic",
        ),
        "format_lines": (
            "- Give 3 to 6 concise bullet points based only on the transcript.",
        ),
    },
    "key_points": {
        "heading": "Key Points",
        "phrases": (
            "key point", "key points", "important point", "important points",
            "main point", "main points", "highlights", "salient points",
        ),
        "prototypes": (
            "give the key points only",
            "important points of the topic",
            "main highlights of the topic",
        ),
        "format_lines": (
            "- Give 3 to 6 concise bullet points based only on the transcript.",
        ),
    },
    "applications": {
        "heading": "Applications",
        "phrases": (
            "application of", "applications", "uses", "use case", "use cases",
            "real world uses", "practical uses",
        ),
        "prototypes": (
            "applications of the topic",
            "uses of the topic",
            "real world use cases of the topic",
        ),
        "format_lines": (
            "- Give 3 to 6 concise bullet points based only on the transcript.",
        ),
    },
    "steps": {
        "heading": "Steps",
        "phrases": (
            "steps", "step by step", "procedure", "workflow", "working steps",
            "stages", "phases", "process of",
        ),
        "prototypes": (
            "steps of the topic",
            "workflow of the topic",
            "procedure for the topic",
        ),
        "format_lines": (
            "- Give 3 to 7 short ordered points based only on the transcript.",
        ),
    },
    "differences": {
        "heading": "Differences",
        "phrases": (
            "difference between", "differences", "compare", "comparison",
            "distinguish", "distinction",
        ),
        "prototypes": (
            "difference between the topics",
            "compare the topics",
            "give the comparison only",
        ),
        "format_lines": (
            "- Give 3 to 6 concise comparison points based only on the transcript.",
        ),
    },
    "example": {
        "heading": "Example",
        "phrases": ("example of", "examples", "sample", "samples", "illustration"),
        "prototypes": (
            "give one example only",
            "show an example from the topic",
            "provide a sample example",
        ),
        "format_lines": (
            "- Give exactly one transcript-grounded example.",
        ),
    },
    "diagram": {
        "heading": "Diagram",
        "phrases": (
            "diagram", "figure", "flowchart", "block diagram",
            "architecture diagram", "mermaid",
        ),
        "prototypes": (
            "show the diagram only",
            "give a flowchart of the topic",
            "draw the block diagram of the topic",
        ),
        "format_lines": (
            "- Include exactly one Mermaid flowchart based only on transcript content.",
            "- Use graph LR for architecture or layer diagrams, otherwise graph TD.",
            "- Keep it short with 3 to 7 nodes and valid Mermaid syntax.",
        ),
    },
    "summary": {
        "heading": "Summary",
        "phrases": (
            "summary", "summarize", "summarise", "in short",
            "short note", "brief note", "conclusion", "gist",
        ),
        "prototypes": (
            "give a short summary only",
            "summarize the topic",
            "short note on the topic",
        ),
        "format_lines": (
            "- Write exactly 2 short lines.",
        ),
    },
}

SECTION_DISPLAY_ORDER = tuple(RESPONSE_SECTION_SPECS.keys())
DEFAULT_RESPONSE_SECTIONS = ("definition", "explanation", "key_points", "example", "summary")
GENERIC_QUERY_CONTROL_TOKENS = {
    "brief", "briefly", "focus", "give", "just", "list", "only",
    "please", "show", "tell", "write"
}
GROUNDING_NEUTRAL_TOKENS = {
    "about", "compare", "comparison", "define", "definition", "describe",
    "description", "detail", "details", "difference", "differences",
    "example", "examples", "explain", "explanation", "introduction", "key",
    "list", "meaning", "overview", "point", "points", "summarize",
    "summary", "topic", "topics"
}
INTENT_SEMANTIC_FALLBACK_KEYS = {
    "features", "advantages", "disadvantages", "key_points",
    "applications", "steps", "differences", "example", "summary", "diagram"
}
SECTION_CONTROL_PATTERNS = {}
SECTION_HEADING_TO_KEY = {}
ALL_RESPONSE_HEADINGS = []
for _section_key, _section_spec in RESPONSE_SECTION_SPECS.items():
    SECTION_CONTROL_PATTERNS[_section_key] = [
        compile_phrase_pattern(phrase) for phrase in _section_spec["phrases"]
    ]
    _section_spec["control_tokens"] = set()
    for phrase in _section_spec["phrases"]:
        _section_spec["control_tokens"].update(control_phrase_tokens(phrase))
    SECTION_HEADING_TO_KEY[_section_spec["heading"].lower()] = _section_key
    ALL_RESPONSE_HEADINGS.append(_section_spec["heading"])
ALL_RESPONSE_HEADINGS.append("Source")
ALL_RESPONSE_HEADING_RE = re.compile(
    rf"(?im)^\s*({'|'.join(re.escape(heading) for heading in ALL_RESPONSE_HEADINGS)})\s*:\s*$"
)
_INTENT_PROTOTYPE_CACHE = {}
_INTENT_PROTOTYPE_LOCK = Lock()


# ---------------- EMBEDDING ----------------
def post_ollama_json(path, payload, timeout_sec):
    url = f"{OLLAMA_BASE_URL}{path}"
    try:
        response = _OLLAMA_SESSION.post(url, json=payload, timeout=timeout_sec)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(
            "Could not reach the local Ollama service. Ensure Ollama is running."
        ) from exc

    try:
        return response.json()
    except ValueError as exc:
        raise RuntimeError("Ollama returned invalid JSON.") from exc


def embed(text):
    vectors = embed_many([text])
    if not vectors:
        raise RuntimeError("Embedding service returned empty vectors.")
    return vectors[0]


def embed_many(texts):
    inputs = [str(text or "").strip() for text in texts]
    inputs = [text for text in inputs if text]
    if not inputs:
        return []

    data = post_ollama_json(
        "/api/embed",
        {"model": EMBED_MODEL, "input": inputs},
        EMBED_TIMEOUT_SEC,
    )
    embeddings = data.get("embeddings") or []
    if len(embeddings) != len(inputs):
        raise RuntimeError("Embedding service returned an unexpected number of vectors.")

    vectors = []
    for embedding in embeddings:
        if not embedding:
            raise RuntimeError("Embedding service returned empty vectors.")
        vec = np.array(embedding, dtype="float32").reshape(1, -1)
        faiss.normalize_L2(vec)
        vectors.append(vec)
    return vectors


# ---------------- GENERATE ----------------
def generate(prompt):
    data = post_ollama_json(
        "/api/generate",
        {
            "model": LLM_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.1,
                "num_predict": 500
            }
        },
        GENERATE_TIMEOUT_SEC,
    )
    response_text = data.get("response")
    if not isinstance(response_text, str):
        raise RuntimeError("Generation service returned an invalid response.")
    return response_text.strip()


def normalize_answer(answer: str) -> str:
    """Keep model structure, and lightly normalize headings/bullets."""
    if not answer:
        return answer

    text = answer.replace("\r\n", "\n").replace("\r", "\n").strip()

    for h in ALL_RESPONSE_HEADINGS:
        # Ensure each section starts on its own line, even when model compacts output.
        text = re.sub(rf"\s*{re.escape(h)}\s*:\s*", f"\n\n{h}:\n", text, flags=re.IGNORECASE)

    # Normalize bullet markers.
    text = text.replace("•", "\n- ")
    text = re.sub(r"\n?\s*-\s+", "\n- ", text)

    # Keep readable spacing without flattening paragraphs.
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.lstrip("\n").rstrip()


def expand_short_question(question: str) -> str:
    """Convert short topic-only queries into clear instructions."""
    raw = (question or "").strip()
    if not raw:
        return raw

    q_lower = raw.lower()
    tokens = keyword_tokens(q_lower)
    has_question_word = any(w in q_lower for w in ("what", "why", "how", "when", "where", "who", "which"))
    has_intent = any(t in QUERY_INTENT_TOKENS for t in tokens)

    if len(tokens) <= 1 and not has_question_word and not has_intent:
        return f"Define and explain {raw} using only the provided document."

    if len(tokens) <= 3 and not has_question_word and not has_intent and "?" not in raw:
        return f"Explain {raw} using only the provided document."

    return raw


def response_sections_for_intent(intent):
    if intent and intent.get("specific_sections_requested"):
        sections = list(intent.get("requested_sections") or [])
        if sections:
            return sections
    return list(DEFAULT_RESPONSE_SECTIONS)


def ensure_response_section(response_sections, section_key, before=None):
    sections = list(response_sections or [])
    if section_key in sections:
        return sections
    if before and before in sections:
        sections.insert(sections.index(before), section_key)
        return sections
    sections.append(section_key)
    return sections


def answer_has_required_sections(text: str, response_sections) -> bool:
    if not text:
        return False
    required = [
        RESPONSE_SECTION_SPECS[section_key]["heading"]
        for section_key in response_sections
        if section_key in RESPONSE_SECTION_SPECS
    ]
    return all(re.search(rf"(?im)^\s*{re.escape(h)}\s*:\s*$", text) for h in required)


def looks_like_meta_reply(text: str) -> bool:
    if not text:
        return False
    t = str(text).lower()
    phrases = (
        "ready to assist",
        "please go ahead and ask",
        "ask your question",
        "provide the question",
        "i can help you",
        "i can assist",
    )
    return any(p in t for p in phrases)


def should_retry_answer(text: str, response_sections) -> bool:
    if not text:
        return True
    if text.strip().lower() == OUT_OF_SCOPE_REPLY.lower():
        return False
    if looks_like_meta_reply(text):
        return True
    return not answer_has_required_sections(text, response_sections)

def build_output_format(response_sections, source_line: str) -> str:
    blocks = []
    for section_key in response_sections:
        spec = RESPONSE_SECTION_SPECS.get(section_key)
        if not spec:
            continue
        lines = [f"{spec['heading']}:"]
        lines.extend(spec["format_lines"])
        blocks.append("\n".join(lines))
    blocks.append(
        "Source:\n"
        f"- Mention exactly one source document name: {source_line}"
    )
    return "\n\n".join(blocks)


def build_intent_summary(question: str, intent) -> str:
    topic_tokens = list((intent or {}).get("topic_tokens") or [])
    topic_hint = " ".join(topic_tokens[:10]).strip()
    if not topic_hint:
        topic_hint = re.sub(r"\s+", " ", str(question or "").strip())

    if intent and intent.get("specific_sections_requested"):
        labels = ", ".join(
            RESPONSE_SECTION_SPECS[key]["heading"]
            for key in intent.get("requested_sections", [])
            if key in RESPONSE_SECTION_SPECS
        )
        answer_focus = f"Return only these requested sections: {labels}"
    else:
        answer_focus = "Return the default academic answer structure."

    return (
        "Detected user intent:\n"
        f"- Actual topic to answer: {topic_hint}\n"
        f"- Answer formatting intent: {answer_focus}"
    )


def build_rag_prompt(question: str, context: str, response_sections, source_line: str, intent=None, retry: bool = False) -> str:
    output_format = build_output_format(response_sections, source_line)
    intent_summary = build_intent_summary(question, intent)

    retry_rule = ""
    if retry:
        retry_rule = (
            "IMPORTANT: Your previous reply did not follow the required format. "
            "Do NOT greet, do NOT ask for another question, and do NOT include any preamble. "
            "Answer the question using the provided transcript and follow the exact section format."
        )

    return f"""
You are a strict Retrieval-Augmented Generation (RAG) academic assistant.
{retry_rule}

Hard rules:
0) First understand what the user is actually asking before writing the answer.
1) If the question is a short topic phrase (1-3 words), treat it as a request to explain that topic.
2) Use ONLY the transcript chunks provided below.
3) Do NOT use external knowledge.
4) Do NOT guess or hallucinate.
5) If the user asks for a specific answer type such as advantages, features, key points, explanation, steps, applications, differences, summary, example, or diagram, return ONLY those requested sections.
6) If multiple topics are asked, answer topic-by-topic under separate headings.
7) If answer is not present in transcript, respond exactly:
This topic is not covered in the provided content.
8) Do NOT greet, do NOT ask follow-up questions, and do NOT include any preamble.
9) Do NOT use markdown emphasis like * or **.
10) Mention exactly one source document name in the Source section.

{intent_summary}

Output format (MUST follow exactly):
{output_format}

Do not output raw transcript text.

Transcript:
{context}

Question:
{question}

Answer:
""".strip()


def parse_answer_sections(text: str):
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return {}

    matches = list(ALL_RESPONSE_HEADING_RE.finditer(normalized))
    if not matches:
        return {}

    sections = {}
    for idx, match in enumerate(matches):
        heading = str(match.group(1) or "").strip().lower()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(normalized)
        body = normalized[start:end].strip()
        section_key = SECTION_HEADING_TO_KEY.get(heading)
        if section_key and body:
            sections[section_key] = body
    return sections


def trim_answer_to_requested_sections(answer: str, response_sections, specific_only: bool = False) -> str:
    text = (answer or "").strip()
    if not text or not specific_only or text.lower() == OUT_OF_SCOPE_REPLY.lower():
        return text

    sections = parse_answer_sections(text)
    if not sections:
        return text

    kept = []
    for section_key in response_sections:
        body = sections.get(section_key)
        spec = RESPONSE_SECTION_SPECS.get(section_key)
        if spec and body:
            kept.append(f"{spec['heading']}:\n{body}")
    return "\n\n".join(kept).strip() if kept else text


def keyword_tokens(text):
    tokens = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return [t for t in tokens if len(t) >= 3 and t not in KEYWORD_STOPWORDS and not t.isdigit()]


def preferred_user_name(user_name):
    raw = re.sub(r"\s+", " ", str(user_name or "")).strip()
    if not raw:
        return ""
    if raw.lower() in {"user", "google user"}:
        return ""
    first = raw.split(" ", 1)[0].strip(" ,.!?;:-")
    return first[:40]


def conversational_reply(question: str, user_name: str | None = None):
    q = re.sub(r"\s+", " ", str(question or "").strip().lower())
    if not q:
        return None

    q_clean = re.sub(r"[^\w\s]", "", q)
    if not q_clean:
        return None

    name = preferred_user_name(user_name)
    named = f", {name}" if name else ""

    for greeting in GREETING_PATTERNS:
        if q_clean == greeting:
            return f"Hello{named}! What can I help you with today?"
        if q_clean.startswith(greeting + " "):
            remainder = q_clean[len(greeting):].strip()
            remainder_tokens = [token for token in remainder.split() if token]
            if remainder_tokens and all(token in GREETING_EXTRAS for token in remainder_tokens):
                return f"Hello{named}! What can I help you with today?"

    if q_clean in THANKS_PATTERNS:
        return f"You're welcome{named}. What would you like to explore next?"

    if q_clean in FAREWELL_PATTERNS:
        return f"See you soon{named}!"

    if q_clean in {"how are you", "how are you doing", "how are you today"}:
        return f"I'm doing well{named}. How can I help you today?"

    return None


def grounding_query_tokens(question, intent=None):
    question_kw = keyword_tokens(question)
    if not question_kw:
        return [], False

    ignored = set(GENERIC_QUERY_CONTROL_TOKENS)
    if intent:
        ignored.update(intent.get("control_tokens") or [])

    topic_kw = [
        token for token in question_kw
        if token not in ignored and token not in GROUNDING_NEUTRAL_TOKENS
    ]
    if topic_kw:
        return topic_kw, True

    filtered_kw = [token for token in question_kw if token not in ignored]
    if filtered_kw:
        return filtered_kw, False
    return question_kw, False


def normalize_intent_text(text):
    normalized = re.sub(r"[^a-z0-9\s]+", " ", str(text or "").lower())
    return re.sub(r"\s+", " ", normalized).strip()


def get_intent_prototype_embeddings():
    cache_key = EMBED_MODEL
    with _INTENT_PROTOTYPE_LOCK:
        cached = _INTENT_PROTOTYPE_CACHE.get(cache_key)
        if cached is not None:
            return cached

    prototype_items = []
    for section_key in SECTION_DISPLAY_ORDER:
        for phrase in RESPONSE_SECTION_SPECS[section_key]["prototypes"]:
            prototype_items.append((section_key, phrase))

    vectors = embed_many([phrase for _, phrase in prototype_items])
    grouped = {section_key: [] for section_key in SECTION_DISPLAY_ORDER}
    for (section_key, _phrase), vector in zip(prototype_items, vectors):
        grouped[section_key].append(vector)

    with _INTENT_PROTOTYPE_LOCK:
        _INTENT_PROTOTYPE_CACHE[cache_key] = grouped
    return grouped


def semantic_section_scores(question_vec):
    if question_vec is None:
        return {}

    flat_query = question_vec.reshape(-1)
    grouped = get_intent_prototype_embeddings()
    scores = {}
    for section_key, vectors in grouped.items():
        if not vectors:
            continue
        scores[section_key] = max(
            float(np.dot(flat_query, vector.reshape(-1)))
            for vector in vectors
        )
    return scores


def analyze_user_intent(question: str, question_vec=None):
    raw = re.sub(r"\s+", " ", str(question or "").strip())
    normalized = normalize_intent_text(raw)

    explicit_sections = []
    for section_key in SECTION_DISPLAY_ORDER:
        patterns = SECTION_CONTROL_PATTERNS.get(section_key, ())
        if any(pattern.search(normalized) for pattern in patterns):
            explicit_sections.append(section_key)

    weak_explanation_prefix = re.search(
        r"^\s*(explain|describe|elaborate(?:\s+on)?)\b",
        normalized,
        flags=re.IGNORECASE,
    )
    if weak_explanation_prefix and any(key != "explanation" for key in explicit_sections):
        explicit_sections = [key for key in explicit_sections if key != "explanation"]

    semantic_scores = {}
    semantic_sections = []
    if not explicit_sections and question_vec is not None:
        semantic_scores = semantic_section_scores(question_vec)
        ranked = sorted(
            (
                (key, score)
                for key, score in semantic_scores.items()
                if key in INTENT_SEMANTIC_FALLBACK_KEYS
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        if ranked:
            top_key, top_score = ranked[0]
            if top_score >= 0.68:
                semantic_sections.append(top_key)
                if len(ranked) > 1:
                    next_key, next_score = ranked[1]
                    if next_score >= 0.66 and (top_score - next_score) <= 0.04:
                        semantic_sections.append(next_key)

    requested_sections = explicit_sections or semantic_sections
    control_tokens = set()
    for section_key in requested_sections:
        control_tokens.update(RESPONSE_SECTION_SPECS[section_key]["control_tokens"])

    topic_tokens, has_topic_terms = grounding_query_tokens(
        raw,
        {"control_tokens": control_tokens},
    )
    return {
        "requested_sections": requested_sections,
        "specific_sections_requested": bool(requested_sections),
        "control_tokens": sorted(control_tokens),
        "topic_tokens": topic_tokens,
        "has_topic_terms": has_topic_terms,
        "semantic_scores": semantic_scores,
    }


def expand_token_variants(token):
    t = str(token or "").strip().lower()
    if not t:
        return set()

    variants = {t}
    if t.endswith("ies") and len(t) > 4:
        variants.add(t[:-3] + "y")
    if t.endswith("es") and len(t) > 4:
        variants.add(t[:-2])
    if t.endswith("s") and len(t) > 3:
        variants.add(t[:-1])
    if t.endswith("ing") and len(t) > 5:
        variants.add(t[:-3])
    if t.endswith("ed") and len(t) > 4:
        variants.add(t[:-2])

    return {v for v in variants if len(v) >= 3}


def expanded_keyword_set(text):
    tokens = keyword_tokens(text)
    expanded = set()
    for token in tokens:
        expanded.update(expand_token_variants(token))
    return expanded


def token_matches_context(token, context_kw):
    variants = expand_token_variants(token)
    for variant in variants:
        if variant in context_kw:
            return True

    # OCR text and user questions often contain small typos; allow near matches.
    for variant in variants:
        if len(variant) < 4:
            continue
        for ctx in context_kw:
            if abs(len(ctx) - len(variant)) > 2:
                continue
            if not ctx or ctx[0] != variant[0]:
                continue
            if SequenceMatcher(None, variant, ctx).ratio() >= 0.84:
                return True
    return False


def is_query_grounded(question, strong_chunks, intent=None):
    if not strong_chunks:
        return False

    scores = []
    context_parts = []
    video_hits = 0
    for chunk, score in strong_chunks:
        try:
            scores.append(float(score))
        except (TypeError, ValueError):
            continue
        if is_video_chunk(chunk):
            video_hits += 1
        context_parts.append(str(chunk.get("text", "")))
        context_parts.append(str(chunk.get("title", "")))

    if not scores:
        return False

    sim_threshold, min_avg_sim = grounding_thresholds(strong_chunks)
    top_score = max(scores)
    avg_score = sum(scores) / len(scores)
    mostly_video = video_hits >= (len(scores) // 2 + 1)
    score_avg = avg_score
    if mostly_video and len(scores) >= 2:
        # Video transcripts often have one weaker tail chunk; top-2 average is
        # a better grounding signal than top-k average for short context windows.
        top_two = sorted(scores, reverse=True)[:2]
        score_avg = sum(top_two) / len(top_two)
    if top_score < sim_threshold:
        return False

    question_kw, has_topic_terms = grounding_query_tokens(question, intent=intent)
    if len(question_kw) < 2 and not has_topic_terms:
        # For very short questions, rely mainly on semantic score.
        if mostly_video and top_score >= sim_threshold and score_avg >= (min_avg_sim - 0.05):
            return True
        return score_avg >= min_avg_sim or top_score >= HIGH_CONFIDENCE_SIM

    context_kw = expanded_keyword_set(" ".join(context_parts))
    if not context_kw:
        return False

    overlap = 0
    for token in question_kw:
        if token_matches_context(token, context_kw):
            overlap += 1

    if has_topic_terms and overlap == 0:
        return False

    if len(question_kw) < 2:
        if mostly_video and top_score >= sim_threshold and score_avg >= (min_avg_sim - 0.05):
            return True
        return score_avg >= min_avg_sim or top_score >= HIGH_CONFIDENCE_SIM

    coverage = overlap / max(1, len(question_kw))
    required_overlap = 1 if len(question_kw) <= 3 else 2

    # Permit high-confidence semantic matches with at least minimal lexical support.
    if top_score >= HIGH_CONFIDENCE_SIM and overlap >= 1:
        return True

    overlap_ok = overlap >= required_overlap and coverage >= MIN_KEYWORD_COVERAGE
    if score_avg >= min_avg_sim:
        return overlap_ok

    if mostly_video and top_score >= sim_threshold and overlap_ok:
        return True

    # OCR/image snippets often have only 1-2 chunks with lower average similarity.
    if len(scores) <= 2 and overlap >= required_overlap and coverage >= 0.75:
        return True

    return False


def enforce_source_footer(answer: str, source_line: str) -> str:
    text = (answer or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    source_match = re.search(r"(?im)^\s*source\s*:\s*", text)
    if source_match:
        text = text[:source_match.start()].rstrip()
    if not text:
        return f"Source:\n{source_line}"
    return f"{text}\n\nSource:\n{source_line}"


def chunk_has_diagram_cue(chunk) -> bool:
    haystack = f"{chunk.get('title', '')} {chunk.get('text', '')}"
    return bool(DIAGRAM_CUE_RE.search(str(haystack)))


def should_include_diagram(strong_chunks) -> bool:
    for chunk, _ in strong_chunks:
        if chunk_has_diagram_cue(chunk):
            return True
    return False


def clean_diagram_label(label: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(label or "")).strip(" -–:;,.")
    cleaned = cleaned.replace('"', "'")
    if len(cleaned) > 72:
        cleaned = cleaned[:72].rstrip(" -:;,")
    return cleaned


def detect_diagram_kind(nodes, raw_text: str) -> str:
    hay = f"{' '.join(nodes)} {raw_text}".lower()
    if any(token in hay for token in ("layer", "tier", "architecture")):
        return "architecture"
    if any(token in hay for token in ("phase", "step", "workflow", "process", "migration")):
        return "process"
    return "general"


def extract_diagram_nodes(text, max_nodes=6):
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if not raw:
        return []

    nodes = []
    seen = set()

    # Prefer semantic numbered items like "Layer 1 - User Layer" or "Phase 2: Provisioning".
    semantic_pattern = re.compile(
        r"\b(?P<term>layer|tier|phase|step|component|module)\s*"
        r"(?P<num>\d{1,2})\s*[-:.)]*\s*(?P<label>[A-Za-z][A-Za-z0-9/&()\- ]{2,60})"
        r"(?=[:.;,]|$)",
        flags=re.IGNORECASE,
    )
    for match in semantic_pattern.finditer(raw):
        term = str(match.group("term")).title()
        num = str(match.group("num")).strip()
        label = clean_diagram_label(match.group("label"))
        candidate = clean_diagram_label(f"{term} {num}: {label}")
        key = candidate.lower()
        if not candidate or key in seen:
            continue
        seen.add(key)
        nodes.append(candidate)
        if len(nodes) >= max_nodes:
            return nodes

    # Then use generic numbered list entries like "1. Evaluation:".
    numbered_pattern = re.compile(
        r"(?:^|[\s])(?P<num>\d{1,2})\s*[.)-]\s*(?P<label>[A-Za-z][A-Za-z0-9/&()\- ]{2,60}?)(?=[:.;,])",
        flags=re.IGNORECASE,
    )
    for match in numbered_pattern.finditer(raw):
        label = clean_diagram_label(match.group("label"))
        if label.lower() in {"answer", "diagram", "in short"}:
            continue
        key = label.lower()
        if not label or key in seen:
            continue
        seen.add(key)
        nodes.append(label)
        if len(nodes) >= max_nodes:
            return nodes

    # Last fallback: titled noun phrases.
    titled = re.findall(
        r"\b([A-Za-z][A-Za-z0-9/&()\- ]{2,45}\s(?:layer|phase|step|component|module|tier))\b",
        raw,
        flags=re.IGNORECASE,
    )
    for candidate in titled:
        label = clean_diagram_label(candidate)
        key = label.lower()
        if not label or key in seen:
            continue
        seen.add(key)
        nodes.append(label)
        if len(nodes) >= max_nodes:
            break
    return nodes


def build_fallback_diagram_block(strong_chunks) -> str:
    chosen_text = ""
    for chunk, _ in strong_chunks:
        if chunk_has_diagram_cue(chunk):
            chosen_text = str(chunk.get("text", "") or "")
            break
    if not chosen_text and strong_chunks:
        chosen_text = str(strong_chunks[0][0].get("text", "") or "")

    nodes = extract_diagram_nodes(chosen_text, max_nodes=6)
    kind = detect_diagram_kind(nodes, chosen_text)
    direction = "LR" if kind == "architecture" else "TD"
    edge_label = "Data Flow" if kind == "architecture" else ("Next Phase" if kind == "process" else "Flow")
    node_prefix = "L" if kind == "architecture" else ("P" if kind == "process" else "N")

    if len(nodes) >= 2:
        lines = ["Diagram:", "```mermaid", f"graph {direction}"]
        ids = []
        for idx, label in enumerate(nodes, start=1):
            safe = clean_diagram_label(label)
            node_id = f"{node_prefix}{idx}"
            ids.append(node_id)
            lines.append(f'    {node_id}["{safe}"]')
        for idx in range(1, len(nodes)):
            lines.append(f"    {ids[idx - 1]} -->|{edge_label}| {ids[idx]}")

        palette = ["#e7f0ff", "#e9f7ef", "#fff7e6", "#f6f0ff", "#eef7ff", "#f9f9f9"]
        for idx, node_id in enumerate(ids):
            fill = palette[idx % len(palette)]
            lines.append(f"    style {node_id} fill:{fill},stroke:#333,stroke-width:1.2px")

        lines.append("```")
        return "\n".join(lines)

    if len(nodes) == 1:
        safe = clean_diagram_label(nodes[0])
        return (
            "Diagram:\n"
            "```mermaid\n"
            "graph TD\n"
            f'    N1["{safe}"]\n'
            '    N2["Details from transcript"]\n'
            "    N1 -->|Flow| N2\n"
            "    style N1 fill:#e7f0ff,stroke:#333,stroke-width:1.2px\n"
            "    style N2 fill:#eef7ff,stroke:#333,stroke-width:1.2px\n"
            "```"
        )

    return "Diagram:\n- Diagram is referenced in the provided content."


def ensure_diagram_section(answer: str, strong_chunks, require_diagram: bool) -> str:
    text = (answer or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or not require_diagram:
        return text

    if re.search(r"(?im)^\s*diagram\s*:\s*$", text):
        return text
    if re.search(r"(?is)```(?:\s*)(?:mermaid|diagram|flowchart|sequence|graph|uml)\b", text):
        return text

    diagram_block = build_fallback_diagram_block(strong_chunks)
    summary_match = re.search(r"(?im)^\s*summary\s*:\s*$", text)
    source_match = re.search(r"(?im)^\s*source\s*:\s*$", text)

    if summary_match:
        insert_at = summary_match.start()
        return f"{text[:insert_at].rstrip()}\n\n{diagram_block}\n\n{text[insert_at:].lstrip()}"
    if source_match:
        insert_at = source_match.start()
        return f"{text[:insert_at].rstrip()}\n\n{diagram_block}\n\n{text[insert_at:].lstrip()}"
    return f"{text}\n\n{diagram_block}"


def canonical_doc_variants(name):
    raw = str(name or "").strip().lower()
    if not raw:
        return set()

    base = os.path.basename(raw)
    stem, ext = os.path.splitext(base)
    stem_key = re.sub(r"[^a-z0-9]+", "", stem)
    ext_key = re.sub(r"[^a-z0-9]+", "", ext)

    variants = set()
    for item in (raw, base, stem):
        item = item.strip()
        if item:
            variants.add(item)

    if stem_key:
        variants.add(stem_key)
    if stem_key and ext_key:
        variants.add(f"{stem_key}.{ext_key}")

    # Approximate secure_filename normalization for robust filename matching.
    secureish = re.sub(r"\s+", "_", base)
    secureish = re.sub(r"[^a-z0-9_.-]+", "", secureish).strip("._")
    if secureish:
        variants.add(secureish)

    return variants


def normalize_document_names(document):
    names = []
    if isinstance(document, str):
        names = [document]
    elif isinstance(document, (list, tuple, set)):
        names = [str(item) for item in document if item is not None]
    return [str(name).strip() for name in names if str(name).strip()]


def looks_like_video_title(name):
    base = os.path.basename(str(name or "").strip().lower())
    if not base:
        return False
    _, ext = os.path.splitext(base)
    return ext in VIDEO_EXTENSIONS


def is_video_chunk(chunk):
    number = str(chunk.get("number", "")).strip().upper()
    if number == "VIDEO":
        return True
    title = str(chunk.get("title", "")).strip()
    return looks_like_video_title(title)


def grounding_thresholds(strong_chunks):
    if not strong_chunks:
        return SIM_THRESHOLD, MIN_AVG_SIM
    video_hits = 0
    for chunk, _ in strong_chunks:
        if is_video_chunk(chunk):
            video_hits += 1
    if video_hits >= (len(strong_chunks) // 2 + 1):
        return VIDEO_SIM_THRESHOLD, VIDEO_MIN_AVG_SIM
    return SIM_THRESHOLD, MIN_AVG_SIM


def retrieval_min_score(requested_titles, requested_names, metadata):
    if requested_titles:
        if any(looks_like_video_title(name) for name in requested_names):
            return 0.30
        return 0.35

    if metadata:
        video_count = sum(1 for chunk in metadata if is_video_chunk(chunk))
        if (video_count / max(1, len(metadata))) >= 0.5:
            return VIDEO_SIM_THRESHOLD

    return SIM_THRESHOLD


def user_storage_key(user_sub):
    raw = str(user_sub or "").strip().lower()
    if not raw:
        return "anonymous"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def resolve_index_paths(user_sub=None):
    if user_sub:
        folder = os.path.join(USER_INDEX_ROOT, user_storage_key(user_sub))
    else:
        folder = INDEX_ROOT
    return os.path.join(folder, "index.faiss"), os.path.join(folder, "metadata.json")


def load_index_and_metadata(index_path, meta_path):
    index_mtime = os.path.getmtime(index_path)
    meta_mtime = os.path.getmtime(meta_path)
    cache_key = (index_path, meta_path)

    with _INDEX_CACHE_LOCK:
        cached = _INDEX_CACHE.get(cache_key)
        if (
            cached
            and cached["index_mtime"] == index_mtime
            and cached["meta_mtime"] == meta_mtime
        ):
            return cached["index"], cached["metadata"]

    index = faiss.read_index(index_path)
    with open(meta_path, "r", encoding="utf-8") as f:
        metadata = json.load(f)
    if not isinstance(metadata, list):
        raise RuntimeError("metadata.json is not a valid chunk list.")

    with _INDEX_CACHE_LOCK:
        _INDEX_CACHE[cache_key] = {
            "index_mtime": index_mtime,
            "meta_mtime": meta_mtime,
            "index": index,
            "metadata": metadata,
        }
    return index, metadata


def select_primary_source_title(strong_chunks, question=None, intent=None) -> str:
    """Pick one source title using topic-token evidence, then relevance score."""
    title_scores = {}
    title_token_hits = {}
    title_order = []
    question_kw, _ = grounding_query_tokens(question, intent=intent)

    for chunk, score in strong_chunks:
        title = str(chunk.get("title", "Untitled document")).strip() or "Untitled document"
        if title not in title_scores:
            title_scores[title] = 0.0
            title_token_hits[title] = 0
            title_order.append(title)
        try:
            title_scores[title] += float(score)
        except (TypeError, ValueError):
            continue

        if question_kw:
            chunk_kw = expanded_keyword_set(
                f"{str(chunk.get('title', ''))} {str(chunk.get('text', ''))}"
            )
            hits = 0
            for token in question_kw:
                if token_matches_context(token, chunk_kw):
                    hits += 1
            title_token_hits[title] += hits

    if not title_order:
        return "Uploaded document"

    best_title = title_order[0]
    best_hits = title_token_hits.get(best_title, 0)
    best_score = title_scores[best_title]
    for title in title_order[1:]:
        hits = title_token_hits.get(title, 0)
        score = title_scores[title]
        if hits > best_hits:
            best_hits = hits
            best_score = score
            best_title = title
            continue
        if hits == best_hits and score > best_score:
            best_score = score
            best_title = title
    return best_title


def normalize_document_filter(document):
    names = normalize_document_names(document)

    normalized = set()
    for name in names:
        normalized.update(canonical_doc_variants(name))
    return normalized


# ---------------- MAIN QUERY ----------------
def run_query(question, document=None, user_sub=None, user_name=None):
    small_talk_reply = conversational_reply(question, user_name=user_name)
    if small_talk_reply:
        return {
            "answer": small_talk_reply,
            "chunks": []
        }

    index_path, meta_path = resolve_index_paths(user_sub=user_sub)
    if not os.path.exists(index_path) or not os.path.exists(meta_path):
        return {"answer": "No indexed documents found for your account. Upload documents first.", "chunks": []}

    try:
        index, metadata = load_index_and_metadata(index_path, meta_path)
    except Exception as exc:
        raise RuntimeError(f"Unable to load search index: {exc}") from exc

    query_vec = embed(question)
    intent = analyze_user_intent(question, question_vec=query_vec)
    requested_names = normalize_document_names(document)
    requested_titles = normalize_document_filter(document)
    search_k = TOP_K
    if requested_titles:
        # When filtering by document title, search deeper and then keep matching chunks.
        search_k = min(max(TOP_K * 20, 50), max(1, len(metadata)))
    min_score = retrieval_min_score(requested_titles, requested_names, metadata)

    scores, indices = index.search(query_vec, search_k)

    strong_chunks = []
    for idx, score in zip(indices[0], scores[0]):

        if idx == -1:
            continue

        if score < min_score:
            continue

        chunk = metadata[idx]
        if requested_titles:
            title = str(chunk.get("title", "")).strip()
            title_variants = canonical_doc_variants(title)
            if requested_titles.isdisjoint(title_variants):
                continue
        strong_chunks.append((chunk, score))
        if len(strong_chunks) >= TOP_K:
            break

    if len(strong_chunks) == 0:
        return {
            "answer": OUT_OF_SCOPE_REPLY,
            "chunks": []
        }

    if not is_query_grounded(question, strong_chunks, intent=intent):
        return {
            "answer": OUT_OF_SCOPE_REPLY,
            "chunks": []
        }

    formatted = []
    source_line = select_primary_source_title(strong_chunks, question=question, intent=intent)
    response_sections = response_sections_for_intent(intent)
    auto_diagram = should_include_diagram(strong_chunks) and not intent.get("specific_sections_requested")
    diagram_required = auto_diagram or ("diagram" in response_sections)
    if diagram_required:
        response_sections = ensure_response_section(response_sections, "diagram", before="summary")
    intent["response_sections"] = list(response_sections)

    for i, (chunk, score) in enumerate(strong_chunks):
        title = str(chunk.get("title", "Untitled document")).strip() or "Untitled document"
        start = chunk.get("start")
        end = chunk.get("end")
        page = chunk.get("page")

        if start in (None, "", "None"):
            start = page if page not in (None, "", "None") else "N/A"
        if end in (None, "", "None"):
            end = page if page not in (None, "", "None") else "N/A"

        formatted.append(f"""
Document {chunk.get('number', i + 1)}
Title: {title}
Time: {start} - {end}
Content:
{chunk.get('text', '')}
Similarity: {score:.4f}
""")

    context = "\n------------------\n".join(formatted)

    question_for_prompt = expand_short_question(question)
    prompt = build_rag_prompt(
        question_for_prompt,
        context,
        response_sections,
        source_line,
        intent=intent,
        retry=False,
    )
    answer = normalize_answer(generate(prompt))
    if should_retry_answer(answer, response_sections):
        retry_prompt = build_rag_prompt(
            question_for_prompt,
            context,
            response_sections,
            source_line,
            intent=intent,
            retry=True,
        )
        answer = normalize_answer(generate(retry_prompt))
    answer = trim_answer_to_requested_sections(
        answer,
        response_sections,
        specific_only=bool(intent.get("specific_sections_requested")),
    )
    answer = ensure_diagram_section(answer, strong_chunks, diagram_required)
    answer = enforce_source_footer(answer, source_line)

    return {
        "answer": answer,
        "chunks": context
    }
