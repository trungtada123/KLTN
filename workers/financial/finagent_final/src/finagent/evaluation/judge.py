"""Optional cell20 same-model semantic judge. Evaluation only, never inference."""
from finagent.io.artifacts import verify_prediction_lock, IntegrityFailure

JUDGE_SYSTEM = '\nBạn là bộ chấm Financial QA.\n\nBạn nhận:\n- question\n- reference answer\n- candidate answer\n\nHãy đánh giá candidate có trả lời đúng ý của reference hay không.\n\nKhông yêu cầu giống từng chữ.\n\nĐúng khi:\n- nội dung chính đúng\n- không mâu thuẫn reference\n- đủ cụ thể để trả lời câu hỏi\n- không thêm thông tin làm thay đổi ý nghĩa\n\nNếu candidate nói không đủ thông tin nhưng reference có câu trả lời\nrõ ràng thì đánh giá false.\n\nCHỈ trả JSON:\n\n{\n  "correct": true,\n  "reason": "giải thích ngắn"\n}\n\nKhông markdown.\n'.strip()

class SemanticJudge:
    def __init__(self, prediction_dir, ablation_verbalizer, persist_cache, cache=None):
        self.prediction_dir = prediction_dir
        verify_prediction_lock(prediction_dir)
        self.verbalizer = ablation_verbalizer
        self.persist_cache = persist_cache
        self.cache = {} if cache is None else cache

    def semantic_judge(self, qa_id, strategy, question, reference, candidate):
        verify_prediction_lock(self.prediction_dir)
        key = (qa_id, strategy)
        if key in self.cache:
            return self.cache[key]
        user_prompt = 'QUESTION:\n' + str(question) + '\n\nREFERENCE ANSWER:\n' + str(reference) + '\n\nCANDIDATE ANSWER:\n' + str(candidate)
        result = self.verbalizer.call_gemini(JUDGE_SYSTEM, user_prompt)
        if not result.get('ok'):
            return {'qa_id': qa_id, 'strategy': strategy, 'correct': None, 'reason': result.get('error')}
        parsed = result['parsed']
        row = {'qa_id': qa_id, 'strategy': strategy, 'correct': bool(parsed.get('correct')), 'reason': str(parsed.get('reason') or '')}
        self.cache[key] = row
        self.persist_cache(list(self.cache.values()))
        return row
