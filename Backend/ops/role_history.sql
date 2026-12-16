-- Role history for Fusion: every role given or taken away on
-- globals_holdsdesignation, by any client (System Admin, the Fusion app,
-- Fusion's Django admin, psql ...), recorded by a trigger.
--
-- Safe to run more than once: the table and indexes are created only if
-- missing, the functions are replaced, the trigger is created only if
-- missing (re-enabled if disabled), and the initial load runs only while the
-- history table is empty.
--
-- Run it as the database user the System Admin connects as: that user then owns
-- the history table (the app reads and merges it) and the logging function.
--
-- The System Admin tags its own changes: its connection sets
-- application_name = 'fusion_sysadmin', and each change runs inside a
-- transaction that sets fusion.actor to the operator's username.

CREATE TABLE IF NOT EXISTS sysadmin_role_history (
    id               bigserial PRIMARY KEY,
    action           varchar(10)  NOT NULL,          -- 'assigned' or 'removed'
    user_id          bigint,
    username         varchar(150),
    designation_id   bigint,
    designation      varchar(50),
    working_id       bigint,
    working_username varchar(150),
    changed_at       timestamptz  NOT NULL,          -- when the change happened
    recorded_at      timestamptz  NOT NULL DEFAULT now(),
    actor            varchar(150),                   -- System Admin operator, if known
    app              varchar(64)  NOT NULL DEFAULT '',
    db_user          varchar(64)  NOT NULL DEFAULT '',
    note             varchar(255) NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS sysadmin_role_history_holder_idx
    ON sysadmin_role_history (user_id, designation_id, changed_at);
CREATE INDEX IF NOT EXISTS sysadmin_role_history_changed_idx
    ON sysadmin_role_history (changed_at);

CREATE OR REPLACE FUNCTION sysadmin_role_history_log(
    p_action text, p_user_id bigint, p_designation_id bigint, p_working_id bigint
) RETURNS void
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
    -- Logging must never block a role change: lookups that find nothing store
    -- NULL, and any other failure (history table missing, ...) is a warning.
    INSERT INTO sysadmin_role_history
        (action, user_id, username, designation_id, designation,
         working_id, working_username, changed_at, recorded_at,
         actor, app, db_user, note)
    VALUES (
        p_action,
        p_user_id,
        (SELECT username FROM auth_user WHERE id = p_user_id),
        p_designation_id,
        (SELECT name FROM globals_designation WHERE id = p_designation_id),
        p_working_id,
        (SELECT username FROM auth_user WHERE id = p_working_id),
        clock_timestamp(),           -- the moment of this change, not its transaction's start
        clock_timestamp(),
        left(NULLIF(current_setting('fusion.actor', true), ''), 150),
        left(coalesce(current_setting('application_name', true), ''), 64),
        left(session_user, 64),      -- the login; current_user is the trigger's owner here
        ''
    );
EXCEPTION WHEN OTHERS THEN
    RAISE WARNING 'role history not logged (% of designation % for user %): %',
        p_action, p_designation_id, p_user_id, SQLERRM;
END;
$$;

CREATE OR REPLACE FUNCTION sysadmin_role_history_fn() RETURNS trigger
LANGUAGE plpgsql
-- Runs with the installer's rights, so a role change by any database user is
-- logged instead of refused for lack of rights on the history table.
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    -- Only ever log the role table, even if someone attaches this function elsewhere.
    IF TG_RELID <> 'globals_holdsdesignation'::regclass THEN
        RETURN NULL;
    END IF;
    IF TG_OP = 'INSERT' THEN
        PERFORM sysadmin_role_history_log('assigned', NEW.user_id, NEW.designation_id, NEW.working_id);
    ELSIF TG_OP = 'DELETE' THEN
        PERFORM sysadmin_role_history_log('removed', OLD.user_id, OLD.designation_id, OLD.working_id);
    ELSIF (OLD.user_id, OLD.designation_id, OLD.working_id)
          IS DISTINCT FROM (NEW.user_id, NEW.designation_id, NEW.working_id) THEN
        -- held_at-only re-saves (Fusion's admin) are not role changes.
        PERFORM sysadmin_role_history_log('removed', OLD.user_id, OLD.designation_id, OLD.working_id);
        PERFORM sysadmin_role_history_log('assigned', NEW.user_id, NEW.designation_id, NEW.working_id);
    END IF;
    RETURN NULL;
END;
$$;

-- Only the trigger writes history: no other user may call the helper, or attach
-- the trigger function to a table of their own (CREATE TRIGGER needs EXECUTE;
-- firing the trigger does not). Re-applied on every install, because
-- pg_restore --no-privileges drops grants.
REVOKE ALL ON FUNCTION sysadmin_role_history_log(text, bigint, bigint, bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION sysadmin_role_history_fn() FROM PUBLIC;

-- Create the trigger only if it is missing. Dropping and recreating it would
-- lock globals_holdsdesignation against reads until this transaction ends.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger
                   WHERE tgname = 'sysadmin_role_history_trg'
                     AND tgrelid = 'globals_holdsdesignation'::regclass) THEN
        CREATE TRIGGER sysadmin_role_history_trg
            AFTER INSERT OR UPDATE OR DELETE ON globals_holdsdesignation
            FOR EACH ROW EXECUTE PROCEDURE sysadmin_role_history_fn();  -- PROCEDURE: works on Postgres < 11 too
    ELSIF EXISTS (SELECT 1 FROM pg_trigger
                  WHERE tgname = 'sysadmin_role_history_trg'
                    AND tgrelid = 'globals_holdsdesignation'::regclass AND tgenabled = 'D') THEN
        ALTER TABLE globals_holdsdesignation ENABLE TRIGGER sysadmin_role_history_trg;
    END IF;
END;
$$;

-- Initial load: everyone's current roles, once. held_at is when the row was
-- last saved, so the page shows these as "on or before" that time.
-- Roles given by SQL with no held_at are dated at the install itself.
-- Skipped when fusion.skip_initial_load is 'on': the System Admin sets it
-- after a restore, when it is about to put the saved history back.
INSERT INTO sysadmin_role_history
    (action, user_id, username, designation_id, designation,
     working_id, working_username, changed_at, recorded_at,
     actor, app, db_user, note)
SELECT 'assigned', h.user_id, u.username, h.designation_id, d.name,
       h.working_id, w.username, coalesce(h.held_at, now()), now(),  -- no held_at: "on or before" now
       NULL, 'initial load', left(session_user, 64), 'initial load'
FROM globals_holdsdesignation h
LEFT JOIN auth_user u ON u.id = h.user_id
LEFT JOIN auth_user w ON w.id = h.working_id
LEFT JOIN globals_designation d ON d.id = h.designation_id
WHERE NOT EXISTS (SELECT 1 FROM sysadmin_role_history)
  AND current_setting('fusion.skip_initial_load', true) IS DISTINCT FROM 'on';
