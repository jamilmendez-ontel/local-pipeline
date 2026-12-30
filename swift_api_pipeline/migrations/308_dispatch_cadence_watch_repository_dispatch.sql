-- =============================================================================
-- 308_dispatch_cadence_watch_repository_dispatch.sql
-- The pg_cron job dispatch-cadence-watch (migration 302) starts the watcher with
-- repository_dispatch instead of workflow_dispatch.
--
-- WHY: the PAT in Vault may send repository_dispatch (Contents: write; tested 2026-12-30, HTTP 204)
--   but not workflow_dispatch (Actions: write; HTTP 403 on 2026-12-15 and 12-30). Every Apps Script
--   trigger already uses repository_dispatch, so the token needs no new permission.
--   client_payload.source = pg_cron puts "(pg_cron)" in the run title. The watcher's trigger check
--   counts only those runs, so a manual run cannot hide a dead trigger.
--
-- ORDER: apply, activate, then merge #145. Before the merge nothing listens for this event: GitHub
--   answers 204 and starts no run. After it, the next :07/:22/:37/:52 tick starts the first one.
--
-- Changes only the command; the job's active flag stays as it is.
-- STATUS: NOT APPLIED.
--
-- ACTIVATE:
--   select cron.alter_job((select jobid from cron.job where jobname = 'dispatch-cadence-watch'),
--                         active := true);
-- VERIFY: net._http_response shows 204 at the tick; after the merge a run titled
--   "Watch: Dispatch Cadence (pg_cron)" in GitHub Actions.
-- ROLLBACK: 308_dispatch_cadence_watch_repository_dispatch_ROLLBACK.sql
-- =============================================================================

do $$
begin
  if not exists (select 1 from cron.job where jobname = 'dispatch-cadence-watch') then
    raise exception '308: cron job dispatch-cadence-watch not found (apply 302 first)';
  end if;
end $$;

select cron.alter_job((select jobid from cron.job where jobname = 'dispatch-cadence-watch'), command :=
  $cmd$
  select net.http_post(
    url := 'https://api.github.com/repos/jamilmendez-ontel/local-pipeline/dispatches',
    body := '{"event_type":"dispatch-cadence-watch","client_payload":{"source":"pg_cron"}}'::jsonb,
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'Accept', 'application/vnd.github+json',
      'X-GitHub-Api-Version', '2022-11-28',
      'User-Agent', 'ontel-dispatch-cadence-watch',
      'Authorization', 'Bearer ' || s.decrypted_secret
    ),
    timeout_milliseconds := 15000
  )
  from vault.decrypted_secrets s
  where s.name = 'github_cadence_watch_token'
  $cmd$
);
