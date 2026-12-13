from __future__ import annotations

import importlib.util
import json
import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.alerteasy.checks import _exact_source_phrases, check_backtranslation, check_message
from src.alerteasy.facts import DISTRICTS, LOCALITIES, FactSheet
from src.alerteasy.language_config import LANGUAGE_CATALOG, headline_scope_and_certainty, target_languages
from src.alerteasy.phrase_templates import phrase_templates

LANGUAGES = {code: LANGUAGE_CATALOG[code]["name"] for code in target_languages()}
HAZARD_TERMS = {
    "Dense Fog": {"en": ["dense fog"], "hi": ["घना कोहरा"], "ml": ["കനത്ത മൂടൽമഞ്ഞ്"]},
    "Heavy Rain": {"en": ["heavy rain"], "hi": ["भारी बारिश"], "ml": ["കനത്ത മഴ"]},
    "Heavy Snow": {"en": ["heavy snow"], "hi": ["भारी बर्फबारी"], "ml": ["കനത്ത മഞ്ഞുവീഴ്ച"]},
    "Cyclone": {"en": ["cyclone"], "hi": ["चक्रवात"], "ml": ["ചുഴലിക്കാറ്റ്"]},
    "Avalanche": {"en": ["avalanche"], "hi": ["हिमस्खलन"], "ml": ["ഹിമപാത"]},
    "Thunder shower": {"en": ["thunder shower", "thunderstorm"], "hi": ["गरज के साथ बारिश", "आंधी"], "ml": ["ഇടിമിന്നലോടുകൂടിയ മഴ", "ഇടിമിന്നൽ"]},
    "Moderate Rain": {"en": ["moderate rain"], "hi": ["मध्यम बारिश"], "ml": ["മിതമായ മഴ"]},
    "Thunderstorm with Lightning": {"en": ["thunderstorm", "lightning"], "hi": ["आंधी", "बिजली"], "ml": ["ഇടിമിന്നൽ"]},
}


