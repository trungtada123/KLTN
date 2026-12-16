"""Exact AST export from verified Phase5/6 source; no Gold IO."""

import re
import html

def normalize_for_bm25(text):
    """
    Normalize nhẹ.

    - lowercase
    - HTML -> text
    - normalize whitespace

    KHÔNG:
    - bỏ dấu tiếng Việt
    - stemming
    - dùng LLM
    """
    if text is None:
        return ''
    text = str(text)
    text = re.sub('<br\\s*/?>', ' ', text, flags=re.IGNORECASE)
    text = re.sub('<[^>]+>', ' ', text)
    text = html.unescape(text)
    text = text.lower()
    text = re.sub('\\s+', ' ', text)
    return text.strip()

def bm25_tokenize(text):
    """
    Tokenizer deterministic cho tiếng Việt
    và dữ liệu tài chính.

    Giữ được:

      "lợi nhuận"
          ->
      ["lợi", "nhuận"]

      "30/09/2025"
          ->
      ["30/09/2025"]

      "349.658.628.491"
          ->
      ["349.658.628.491"]

      "46.92%"
          ->
      ["46.92%"]

    Không dùng LLM.
    """
    text = normalize_for_bm25(text)
    tokens = re.findall('\n        \\d+(?:[./,-]\\d+)*%?\n        |\n        [^\\W\\d_]+(?:-[^\\W\\d_]+)*\n        ', text, flags=re.UNICODE | re.VERBOSE)
    return tokens
