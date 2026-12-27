-- Apply after alembic upgrade head. Named schedules can be reapplied.
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_cron WITH SCHEMA pg_catalog;
SELECT cron.schedule('tomato-dispatch', '1 second',
    'SELECT tomato_worker.dispatch_batch(64)');
SELECT cron.schedule('tomato-cron-cleanup', '17 * * * *', $cleanup$
    DELETE FROM cron.job_run_details
    WHERE jobid IN (SELECT jobid FROM cron.job
                    WHERE jobname IN ('tomato-dispatch', 'tomato-cron-cleanup'))
      AND end_time < now() - interval '2 hours'
$cleanup$);
COMMIT;
