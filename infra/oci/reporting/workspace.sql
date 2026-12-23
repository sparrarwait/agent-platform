-- The reporting app's place in APEX, and the one person who may sign in to it (decision B124).
-- scripts/reporting-db.sh app fills in the password and runs this as ADMIN after app.sql, and
-- before the app itself. Safe to run again: with no password, the sign-in stays as it is.
DECLARE
  c_password CONSTANT VARCHAR2(400) := '__APP_PASSWORD__';
  l_id NUMBER := APEX_UTIL.FIND_SECURITY_GROUP_ID('REPORTING');
BEGIN
  IF NVL(l_id, 0) = 0 THEN
    APEX_INSTANCE_ADMIN.ADD_WORKSPACE(p_workspace => 'REPORTING', p_primary_schema => 'REPORTING_APP');
    l_id := APEX_UTIL.FIND_SECURITY_GROUP_ID('REPORTING');
  END IF;
  -- An error below, on the first run, leaves the workspace half made: the app installs, but
  -- every page is "not found". This finishes it, and changes nothing when it is already in use.
  APEX_INSTANCE_ADMIN.ENABLE_WORKSPACE(p_workspace => 'REPORTING');
  APEX_UTIL.SET_SECURITY_GROUP_ID(l_id);
  IF c_password IS NOT NULL THEN
    IF APEX_UTIL.GET_USER_ID('READER') IS NOT NULL THEN
      APEX_UTIL.REMOVE_USER(p_user_name => 'READER');
    END IF;
    -- A reader, not a developer: no privileges in the builder, so the app only changes by import.
    APEX_UTIL.CREATE_USER(p_user_name => 'READER', p_web_password => c_password,
                          p_change_password_on_first_use => 'N');
  ELSIF APEX_UTIL.GET_USER_ID('READER') IS NULL THEN
    RAISE_APPLICATION_ERROR(-20021, 'nobody can sign in to the app yet, so it needs a password');
  END IF;
  COMMIT;
END;
/
