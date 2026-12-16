# Live chat operations

The conversation view keeps each submitted question, its public execution log, selected agents, elapsed time, final response and evidence. It displays real backend operation boundaries rather than simulated timers or percentage completion.

`POST /api/v1/query/stream` accepts the existing query request. It returns Server-Sent Events over a POST fetch stream:

- `progress`: sequence, stage, state (`running`, `completed`, `warning`), public label, optional detail/agents/counts, and backend elapsed milliseconds.
- `result`: the unchanged validated query response, including the persisted trace and canonical citations.
- `error`: a public message when the operation cannot complete.
- Comment heartbeats keep idle connections open without creating progress steps.

Stages are routing, news storage, discovery, verification, market retrieval, synthesis and trace persistence. Discovery article counts mean newly ingested articles; verification article counts mean selected articles. Provider limits remain visible even when stored evidence can answer the question. Live versus snapshot behavior is unchanged.

Progress is request-scoped. Disconnect cancels the request task; the UI abort button stops the fetch and records a cancelled turn. Leaving the chat page also aborts its active request. Only currently open operations animate; previous start markers remain timestamped history. Completed logs collapse and remain available for inspection. Reduced-motion settings disable the decorative transitions and spinners.

The stream publishes public actions, not hidden model reasoning, keys, provider tokens or raw publisher bodies. Model-free synthesis is identified as rules-based in the execution log and final answer metadata. The answer itself arrives after synthesis and validation; token-by-token model output is not invented.

Conversation questions, responses, request controls and terminal statuses are now stored in PostgreSQL. A random browser capability in `X-Conversation-Key` scopes history; the server stores its digest. The browser keeps only that capability, selected conversation and draft locally. Refreshing or restarting the backend restores saved turns and evidence. Public progress logs are currently request-scoped: restored turns explicitly say that their detailed progress was not saved.

The history drawer supports selecting, creating and deleting conversations, plus pagination of the conversation list. Each thread initially restores its latest 200 turns and displays a truncation notice for longer histories; the API supports older turn pages. Switching threads restores their effective query controls once. A snapshot produced by a live answer does not become a user-requested historical pin.

Follow-ups reuse bounded structured entity/topic/time/mode context, never an old assistant answer as new evidence. Explicit current controls override inherited controls. For example, FPT news followed by “Còn VCB thì sao?” preserves the task and time window while replacing the issuer. Ambiguous references ask for clarification. Queries still retrieve and validate evidence for the resolved request.

See [the implementation and acceptance report](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/research/news-chat-priorities-20261008.md) for API details, restart/browser checks and remaining limits.

Verification: streaming snapshot result matches persisted trace; invalid snapshot terminates its storage stage; provider warnings terminate discovery as a warning; context isolation and cancellation are covered by backend tests. Frontend tests cover fragmented UTF-8 SSE, server errors, unchanged request options and operation completion. Public-domain checks confirmed progress arriving before the result through Cloudflare. Desktop and mobile views were inspected with real News queries.
