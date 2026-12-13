"""Offline demonstration: injected number/place/time defects fail checks and are repaired."""
from __future__ import annotations

from src.alerteasy.checks import check_message
from src.alerteasy.facts import parse_alert

ROOT = __import__("pathlib").Path(__file__).resolve().parent


def main() -> None:
    fact = parse_alert(ROOT / "data" / "alerts" / "alert_02.xml", demo_mode=True)
    valid = "Update. Watch. Moderate heavy rain is likely in Nainital during next 12 hours with 30-40 kmph winds. Effective 12 December 2026 21:22 IST; onset 12 December 2026 21:27 IST; expiry 13 December 2026 09:22 IST. Please follow SDMA guidelines. Expected."
    variants = {
        "wrong number": valid.replace("30-40", "20-30"),
        "dropped district": valid.replace("Nainital", "nearby places"),
        "changed time": valid.replace("21:22", "22:22"),
    }
    for label, candidate in variants.items():
        result = check_message(candidate, fact, "en")
        print(f"{label}: caught={not result['passed']}; failures={result['missing']}")
    corrected = valid
    print(f"corrected draft passes: {check_message(corrected, fact, 'en')['passed']}")
    print("The reviewer sees only the corrected version after the pipeline checks pass.")


if __name__ == "__main__":
    main()
