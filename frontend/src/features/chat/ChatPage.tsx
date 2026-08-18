import { FormEvent, useState } from "react";

import { queryApi } from "../../api/queryApi";

export function ChatPage() {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!question.trim()) return;
    setBusy(true);
    try {
      const response = await queryApi.ask(question.trim());
      setAnswer(response.answer);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page-shell chat-page">
      <section className="hero-copy">
        <p className="eyebrow">Evidence-grounded financial analysis</p>
        <h1>Ask the market with traceable evidence.</h1>
        <p className="muted">Fixture mode is available while data connectors are being implemented.</p>
      </section>
      <form className="query-form" onSubmit={submit}>
        <label htmlFor="question">Question</label>
        <textarea
          id="question"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="Ví dụ: Giá FPT trong phiên gần nhất là bao nhiêu?"
          rows={4}
        />
        <button type="submit" disabled={busy || !question.trim()}>
          {busy ? "Đang xử lý..." : "Hỏi FinAgent"}
        </button>
      </form>
      {answer && (
        <section className="answer-panel" aria-live="polite">
          <p className="eyebrow">Answer</p>
          <p>{answer}</p>
        </section>
      )}
    </main>
  );
}
