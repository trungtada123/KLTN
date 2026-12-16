"""Isolated Gemini 3.1 Flash-Lite runtime; frozen pilot remains unchanged."""
from .model import (MODEL, MODEL_ID, CandidateAProvider,
    AIQuestionInterpreterRequirements, AIQuestionInterpreterConfirm)

__all__ = ['MODEL', 'MODEL_ID', 'CandidateAProvider',
    'AIQuestionInterpreterRequirements', 'AIQuestionInterpreterConfirm']
