-- =============================================================================
-- 302_dispatch_cadence_watch_cron.sql
-- A reliable clock for the dispatch cadence watcher: every 15 minutes pg_cron starts
-- .github/workflows/dispatch-cadence-watch.yml through the GitHub API (net.http_post, pg_net).
--
-- WHY: the workflow has a 15-minute GitHub schedule, but GitHub ran it only 1 to 4 times a day
--   (2026-11-25 to 2026-12-14, gaps up to ~16 h), so a stopped dispatch could go unnoticed for
--   most of a day. The GitHub schedule stays as the backstop.
--
-- SHARED TOKEN (decided 2026-12-14): it uses the same GitHub PAT as the Apps Script dispatch
--   triggers, the one the watcher watches. If that PAT is revoked or replaced, the pipelines and
--   this job stop together, and only the GitHub-scheduled runs (1 to 4 a day) are left to alert,
--   so that alert can be hours late. The job sends workflow_dispatch, which the watcher does not
--   count as a repository_dispatch heartbeat.
--
-- THE SECRET (never in git): that PAT, stored in Vault (Supabase dashboard > Vault) as
--   github_cadence_watch_token. It must be allowed to start workflows on local-pipeline (classic:
--   repo scope; fine-grained: Actions: Read and write). With no such secret the job selects no row
--   and sends nothing. When the PAT is replaced, update this copy too.
--
-- STATUS: APPLIED 2026-12-14 ~03:15 AM ET via Supabase MCP apply_migration, INACTIVE until the
--   secret is in Vault. Activation evidence goes in the PR.
--
-- DO NOT RE-RUN AFTER ACTIVATION: this file sets the job back to inactive.
--
-- ACTIVATE (after the secret is in Vault):
--   select cron.alter_job((select jobid from cron.job where jobname = 'dispatch-cadence-watch'),
--                         active := true);
-- VERIFY: net._http_response status_code 204, then a workflow_dispatch run of
--   "Watch: Dispatch Cadence" in GitHub Actions. 401/403 = token wrong, expired or missing permission.
--
-- ROLLBACK
--   select cron.unschedule('dispatch-cadence-watch');
--   then delete the Vault secret. Do NOT revoke the PAT: the Apps Script triggers use it.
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
