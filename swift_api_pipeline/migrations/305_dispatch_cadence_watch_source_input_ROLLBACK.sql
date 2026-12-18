-- ROLLBACK for 305: the job sends {"ref":"main"} again (no inputs). Active flag unchanged.
-- After this, the watcher's trigger check sees no "(pg_cron)" runs and breaches after 45 min:
-- also revert the watcher (CHECK_TITLE_MARKERS) or expect that alert.
select cron.alter_job(j.jobid, command := replace(j.command,
         $q$'{"ref":"main","inputs":{"source":"pg_cron"}}'::jsonb$q$,
         $q$'{"ref":"main"}'::jsonb$q$))
from cron.job j
where j.jobname = 'dispatch-cadence-watch';
