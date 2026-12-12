from src.alerteasy.checks import check_message
from src.alerteasy.facts import FactSheet
from src.alerteasy.language_config import target_languages
from src.alerteasy.phrase_templates import phrase_templates


def sample_fact():
    return FactSheet("test.xml", {"msgType": "Update", "headline": "Watch: Heavy Rain very likely at a few places in Nainital during next 12 hours 30-40 kmph", "expires": "2026-12-12T21:22:00+05:30"}, "en-IN", None, "Heavy Rain", "Watch", "Moderate", "Expected", "Likely", ["Nainital"], ["Nainital"], ["30-40 kmph", "12 hours"], ["12 December 2026 21:22 IST"], ["next 12 hours"], ["Please follow SDMA guidelines."])


def good_message():
    return "Watch: Heavy rain is very likely at a few places in Nainital during the next 12 hours with 30-40 kmph winds, until 9:22 PM IST on 12 December. This updates an earlier alert. Please follow SDMA guidelines."


def test_wrong_number_is_caught():
    result = check_message(good_message().replace("30-40", "20-30"), sample_fact(), "en")
    assert not result["passed"]
    assert any("30-40" in failure for failure in result["missing"])


def test_dropped_district_is_caught():
    result = check_message(good_message().replace("Nainital", "the district"), sample_fact(), "en")
    assert not result["passed"]
    assert any("Nainital" in failure for failure in result["missing"])


def test_changed_time_is_caught():
    result = check_message(good_message().replace("9:22", "10:22"), sample_fact(), "en")
    assert not result["passed"]
    assert "expiry clock time" in result["missing"]


def test_missing_very_likely_fails():
    result = check_message(good_message().replace("very likely", "likely"), sample_fact(), "en")
    assert not result["passed"]
    assert "certainty wording:very likely" in result["missing"]


def test_dropped_scope_phrase_fails():
    result = check_message(good_message().replace("at a few places", ""), sample_fact(), "en")
    assert not result["passed"]
    assert "scope wording:at a few places" in result["missing"]


def test_keyword_list_fails_sentence_style():
    result = check_message("Watch. Heavy rain. Very likely. At a few places. Nainital. 12 hours. 9:22 PM IST on 12 December. Update. Please follow SDMA guidelines.", sample_fact(), "en")
    assert not result["passed"]
    assert not result["sentence_style"]


def test_word_count_is_a_warning_only():
    message = good_message()[:-1] + (" at a few places" * 8) + "."
    result = check_message(message, sample_fact(), "en")
    assert result["passed"]
    assert result["word_count_warning"]


def test_hindi_phrase_templates_are_code_filled_and_glossary_based():
    phrases = phrase_templates(sample_fact(), "hi")
    assert phrases["watch_level"] == "वाच"
    assert phrases["certainty"] == "बहुत अधिक संभावना है"
    assert phrases["scope"] == "कुछ स्थानों पर"
    assert phrases["expiry"] == "12 दिसंबर को रात 9:22 बजे (IST) तक"
    assert phrases["update"] == "यह पहले जारी अलर्ट का अपडेट है"


def test_hindi_sentence_template_keeps_expiry_out_of_sentence_one():
    message = "वाच: नैनीताल के कुछ स्थानों पर अगले 12 घंटे 30-40 kmph की हवा के साथ भारी बारिश होने की बहुत अधिक संभावना है। यह पहले जारी अलर्ट का अपडेट है और यह 12 दिसंबर को रात 9:22 बजे (IST) तक मान्य है। कृपया SDMA दिशानिर्देशों का पालन करें।"
    result = check_message(message, sample_fact(), "hi")
    assert result["passed"], result["missing"]
    assert not result["word_count_warning"]


def test_third_configured_language_is_supported(monkeypatch):
    import importlib
    from src.alerteasy import pipeline
    from src.alerteasy.language_config import LANGUAGE_CATALOG

    assert "ml" in LANGUAGE_CATALOG
    monkeypatch.setenv("TARGET_LANGUAGES", "en,hi,ml")
    importlib.reload(pipeline)
    assert target_languages() == ["en", "hi", "ml"]
    assert list(pipeline.LANGUAGES) == ["en", "hi", "ml"]
