import type { QueryProgressEvent } from "../../types/api";

export function queryProgressLabel(text: string): string {
  return text.replace(/\bGemini\b/gi, "AI");
}

export function latestStages(events: QueryProgressEvent[]) {
  const stages = new Map<string, QueryProgressEvent>();
  for (const event of events) stages.set(event.stage, event);
  return stages;
}

export function currentOperation(events: QueryProgressEvent[]) {
  return [...latestStages(events).values()]
    .filter((event) => event.state === "running")
    .sort((left, right) => right.sequence - left.sequence)[0];
}
