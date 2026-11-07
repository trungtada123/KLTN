import type { ConversationTurn } from "../../types/api";

export type ConversationQuerySettings = {
  asOf: string;
  snapshotId: string;
  newsMode: "auto" | "live" | "snapshot";
};

type ChatNavigationIntent = {
  question?: string;
  newsMode?: "live" | "snapshot";
  newConversation: boolean;
};

export function readChatNavigationIntent(value: unknown): ChatNavigationIntent | null {
  const state = record(value);
  const question = typeof state.question === "string" && state.question.trim()
    ? state.question : undefined;
  const newsMode = state.newsMode === "live" || state.newsMode === "snapshot"
    ? state.newsMode : undefined;
  if (!question && !newsMode) return null;
  return { question, newsMode, newConversation: state.newConversation === true };
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function propertyValue(source: Record<string, unknown>, ...keys: string[]) {
  for (const key of keys) {
    if (Object.prototype.hasOwnProperty.call(source, key)) return { present: true, value: source[key] };
  }
  return { present: false, value: undefined };
}

function localDateTimeValue(value: unknown) {
  if (typeof value !== "string" || !value) return "";
  const parsed = new Date(value);
  if (!Number.isFinite(parsed.getTime())) return "";
  const local = new Date(parsed.getTime() - parsed.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

export function restoreConversationQuerySettings(turn?: ConversationTurn): ConversationQuerySettings {
  if (!turn) return { asOf: "", snapshotId: "", newsMode: "auto" };

  const requestContext = record(turn.request_context);
  const inputContext = record(requestContext.context);
  const resolvedContext = record(requestContext.resolved_context);
  const resolvedOptions = propertyValue(requestContext, "resolved_options");
  const options = resolvedOptions.present ? record(resolvedOptions.value) : record(turn.request_options);
  const resolvedAsOf = propertyValue(resolvedContext, "as_of", "asOf");
  const inputAsOf = propertyValue(inputContext, "as_of", "asOf");
  const asOf = resolvedAsOf.present ? resolvedAsOf.value : inputAsOf.value;
  const newsModeValue = options.news_mode ?? options.newsMode;
  const newsMode = newsModeValue === "live" || newsModeValue === "snapshot" ? newsModeValue : "auto";
  const effectiveSnapshot = propertyValue(requestContext, "effective_dataset_snapshot_id");
  const requestedSnapshot = propertyValue(requestContext, "requested_dataset_snapshot_id");
  const inputSnapshot = propertyValue(inputContext, "dataset_snapshot_id");
  const resolvedSnapshot = propertyValue(resolvedContext, "dataset_snapshot_id");
  const optionSnapshot = propertyValue(options, "dataset_snapshot_id");
  const snapshotId = effectiveSnapshot.present
    ? effectiveSnapshot.value
    : requestedSnapshot.present
      ? requestedSnapshot.value
      : inputSnapshot.present
        ? inputSnapshot.value
        : resolvedSnapshot.present
          ? resolvedSnapshot.value
      : optionSnapshot.value;

  return {
    asOf: localDateTimeValue(asOf),
    snapshotId: typeof snapshotId === "string" ? snapshotId : "",
    newsMode,
  };
}
