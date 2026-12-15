-- =============================================================================
-- 305_dispatch_cadence_watch_source_input.sql
-- The pg_cron job dispatch-cadence-watch (migration 302) sends inputs.source = pg_cron with its
-- workflow_dispatch, so the run title ends in "(pg_cron)". The watcher's "Watcher trigger
-- (pg_cron)" check counts only those runs: a manual run (dry run, threshold_min=0) can no longer
-- hide a dead trigger for 45 minutes (Sheena's review of local-pipeline #145).
--
-- ORDER: apply right AFTER #145 merges. GitHub rejects (422 "Unexpected inputs") a dispatch whose
--   input the workflow on main does not declare, so before the merge this body would make every
--   call fail. Between the merge and this migration the job's runs are titled "(manual)" and do
--   not count: apply within minutes, the check allows 45.
--
-- Keeps the job's active flag as it is (alter_job changes only the command).
--
-- STATUS: NOT APPLIED.
--
-- VERIFY: the next :07/:22/:37/:52 run of "Watch: Dispatch Cadence" is titled
--   "Watch: Dispatch Cadence (pg_cron)" and net._http_response shows 204 (422 = main does not
--   have the source input yet: run the ROLLBACK).
-- ROLLBACK: 305_dispatch_cadence_watch_source_input_ROLLBACK.sql
-- =============================================================================

select cron.alter_job(j.jobid, command := replace(j.command,
         $q$'{"ref":"main"}'::jsonb$q$,
         $q$'{"ref":"main","inputs":{"source":"pg_cron"}}'::jsonb$q$))
from cron.job j
where j.jobname = 'dispatch-cadence-watch'
  and position('"source"' in j.command) = 0;

do $$
begin
  if not exists (select 1 from cron.job
                 where jobname = 'dispatch-cadence-watch'
                   and position('"inputs":{"source":"pg_cron"}' in command) > 0) then
    raise exception '305: dispatch-cadence-watch does not send source=pg_cron';
  end if;
end $$;
