# Worker go-live checklist (from wiring audit, 2026-11-30)

Purpose: take the deployed worker from sample mode to real mode in one sitting, so WP20 to WP24 run on the real pilot workspace with state that survives restarts. Work through in order. Nothing here is done until its proof line is observed.

## Before the sitting (Ibrahim present)
- Ibrahim present for any Railway sign-in (his takeover pattern: my own browser, he signs in, hands back).
- Ibrahim's choices ready: his 6-digit PIN (entered by him, never written in chat or in this doc), pilot call settings (morning call time, quiet hours if different from 21:00-07:00, urgent limit if different from 3/day, wake-up call yes or no).

## Steps
1. Railway, project My Work Pal (live), worker service: attach a volume and note its mount path.
   Proof: volume listed on the service with the mount path.
2. Set worker env:
   - MWP_WORKSPACE_DIR = the volume mount path (WP22 VoiceBridge.open real mode gate).
   - MWP_OWNER_PHONE = Ibrahim's real mobile in E.164 (entered in the Railway UI, not stored in this repo).
   - MWP_OWNER_PIN_HASH = hash of the PIN Ibrahim sets (generated in the sitting, value never recorded).
   - MWP_GOOGLE_OAUTH_CLIENT_ID / MWP_GOOGLE_OAUTH_CLIENT_SECRET (the name the code reads; WP84 fixed this line) = the surviving Google secret (audit item: settle EKFk vs KH2b against the hub connections first, or set from the known-good client).
   - RECALL_API_KEY / RECALL_API_BASE_URL = the Recall meeting-bot key and its region endpoint (WP42 env fallback, for workspaces whose connections.yaml cannot be edited from outside; a connections.meeting_bot section, when present, wins field by field). The pilot's Recall workspace is US West (Oregon), so RECALL_API_BASE_URL = https://us-west-2.recall.ai.
   Proof: env list shows all five names set (values not printed anywhere).
3. Seed the volume workspace from the pilot folder (~/.myworkpal/jobos): connections.yaml, company.yaml, google-token.json, state.db, so the real queue (incl. the held item 9b3cee08) and history carry over.
   Proof: files present on the volume listing; state.db opens and pending_actions shows the held row.
4. Deploy the worker from branch railway-worker at HEAD (manual deploy; auto-deploy stays off).
   Proof: deployment READY and its commit matches railway-worker HEAD.
5. Verify real mode from the worker logs: VoiceBridge opened the real workspace (not sample), SchedulerDriver started (it returns None unless MWP_OWNER_PHONE is set and outbound is provisioned).
   Proof: log lines captured in the sitting notes.
6. Restart the service once and confirm state survives (queue and settings still read from the volume).
   Proof: post-restart log read of the same held queue item.

## Immediately after (same sitting if time allows)
- Close the held approval loop end to end (audit item 3): Ibrahim's yes or no on the Tsenta item, executed through the real queue, read-back verified. This is the first action ever to reach executed; record it.
- Telnyx upgrade in the same presence window (separate checklist in chat history): verification path Onfido or LinkedIn retry with the real account, then phone verification and payment method, then the live retest call.

## Not in this sitting
- Hub path decision (audit item 5) and the rest of the 14-item spine follow after go-live is proven.
