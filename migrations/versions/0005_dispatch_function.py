"""Share the same queue consumer between hosted Cron and local workers."""
from alembic import op

revision = "0005_dispatch_function"
down_revision = "0004_dispatch"


def upgrade():
    op.execute("""
        CREATE SCHEMA tomato_worker;
        CREATE FUNCTION tomato_worker.dispatch_batch(batch_size integer) RETURNS integer
        LANGUAGE plpgsql SECURITY INVOKER
        SET search_path = pg_catalog, public, extensions, pg_temp
        AS $function$
        DECLARE
            job record;
            candidate uuid;
            next_due timestamptz;
            processed integer := 0;
        BEGIN
            IF batch_size IS NULL OR batch_size NOT BETWEEN 1 AND 64 THEN
                RAISE EXCEPTION 'batch_size must be between 1 and 64';
            END IF;
            FOR job IN
                SELECT o.id, restaurant.seed_location AS pickup
                FROM orders o JOIN actors restaurant ON restaurant.id = o.restaurant_id
                WHERE o.dispatch_at <= now() AND o.status = 'READY' AND o.rider_id IS NULL
                ORDER BY o.dispatch_at, o.id LIMIT batch_size
                FOR UPDATE OF o SKIP LOCKED
            LOOP
                UPDATE offers SET state = 'closed' WHERE order_id = job.id AND state = 'open';

                SELECT a.id INTO candidate FROM actors a JOIN rider_locations l ON l.rider_id = a.id
                WHERE l.seen_at > clock_timestamp() - interval '60 seconds'
                  AND ST_DWithin(l.position, job.pickup, 5000)
                  AND a.capacity > (
                      SELECT count(*) FROM orders o WHERE o.rider_id = a.id
                          AND o.status IN ('READY', 'PICKED_UP')
                  ) + (
                      SELECT count(*) FROM offers f WHERE f.rider_id = a.id AND f.state = 'open'
                          AND f.expires_at > clock_timestamp()
                  )
                ORDER BY (SELECT max(f.expires_at) FROM offers f
                          WHERE f.order_id = job.id AND f.rider_id = a.id) ASC NULLS FIRST,
                         l.position <-> job.pickup, a.id
                LIMIT 1 FOR UPDATE OF a SKIP LOCKED;

                IF candidate IS NULL THEN
                    next_due := clock_timestamp() + interval '1 second';
                ELSE
                    INSERT INTO offers(order_id, rider_id) VALUES (job.id, candidate)
                        RETURNING expires_at INTO next_due;
                END IF;
                UPDATE orders SET dispatch_at = next_due WHERE id = job.id;
                processed := processed + 1;
            END LOOP;
            RETURN processed;
        END;
        $function$;
        REVOKE ALL ON FUNCTION tomato_worker.dispatch_batch(integer) FROM PUBLIC;
    """)


def downgrade():
    op.execute("DROP FUNCTION tomato_worker.dispatch_batch(integer)")
    op.execute("DROP SCHEMA tomato_worker")
