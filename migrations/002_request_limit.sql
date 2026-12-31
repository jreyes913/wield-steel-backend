-- Run once, before deploying the code that uses it. One statement per transaction.
-- Replaces rate_limit, whose athlete_id column holds a coach id. Nothing is copied: a row
-- only matters for 60 minutes. Drop rate_limit in a later release.
CREATE TABLE IF NOT EXISTS workout.request_limit (
  id uuid DEFAULT gen_random_uuid() NOT NULL,
  coach_id bigint NOT NULL,
  action text NOT NULL,
  created_at timestamp with time zone DEFAULT now() NOT NULL,
  PRIMARY KEY (id)
);
CREATE INDEX ASYNC IF NOT EXISTS request_limit_lookup ON workout.request_limit (coach_id, action, created_at);
