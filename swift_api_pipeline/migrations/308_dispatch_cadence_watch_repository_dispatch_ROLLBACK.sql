-- ROLLBACK for 308: the job command from migration 302, switched off.
-- With today's PAT that command gets HTTP 403, so it must not stay active. The watcher then reports
-- "Watcher trigger (pg_cron)" as stopped after 45 min: revert the watcher too, or expect that alert.
select cron.alter_job((select jobid from cron.job where jobname = 'dispatch-cadence-watch'), command :=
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
, active := false);
