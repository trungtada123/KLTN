# ADR 0005: Financial report Q&A web pilot

Status: proposed for the internal demo worktree.

Use an explicit report mode in the existing web chat. The KLTN API calls the pinned
research bundle through its standard-library Python client and a persistent
Python 3.11 child. No additional HTTP listener, backend scientific dependencies,
or changes to market, news, Telegram, or SSC routes are needed. KLTN and the child
must share an operating system and see the same bundle paths. The tested demo
profile uses WSL for both and Vite for the web proxy.

The default is disabled. Enabling exposes a catalog of registered demo reports.
The worker starts on a report question, or in the background when the separate
demo prewarm flag is enabled. Warmup does not generate an answer, but starts the
worker session's budget clock. One worker call sequence can
run at a time. There is no implicit retry after transport errors. The application
uses a single API process for this pilot and keeps at most 256 turn mappings in
memory for up to 90 minutes; restart discards them. This is not a durable history
or account authentication feature.
Only enable it on the local loopback demo profile, without the usual public
tunnel. A conversation key scopes a turn; it does not authorize access to
the application or prevent an arbitrary caller from starting their own turn.

Use the existing random browser conversation capability to scope each report
turn, continuation, clarification, PDF and source image. Worker sessions and
drafts stay server-side. Evidence must refer to a citation saved for that turn
and to the registered PDF identity. No public traces or URLs containing keys.
Answers remain drafts requiring human review. See the financial-report QA JSON
schema in `contracts/json-schema` for the private web contract.

Rollback: disable the feature and restart the isolated host. Never add an SSC
download directly to the ready catalog; onboarding a new PDF is a separate
milestone after verifying the answer, source access, and worker-off behavior.

## CafeF onboarding and chat integration

Run Prefect 3 in a separate WSL environment to schedule and observe the CafeF
ETL pilot. The same Python commands can run manually. The API and report worker
have no runtime dependency on Prefect. A run downloads and verifies the PDF,
builds the catalog and its exact-cell index, then verifies that pair on an
isolated web instance. The pilot updates its last verified release only after
the web checks pass. See the [ETL plan](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/planning/ke_hoach_etl_bctc_cafef.md).

In unified chat, the AI planner identifies the report request and its scope.
Search uses the registered PDF, and numeric claims use verified source cells.
Related PDF excerpts can accompany a partial answer as references. See the
[financial Q&A plan](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/planning/ke_hoach_sua_hoi_dap_bctc.md).
