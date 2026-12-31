-- Run once, before deploying the code that changes weight units. One statement per transaction.
CREATE TABLE IF NOT EXISTS workout.unit_conversion (
  coach_id bigint NOT NULL,
  to_unit text NOT NULL,
  step text NOT NULL,
  last_id bigint NOT NULL,
  started_at timestamp with time zone DEFAULT now() NOT NULL,
  PRIMARY KEY (coach_id)
);
