-- =============================================================================
-- 302_dispatch_cadence_watch_cron.sql
-- A reliable clock for the dispatch cadence watcher: every 15 minutes pg_cron starts
-- .github/workflows/dispatch-cadence-watch.yml through the GitHub API (net.http_post, pg_net).
--
-- WHY: the workflow has a 15-minute GitHub schedule, but GitHub ran it only 1 to 4 times a day
--   (2026-11-25 to 2026-12-14, gaps up to ~16 h), so a stopped dispatch could go unnoticed for
--   most of a day. The GitHub schedule stays as the backstop.
--
-- INDEPENDENCE: it uses its own GitHub token, not the Apps Script PAT the watcher watches. It sends
--   workflow_dispatch, which the watcher does not count as a repository_dispatch heartbeat.
--   If this token expires, the watcher's own "Watcher trigger (pg_cron)" check reports it on the
--   next GitHub-scheduled run.
--
-- THE SECRET (never in git): a fine-grained GitHub token, repository jamilmendez-ontel/local-pipeline
--   only, permission Actions: Read and write. Stored in Vault (Supabase dashboard > Vault) as
--   github_cadence_watch_token. With no such secret the job selects no row and sends nothing.
--
-- STATUS: APPLIED 2026-12-14 ~03:15 AM ET via Supabase MCP apply_migration, INACTIVE until the
--   secret is in Vault. Activation evidence goes in the PR.
--
-- ACTIVATE (after the secret is in Vault):
--   select cron.alter_job((select jobid from cron.job where jobname = 'dispatch-cadence-watch'),
--                         active := true);
-- VERIFY: net._http_response status_code 204, then a workflow_dispatch run of
--   "Watch: Dispatch Cadence" in GitHub Actions. 401/403 = token wrong, expired or missing permission.
--
-- ROLLBACK
--   select cron.unschedule('dispatch-cadence-watch');
--   then delete the Vault secret and revoke the token in GitHub.
-- =============================================================================

select cron.alter_job(cron.schedule(
  'dispatch-cadence-watch',
  '7,22,37,52 * * * *',
  $cmd$
  select net.http_post(
    url := 'https://api.github.com/repos/jamilmendez-ontel/local-pipeline/actions/workflows/dispatch-cadence-watch.yml/dispatches',
    body := '{"ref":"main"}'::jsonb,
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
), active := false);
