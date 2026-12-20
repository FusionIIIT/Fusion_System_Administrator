-- Data-change audit for Fusion's ERP database: every insert, update, delete and
-- truncate on every table not excluded, by any client (the Fusion website, the
-- System Admin, manage.py commands, psql ...), with the values that changed.
--
-- Safe to run more than once: tables are created only if missing, seed rows
-- are added only if missing, functions are replaced. Attaching the trigger to
-- each table is done by `manage.py audit_install` (api/services/audit.py),
-- which runs this file first.
--
-- The website says who is acting through per-connection settings, read here
-- with current_setting(name, true): fusion.actor, fusion.role,
-- fusion.role_verified ('true'/'false'/''), fusion.request_id.
--
-- Rows land in fusion_audit_staging; the System Admin's log collector copies
-- them into its own database (hash-chained) and deletes them here.
--
-- Recording never blocks a write: any failure is a WARNING and the write goes on.

CREATE TABLE IF NOT EXISTS fusion_audit_staging (
    id            bigserial PRIMARY KEY,
    at            timestamptz NOT NULL,
    tbl           text        NOT NULL,
    op            char(1)     NOT NULL,              -- I, U, D or T (truncate)
    pk            text,
    changes       jsonb       NOT NULL,              -- {column: [old, new]}
    actor         text,
    role          text,
    role_verified boolean,
    request_id    text,
    app           text        NOT NULL DEFAULT '',   -- application_name
    db_user       text        NOT NULL DEFAULT '',   -- session_user
    client_addr   text,
    txid          bigint      NOT NULL
);

-- Sensitive columns, by exact name. tbl '*' means every table.
--   secret: only "***" is kept;  last4: last 4 characters + SHA-256;
--   blob:   {"changed", "bytes", "sha256"}, never the content.
CREATE TABLE IF NOT EXISTS fusion_audit_mask (
    tbl  text NOT NULL,
    col  text NOT NULL,
    mode text NOT NULL CHECK (mode IN ('secret', 'last4', 'blob')),
    PRIMARY KEY (tbl, col)
);

-- Tables never audited, as LIKE patterns.
CREATE TABLE IF NOT EXISTS fusion_audit_exclude (
    pattern text PRIMARY KEY
);

-- Names checked against Fusion's models (2026-12-16); a new sensitive column needs a row here.
INSERT INTO fusion_audit_mask (tbl, col, mode) VALUES
    ('auth_user', 'password', 'secret'),
    ('*', 'aadhar_number', 'last4'),
    ('*', 'passport_number', 'last4'),
    ('*', 'bank_account_no', 'last4'),
    ('*', 'ifsc_code', 'last4'),
    -- academic_procedures: examiner bank details, assistantship claims
    ('*', 'account_no', 'last4'),
    ('*', 'bank_account', 'last4'),
    ('*', 'pan_no', 'last4'),
    ('*', 'iban_no', 'last4'),
    -- globals password reset
    ('*', 'otp_hash', 'secret'),
    ('*', 'reset_token_hash', 'secret'),
    -- review-invitation accept links and unguessable upload names
    ('*', 'token', 'secret'),
    ('*', 'file_token', 'secret'),
    -- django-allauth
    ('*', 'token_secret', 'secret'),
    ('socialaccount_socialapp', 'secret', 'secret'),
    ('account_emailconfirmation', 'key', 'secret')
ON CONFLICT DO NOTHING;

INSERT INTO fusion_audit_exclude (pattern) VALUES
    ('django_session'),
    ('authtoken_token'),
    ('django_migrations'),
    ('django_admin_log'),
    ('notifications_%'),
    ('sysadmin_role_history'),
    ('fusion_audit_%'),
    ('apscheduler_%'),
    ('celery_%'),
    ('django_celery_%'),
    -- course feedback is anonymous: no record may tie answers (or a student's
    -- saved draft) to the student
    ('academic_procedures_feedbackresponse'),
    ('academic_procedures_feedbackdraft')
ON CONFLICT DO NOTHING;

-- One value as it is stored in the audit. p_mode is the column's mask, or NULL.
CREATE OR REPLACE FUNCTION fusion_audit_value(p_mode text, v jsonb) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE
SET search_path = public, pg_temp
AS $$
DECLARE
    s text;
BEGIN
    IF v IS NULL OR v = 'null'::jsonb THEN
        RETURN v;
    END IF;
    s := CASE WHEN jsonb_typeof(v) = 'string' THEN v #>> '{}' ELSE v::text END;
    IF p_mode = 'secret' THEN
        RETURN '"***"'::jsonb;
    ELSIF p_mode = 'last4' THEN
        RETURN jsonb_build_object('last4', right(s, 4),
                                  'sha256', encode(sha256(convert_to(s, 'UTF8')), 'hex'));
    ELSIF p_mode = 'blob' THEN
        -- to_jsonb(bytea) is the hex form '\x6162...'.
        RETURN jsonb_build_object('changed', true,
                                  'bytes', (length(s) - 2) / 2,
                                  'sha256', encode(sha256(decode(substr(s, 3), 'hex')), 'hex'));
    ELSIF octet_length(s) > 4096 THEN
        RETURN jsonb_build_object('truncated', true,
                                  'bytes', octet_length(s),
                                  'sha256', encode(sha256(convert_to(s, 'UTF8')), 'hex'));
    END IF;
    RETURN v;
