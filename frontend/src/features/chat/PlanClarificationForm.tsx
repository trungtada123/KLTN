import { type FormEvent, useId, useState } from "react";
import type { PlanClarification, PlanFollowup } from "../../types/api";

export function PlanClarificationForm({ clarification, turnId, disabled, onReply }: {
  clarification: PlanClarification;
  turnId: string;
  disabled: boolean;
  onReply: (text: string, followup?: PlanFollowup) => void;
}) {
  const id = useId();
  const [text, setText] = useState("");
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!disabled && text.trim()) onReply(text.trim());
  }
  return <section className="chat-answer financial-report-exchange" aria-label="Làm rõ yêu cầu">
    <p className="financial-report-status">Cần làm rõ</p>
    <p>{clarification.question}</p>
    <form className="financial-clarification" onSubmit={submit}>
      <div className="financial-action-row" role="group" aria-label="Lựa chọn làm rõ">
        {clarification.options.map((option, index) =>
          (clarification.supported_option_indices === undefined || clarification.supported_option_indices.includes(index)) &&
          <button key={`${index}-${option.value}`} type="button" className="chat-history-button" disabled={disabled}
            onClick={() => onReply(option.label, { turn_id: turnId, option_index: index })}>{option.label}</button>)}
      </div>
      <label htmlFor={id}>Thông tin làm rõ</label>
      <div className="financial-clarification-input">
        <input id={id} value={text} maxLength={1500} disabled={disabled}
          onChange={(event) => setText(event.target.value)} placeholder="Nhập ý của bạn…" />
        <button type="submit" className="chat-history-button" disabled={disabled || !text.trim()}>Gửi làm rõ</button>
      </div>
    </form>
  </section>;
}
