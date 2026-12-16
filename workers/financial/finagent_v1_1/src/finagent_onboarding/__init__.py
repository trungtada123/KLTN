"""Source-only report registration; no parser/model/network work on import."""

from .bundle import OnboardingError, inspect_pdf, onboard_bundle, validate_bundle

__all__ = ['OnboardingError', 'inspect_pdf', 'onboard_bundle', 'validate_bundle']
