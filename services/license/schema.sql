BEGIN;

CREATE SCHEMA IF NOT EXISTS screator_license;
REVOKE ALL ON SCHEMA screator_license FROM PUBLIC;

CREATE TABLE IF NOT EXISTS screator_license.codes (
    id uuid PRIMARY KEY,
    code_hash char(64) UNIQUE NOT NULL,
    reference text UNIQUE NOT NULL,
    redeem_before timestamptz NOT NULL,
    duration_days integer NOT NULL CHECK (duration_days BETWEEN 1 AND 3650),
    device_hash char(64),
    expires_at timestamptz,
    revoked_at timestamptz,
    CHECK ((device_hash IS NULL) = (expires_at IS NULL))
);

REVOKE ALL ON ALL TABLES IN SCHEMA screator_license FROM PUBLIC;
COMMIT;