END;
$$;

CREATE OR REPLACE FUNCTION fusion_audit_fn() RETURNS trigger
LANGUAGE plpgsql
-- Runs with the installer's rights, so a write by any database user is
-- recorded instead of refused for lack of rights on the staging table.
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    o       jsonb;
    n       jsonb;
    k       text;
    masks   jsonb;
    changes jsonb := '{}'::jsonb;
    rv      text;
    pkv     text;
    i       integer;
BEGIN
    BEGIN
        IF TG_OP <> 'INSERT' THEN o := to_jsonb(OLD); END IF;
        IF TG_OP <> 'DELETE' THEN n := to_jsonb(NEW); END IF;
        -- '*' rows first, so a table's own mask wins over the general one.
        SELECT coalesce(jsonb_object_agg(col, mode ORDER BY (tbl = '*') DESC), '{}'::jsonb)
          INTO masks
          FROM fusion_audit_mask
         WHERE tbl IN (TG_TABLE_NAME, '*');
        FOR k IN SELECT jsonb_object_keys(coalesce(o, '{}'::jsonb) || coalesce(n, '{}'::jsonb)) LOOP
            IF coalesce(o -> k, 'null'::jsonb) IS DISTINCT FROM coalesce(n -> k, 'null'::jsonb) THEN
                changes := changes || jsonb_build_object(k, jsonb_build_array(
                    fusion_audit_value(masks ->> k, o -> k),
                    fusion_audit_value(masks ->> k, n -> k)));
            END IF;
        END LOOP;
        IF changes = '{}'::jsonb THEN
            RETURN NULL;
        END IF;
        -- Fusion stamps last_login on every login: not a data change.
        IF TG_TABLE_NAME = 'auth_user' AND TG_OP = 'UPDATE'
           AND changes ?& ARRAY['last_login'] AND (SELECT count(*) FROM jsonb_object_keys(changes)) = 1 THEN
            RETURN NULL;
        END IF;
        rv := current_setting('fusion.role_verified', true);
        -- The trigger's arguments are the table's primary-key columns (see attach_all);
        -- a composite key is joined with commas.
        IF TG_NARGS = 0 THEN
            pkv := coalesce(n ->> 'id', o ->> 'id');
        ELSE
            FOR i IN 0 .. TG_NARGS - 1 LOOP
                pkv := concat_ws(',', pkv, coalesce(n ->> TG_ARGV[i], o ->> TG_ARGV[i], ''));
            END LOOP;
        END IF;
        INSERT INTO fusion_audit_staging
            (at, tbl, op, pk, changes, actor, role, role_verified, request_id,
             app, db_user, client_addr, txid)
        VALUES (
            clock_timestamp(), TG_TABLE_NAME, left(TG_OP, 1),
            left(pkv, 64), changes,
            NULLIF(current_setting('fusion.actor', true), ''),
            NULLIF(current_setting('fusion.role', true), ''),
            CASE rv WHEN 'true' THEN true WHEN 'false' THEN false END,
            NULLIF(current_setting('fusion.request_id', true), ''),
            coalesce(current_setting('application_name', true), ''),
            session_user,
            host(inet_client_addr()),
            txid_current());
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'audit not recorded on %: %', TG_TABLE_NAME, SQLERRM;
    END;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION fusion_audit_truncate_fn() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    rv text;
BEGIN
    BEGIN
        rv := current_setting('fusion.role_verified', true);
        INSERT INTO fusion_audit_staging
            (at, tbl, op, pk, changes, actor, role, role_verified, request_id,
             app, db_user, client_addr, txid)
        VALUES (
            clock_timestamp(), TG_TABLE_NAME, 'T', NULL, '{}'::jsonb,
            NULLIF(current_setting('fusion.actor', true), ''),
            NULLIF(current_setting('fusion.role', true), ''),
            CASE rv WHEN 'true' THEN true WHEN 'false' THEN false END,
            NULLIF(current_setting('fusion.request_id', true), ''),
            coalesce(current_setting('application_name', true), ''),
            session_user,
            host(inet_client_addr()),
            txid_current());
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'audit not recorded (truncate of %): %', TG_TABLE_NAME, SQLERRM;
    END;
    RETURN NULL;
END;
$$;

-- Only the trigger writes audit rows: no other user may call these functions
-- or attach them to a table of their own. Re-applied on every install,
-- because pg_restore --no-privileges drops grants.
REVOKE ALL ON FUNCTION fusion_audit_value(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION fusion_audit_fn() FROM PUBLIC;
REVOKE ALL ON FUNCTION fusion_audit_truncate_fn() FROM PUBLIC;
