"""Exact cell18 normalization and canonical hashing helpers."""
import hashlib
import json
import math
import re
import unicodedata
from decimal import Decimal
import numpy as np

def json_safe(value):
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [json_safe(item) for item in value]
    if isinstance(value, set):
        return sorted((json_safe(item) for item in value))
    if isinstance(value, Decimal):
        return format(value, 'f')
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        value = float(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
    return value

def sha256_object(obj):
    serialized = json.dumps(json_safe(obj), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest()

def normalize_text(text):
    text = str(text or '')
    text = unicodedata.normalize('NFKC', text)
    text = text.replace('\xa0', ' ').replace('“', '"').replace('”', '"')
    text = re.sub('\\s+', ' ', text)
    return text.strip()

