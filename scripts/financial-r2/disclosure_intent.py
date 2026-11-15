"""Distinguish a valuation disclosure from a request for its numeric amount."""

from __future__ import annotations

import importlib.util
import re
import sys
from copy import deepcopy
from pathlib import Path
from types import FunctionType

VERSION = "qualitative_measurement_disclosure_v1"
_MEASUREMENT = re.compile(r"\b(?:xac dinh|do luong|ghi nhan) gia tri hop ly\b")
_EXPLANATION = re.compile(
    r"\b(?:noi gi ve|trinh bay|thuyet minh|chinh sach|nguyen tac|phuong phap|co so|cach|viec)\b"
)


def measurement_disclosure(folded):
    return bool(_MEASUREMENT.search(folded) and _EXPLANATION.search(folded))


def install_disclosure_intent(revision_directory: Path):
    # The original revision imports this exact module lazily. Load the verified
    # staged file once, binding private dependencies without editing it.
    module = sys.modules.get("dialogue_maintenance")
    if module is None:
        spec = importlib.util.spec_from_file_location(
            "dialogue_maintenance", revision_directory / "dialogue_maintenance.py",
        )
        if spec is None or spec.loader is None:
            raise ValueError("Disclosure revision module is unavailable")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[spec.name] = module
    if getattr(module.normalize_disclosure, "measurement_version", None) == VERSION:
        return
    original = module.normalize_disclosure
    policy, quantitative = module._POLICY, module._QUANTITATIVE

    class Policy:
        @staticmethod
        def search(text):
            return policy.search(text) or measurement_disclosure(text)

    class Quantitative:
        @staticmethod
        def search(text):
            # Only the compound term loses its numeric trigger. 'bao nhieu',
            # change/comparison, dates and all other user requirements remain
            # subject to the original quantitative and temporal safeguards.
            if measurement_disclosure(text):
                text = re.sub(r"\bgia tri hop ly\b", "measurement disclosure", text)
            return quantitative.search(text)

    bound = FunctionType(
        original.__code__, {**original.__globals__, "_POLICY": Policy,
                            "_QUANTITATIVE": Quantitative},
        original.__name__, original.__defaults__, original.__closure__,
    )
    bound.__kwdefaults__ = deepcopy(original.__kwdefaults__)

    def normalize(*args, **kwargs):
        result = bound(*args, **kwargs)
        if result is not args[0] and result.get("disclosure_period_role"):
            result["disclosure_period_role"]["service_measurement_version"] = VERSION
        return result

    normalize.measurement_version = VERSION
    module.normalize_disclosure = normalize