def _text_result(value: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(value, str):
        return value, {"finish_reason": None, "usage": None, "api_errors": []}
    return str(getattr(value, "content", "") or ""), {
        "finish_reason": getattr(value, "finish_reason", None),
        "usage": getattr(value, "usage", None),
        "api_errors": getattr(value, "api_errors", []),
    }


def _call_text(ask_llm: Callable[[str], Any], prompt: str) -> str:
    content, _meta = _text_result(ask_llm(prompt))
    if not content.strip():
        raise RuntimeError("Model returned empty content")
    return content.strip()


def search_glossary(query: str, search_fn: Callable[[str, int], list[str]], ask_llm: Callable[[str], Any], top_k: int = 5) -> list[str]:
    """Prefer local Chroma retrieval; use the SEARCH/ANSWER loop only as fallback."""
    direct_docs = search_fn(query, top_k)
    if direct_docs:
        return list(dict.fromkeys(direct_docs))

    task_path = Path(__file__).resolve().parents[1] / "03_agentic_rag" / "task.py"
    spec = importlib.util.spec_from_file_location("alerteasy_original_agent_loop", task_path)
    if spec is None or spec.loader is None:
        return search_fn(query, top_k)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    collected: list[str] = []

    def tracking_search(search_query: str, count: int) -> list[str]:
        docs = search_fn(search_query, count)
        collected.extend(docs)
        return docs

    try:
        module.run_agentic_rag(f"Find approved glossary terms for: {query}", tracking_search, lambda p: _call_text(ask_llm, p), max_steps=1, finalize_if_exhausted=False)
    except Exception:
        # The direct Chroma retrieval remains available when the agent call fails.
        pass
    collected.extend(search_fn(query, top_k))
    return list(dict.fromkeys(collected))


def _validated_evidence_ids(query: str, search_with_ids_fn: Callable[[str, int], list[dict[str, str]]] | None) -> list[str]:
    if search_with_ids_fn is None:
        return []
    docs = search_with_ids_fn(query, 8)
    valid_ids = {doc.get("id", "") for doc in docs if doc.get("id")}
    citation_text = " ".join(f"[{doc_id}]" for doc_id in valid_ids)
    task_path = Path(__file__).resolve().parents[1] / "04_capstone" / "task.py"
    spec = importlib.util.spec_from_file_location("alerteasy_capstone_evidence", task_path)
    if spec is None or spec.loader is None:
        return []
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._extract_valid_citations(citation_text, valid_ids)


def _clean_headline(headline: str) -> str:
    # Some CAP headlines contain whitespace before the closing parenthesis.
    return re.sub(r"^\s*\(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}\s*\)\s*", "", headline)


def _expiry_ist(fact: FactSheet, lang: str = "en") -> str:
    return phrase_templates(fact, lang)["expiry"]


def _instruction_for_language(instruction: str, lang: str) -> str:
    table = {
        "Please follow SDMA guidelines.": {"en": "Please follow SDMA guidelines.", "hi": "कृपया SDMA दिशानिर्देशों का पालन करें।", "ml": "ദയവായി SDMA മാർഗ്ഗനിർദ്ദേശങ്ങൾ പാലിക്കുക."},
        "Avoid water sports activities and do not venture into the sea": {"en": "Avoid water sports activities and do not venture into the sea.", "hi": "जल क्रीड़ा न करें और समुद्र में न जाएँ।", "ml": "ജലകായിക പ്രവർത്തനങ്ങൾ ഒഴിവാക്കുക; കടലിലേക്ക് പോകരുത്."},
        "Restrict movement to only carefully selected safer routes with extreme care": {"en": "Restrict movement to carefully selected safer routes with extreme care.", "hi": "बहुत सावधानी से चुने गए सुरक्षित मार्गों पर ही चलें।", "ml": "വളരെ ശ്രദ്ധയോടെ തിരഞ്ഞെടുത്ത സുരക്ഷിത വഴികളിലൂടെ മാത്രം സഞ്ചരിക്കുക."},
        "Evacuate from unprotected settlements near the avalanche path": {"en": "Evacuate from unprotected settlements near the avalanche path.", "hi": "हिमस्खलन के रास्ते के पास असुरक्षित बस्तियों से निकलें।", "ml": "ഹിമപാത പാതയ്ക്കടുത്തുള്ള സുരക്ഷിതമല്ലാത്ത കുടിയേറ്റങ്ങളിൽ നിന്ന് ഒഴിഞ്ഞുപോകുക."},
        "Unsafe conditions.": {"en": "Unsafe conditions.", "hi": "असुरक्षित स्थितियाँ।", "ml": "സുരക്ഷിതമല്ലാത്ത സാഹചര്യം."},
        "Unsafe conditions": {"en": "Unsafe conditions.", "hi": "असुरक्षित स्थितियाँ।", "ml": "സുരക്ഷിതമല്ലാത്ത സാഹചര്യം."},
    }
    entry = table.get(instruction.rstrip("."), table.get(instruction, {}))
    return entry.get(lang, instruction if lang == "en" else "")


def _number_terms(fact: FactSheet) -> list[str]:
    headline = _clean_headline(fact.fields.get("headline", ""))
    text = " ".join((headline, fact.fields.get("description", ""), fact.fields.get("instruction", "")))
    date_tokens = re.findall(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b", text)
    without_dates = re.sub(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b", " ", text)
    numbers = re.findall(r"(?<!\w)\d+(?:[-–]\d+)?(?:\s*(?:kmph|km/h|meters?|meter|hours?|hrs?|minutes?))?", without_dates, flags=re.I)
    return list(dict.fromkeys(date_tokens + [n.strip() for n in numbers if n.strip()]))


def _must_keep(fact: FactSheet, lang: str) -> dict[str, Any]:
    templates = phrase_templates(fact, lang)
    headline = fact.fields.get("headline", "")
    issuer = "IMD-Lakshadweep Disaster Management Authority" if "IMD-Lakshadweep Disaster Management Authority" in headline else ""
    return {
        "hazard": {"source": fact.hazard, "approved_spellings": HAZARD_TERMS.get(fact.hazard, {}).get(lang, [fact.hazard])},
        "alert_level": fact.alert_level,
        "certainty": fact.certainty,
        "required_hedge_wording": templates["certainty"] or fact.certainty,
        "required_scope_wording": templates["scope"] or None,
        "message_type_and_wording": templates["sentence2"] or fact.fields.get("msgType"),
        "districts_from_english_headline": [{"english": name, "approved": [name, DISTRICTS.get(name, {}).get(lang, name)]} for name in fact.districts],
        "quantity_phrases_to_copy_verbatim": [term for term in _number_terms(fact)
                                               if not re.search(r"(?i)\d+\s*(?:hours?|hrs?|minutes?)", term)
                                               and not any(term.casefold() in phrase.casefold() for phrase in _exact_source_phrases(fact))],
        "exact_source_phrases_to_preserve_verbatim": _exact_source_phrases(fact),
        "issuer_name_to_keep_at_message_end": issuer or None,
        "duration": [templates["duration"]] if templates["duration"] else [],
        "expiry_ist": templates["expiry"],
        "instructions": [_instruction_for_language(inst, lang) for inst in fact.instructions],
        "source_conflicts_to_preserve_and_flag": [flag for flag in fact.flags if flag.startswith("Conflict:")],
    }


def _relevant_glossary_lines(fact: FactSheet, glossary: list[str], lang: str) -> list[str]:
    keys = [fact.hazard, *fact.districts, fact.alert_level or "", "SDMA", "Watch", "Alert"]
    keys += [phrase.split()[0] for phrase in fact.instructions if phrase]
    keys = [key.casefold() for key in keys if key]
    selected: list[str] = []
    for chunk in glossary:
        for line in chunk.splitlines():
            if line.casefold().lstrip("- ").startswith("watch |"):
                continue
            if line.strip() and any(key in line.casefold() for key in keys) and line not in selected:
                selected.append(line.strip())
    templates = phrase_templates(fact, lang)
    source_level = fact.alert_level or "Watch"
    translated_level = templates["watch_level"] if source_level == "Watch" else templates["alert_level"]
    level_line = f"{source_level} | Hindi: {translated_level}" if lang == "hi" else f"{source_level} | {LANGUAGES[lang]}: {translated_level}"
    return selected[:9] + [level_line] if selected else [level_line]


def _language_prompt(fact: FactSheet, glossary: list[str], lang: str, previous_error: str = "") -> str:
    strict_retry = "" if not previous_error else f"\nYour previous draft failed these checks: {previous_error}. Correct them."
    keep = _must_keep(fact, lang)
    templates = phrase_templates(fact, lang)
    grammar = LANGUAGE_CATALOG[lang]["sentence_guidance"]
    maximum = 50 if lang == "hi" else 45
    districts = [{"source": name, "approved": list(dict.fromkeys([DISTRICTS.get(name, {}).get(lang, name), name]))} for name in fact.districts]
    instructions = [_instruction_for_language(instruction, lang) for instruction in fact.instructions]
    exact = _exact_source_phrases(fact)
    quantities = [term for term in _number_terms(fact)
                  if not re.search(r"(?i)\d+\s*(?:hours?|hrs?|minutes?)", term)
                  and not any(term.casefold() in phrase.casefold() for phrase in exact)]
    source_conflicts = [flag for flag in fact.flags if flag.startswith("Conflict:")]
    level = templates["watch_level"] if fact.alert_level == "Watch" else templates["alert_level"]
    return f"""Write a natural, simple {LANGUAGES[lang]} alert in exactly 3 complete sentences. Return only the alert text.
{grammar}
Word count is a warning only ({maximum} words); accuracy takes priority, so exceed it when needed to keep every fact and instruction.
Code-filled phrases (copy verbatim): hazard/certainty={templates['hazard_clause']}; certainty={templates['certainty']}; scope={templates['scope']}; duration={templates['duration']}; expiry={templates['expiry']}; update={templates['update']}; sentence 2={templates['sentence2']}.
Sentence 1 must preserve alert level {level}, hazard/certainty phrase, scope phrase, EVERY district from this list {json.dumps(districts, ensure_ascii=False)}, the exact duration phrase {templates['duration']}, every required quantity {json.dumps(quantities, ensure_ascii=False)}, and EVERY exact-source phrase {json.dumps(exact, ensure_ascii=False)}. Use the complete hazard/certainty phrase exactly once; do not add another "is" or repeat the certainty word. Copy quantities and exact-source phrases character-for-character; NEVER omit or translate them. English expiry belongs in sentence 1; Hindi expiry does NOT belong in sentence 1. If issuer is listed, place it at the very end of sentence 1.
Sentence 2 must copy this exact code-filled sentence: {templates['sentence2']}
Sentence 3 must contain every official instruction below, preserving every action and qualifier. Do not summarize, weaken, merge away or omit any action. Join the full translated clauses with a natural conjunction: {json.dumps(instructions, ensure_ascii=False)}.
Keep both values for unresolved conflicts; never choose one. Conflict flags: {json.dumps(source_conflicts, ensure_ascii=False)}. Never add facts or advice. Use these relevant approved glossary terms: {chr(10).join(_relevant_glossary_lines(fact, glossary, lang))}.
{strict_retry}"""


def _strip_plain_reply(content: str, lang: str) -> str:
    text = content.strip()
    fenced = re.fullmatch(r"```(?:\w+)?\s*(.*?)\s*```", text, flags=re.S)
    if fenced:
        text = fenced.group(1).strip()
    text = re.sub(rf"(?i)^{re.escape(LANGUAGE_CATALOG[lang]['name'])}\s*:\s*", "", text).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        text = text[1:-1].strip()
    return text


def _write_debug(fact: FactSheet, lang: str, attempt: int, prompt: str, raw_reply: str | None, meta: dict[str, Any], error: str, phase: str = "generation") -> str:
    suffix = f"{attempt}.txt" if phase == "generation" else f"{phase}_{attempt}.txt"
    path = Path(__file__).resolve().parents[2] / "outputs" / "debug" / f"{Path(fact.source_file).stem}_{lang}_{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        f"ALERT: {fact.source_file}\nLANGUAGE: {lang}\nATTEMPT: {attempt}\n"
        f"\nFULL PROMPT:\n{prompt}\n"
        f"\nRAW MODEL REPLY (repr):\n{raw_reply!r}\n"
        f"\nFINISH_REASON:\n{meta.get('finish_reason')!r}\n"
        f"\nTOKEN_USAGE:\n{meta.get('usage')!r}\n"
        f"\nAPI_ERRORS:\n{meta.get('api_errors')!r}\n"
        f"\nGENERATION_OR_CHECK_ERROR:\n{error}\n"
    )
    path.write_text(text, encoding="utf-8")
    return str(path)


def _readability(message: str, lang: str) -> dict[str, Any]:
    if not message.strip():
        return {}
    sentences = [s for s in re.split(r"[.!?।]+", message) if s.strip()]
    words = message.split()
    avg_sentence = len(words) / max(1, len(sentences))
    long_share = sum(len(w) > 10 for w in words) / max(1, len(words))
    score: dict[str, Any] = {"average_sentence_words": round(avg_sentence, 2), "long_word_share": round(long_share, 3)}
    if LANGUAGE_CATALOG[lang]["readability"] == "flesch":
        syllables = sum(max(1, len(re.findall(r"[aeiouy]+", w.lower()))) for w in words)
        score["flesch_reading_ease"] = round(206.835 - 1.015 * len(words) / max(1, len(sentences)) - 84.6 * syllables / max(1, len(words)), 1)
        score["flesch_kincaid_grade"] = round(0.39 * len(words) / max(1, len(sentences)) + 11.8 * syllables / max(1, len(words)) - 15.59, 1)
    return score


def _response_meta(exc: Exception) -> tuple[str | None, dict[str, Any]]:
    return getattr(exc, "raw_content", None), {
        "finish_reason": getattr(exc, "finish_reason", None),
        "usage": getattr(exc, "usage", None),
        "api_errors": getattr(exc, "api_errors", []),
    }


def _backtranslation_prompt(message: str, lang: str, fact: FactSheet) -> str:
    english = phrase_templates(fact, "en")
    return f"Translate this {LANGUAGES[lang]} alert faithfully into English. Return only the translation, with no labels or explanation. Do not repair, omit or add facts. Spell the alert level exactly as 'Watch' (never transliterate वाच as 'Vach'). Preserve these exact English phrases verbatim: hazard-and-certainty={english['hazard_clause']!r}; certainty={english['certainty']!r}; scope={english['scope']!r}; duration={english['duration']!r}; expiry={english['expiry']!r}; update={english['update']!r}. Keep the hazard, places, all numbers and every instruction. Keep 3 sentences and the official instruction in sentence 3.\nMESSAGE:\n{message}"


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"```(?:json)?\s*|```", "", text, flags=re.I).strip()
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", cleaned):
        try:
            value, _end = decoder.raw_decode(cleaned[match.start():])
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            continue
    raise ValueError("No valid JSON object found in model reply")


import hashlib


def _cached_call(prompt: str, ask_llm: Callable[[str], Any], fact: FactSheet, lang: str, phase: str) -> tuple[str, dict[str, Any]]:
    root = Path(__file__).resolve().parents[2] / "outputs" / "cache"
    root.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    path = root / f"{Path(fact.source_file).stem}_{lang}_{phase}_{key[:16]}.json"
    if path.exists():
        item = json.loads(path.read_text(encoding="utf-8"))
        return item["content"], {"usage": item.get("usage"), "finish_reason": item.get("finish_reason"), "cache_hit": True}
    response = ask_llm(prompt)
    content, meta = _text_result(response)
    if not content.strip():
        raise RuntimeError("Model returned empty content")
    return content, {**meta, "cache_hit": False}


def _save_cache(prompt: str, content: str, meta: dict[str, Any], fact: FactSheet, lang: str, phase: str) -> None:
    root = Path(__file__).resolve().parents[2] / "outputs" / "cache"
    root.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    path = root / f"{Path(fact.source_file).stem}_{lang}_{phase}_{key[:16]}.json"
    path.write_text(json.dumps({"content": content, "usage": meta.get("usage"), "finish_reason": meta.get("finish_reason")}, ensure_ascii=False, indent=2), encoding="utf-8")


def translate_and_verify(
    fact: FactSheet,
    search_fn: Callable[[str, int], list[str]],
    ask_llm: Callable[[str], Any],
    max_retries: int = 1,
    search_with_ids_fn: Callable[[str, int], list[dict[str, str]]] | None = None,
    do_backtranslate: bool = False,
) -> dict[str, Any]:
    query = f"{fact.hazard} {' '.join(fact.districts + fact.places)} {fact.alert_level} SDMA glossary translations"
    glossary = search_glossary(query, search_fn, ask_llm, 3)
    evidence_ids = _validated_evidence_ids(query, search_with_ids_fn)
    messages = {lang: "" for lang in LANGUAGES}
    generation = {lang: {"generation_failed": False, "error": None, "attempts": 0} for lang in LANGUAGES}
    checks: dict[str, Any] = {}
    debug_files: list[str] = []

    # Reuse any prior alert draft that passes the current, stricter deterministic checks.
    prior_path = Path(__file__).resolve().parents[2] / "outputs" / f"{Path(fact.source_file).stem}.json"
    if prior_path.exists():
        try:
            prior = json.loads(prior_path.read_text(encoding="utf-8"))
            if prior.get("fact_sheet", {}).get("source_file") == fact.source_file:
                for lang in LANGUAGES:
                    candidate = prior.get("messages", {}).get(lang, "")
                    if candidate:
                        prior_check = check_message(candidate, fact, lang)
                        if prior_check["passed"]:
                            messages[lang] = candidate
                            checks[lang] = prior_check
                            generation[lang]["reused_validated_draft"] = True
        except (OSError, json.JSONDecodeError):
            pass

    for lang in LANGUAGES:
        if messages[lang]:
            continue
        final_message = ""
        last_check: dict[str, Any] | None = None
        previous_error = ""
        for attempt in range(1, max_retries + 2):
            prompt = _language_prompt(fact, glossary, lang, previous_error)
            generation[lang]["attempts"] = attempt
            raw_reply: str | None = None
            meta: dict[str, Any] = {"finish_reason": None, "usage": None, "api_errors": []}
            try:
                raw_reply, meta = _cached_call(prompt, ask_llm, fact, lang, "message")
                candidate = _strip_plain_reply(raw_reply, lang)
                if not candidate:
                    raise RuntimeError("Model returned empty content")
                last_check = check_message(candidate, fact, lang)
                final_message = candidate
                if last_check["passed"]:
                    if not meta.get("cache_hit"):
                        _save_cache(prompt, raw_reply, meta, fact, lang, "message")
                    break
                previous_error = "; ".join(last_check["missing"])
                debug_files.append(_write_debug(fact, lang, attempt, prompt, raw_reply, meta, f"Checker rejected draft: {previous_error}"))
            except Exception as exc:
                if raw_reply is None:
                    raw_reply, meta = _response_meta(exc)
                previous_error = f"{type(exc).__name__}: {exc}"
                debug_files.append(_write_debug(fact, lang, attempt, prompt, raw_reply, meta, previous_error))
                if getattr(exc, "terminal", False) or attempt == max_retries + 1:
                    break

        if final_message:
            messages[lang] = final_message
            checks[lang] = last_check or check_message(final_message, fact, lang)
            if not checks[lang]["passed"]:
                generation[lang]["generation_failed"] = True
                generation[lang]["error"] = "Generated text did not pass required-fact checks after retries."
        else:
            generation[lang] = {"generation_failed": True, "error": previous_error or "No message was produced.", "attempts": generation[lang]["attempts"]}

    backchecks: dict[str, Any] = {}
    if do_backtranslate:
        for lang, message in messages.items():
            if lang == "en" or not message:
                continue
            prompt = _backtranslation_prompt(message, lang, fact)
            # The back-translation is plain English, which avoids structured JSON formatting failures.
            raw_reply: str | None = None
            meta: dict[str, Any] = {"finish_reason": None, "usage": None, "api_errors": []}
            try:
                raw_reply, meta = _cached_call(prompt, ask_llm, fact, lang, "backtranslation")
                translated = _strip_plain_reply(raw_reply, "en")
                result = check_backtranslation(translated, fact)
                backchecks[lang] = {**result, "backtranslated_text": translated, "cache_hit": meta.get("cache_hit", False)}
                if result.get("passed") and not meta.get("cache_hit"):
                    _save_cache(prompt, raw_reply, meta, fact, lang, "backtranslation")
            except Exception as exc:
                if raw_reply is None:
                    raw_reply, meta = _response_meta(exc)
                debug_files.append(_write_debug(fact, lang, 1, prompt, raw_reply, meta, f"Back-translation failed: {type(exc).__name__}: {exc}", phase="backtranslation"))
                backchecks[lang] = {"passed": False, "error": str(exc)}

    scores: dict[str, Any] = {lang: _readability(message, lang) for lang, message in messages.items() if message}
    generation_failed = any(value["generation_failed"] for value in generation.values())
    checks_pass = all(value.get("passed", False) for value in checks.values()) and len(checks) == sum(bool(v) for v in messages.values())
    backchecks_pass = all(value.get("passed", False) for value in backchecks.values())
    return {
        "messages": messages,
        "generation": generation,
        "generation_failed": generation_failed,
        "check_results": {
            "facts": checks,
            "backtranslation": backchecks,
            "evidence_ids": evidence_ids,
            "debug_files": debug_files,
            "needs_human_attention": generation_failed or not checks_pass or not backchecks_pass or any(v.get("error") for v in generation.values()),
            "generation_errors": {lang: value["error"] for lang, value in generation.items() if value.get("error")},
        },
        "scores": scores,
    }
