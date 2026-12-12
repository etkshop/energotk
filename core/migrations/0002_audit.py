from django.db import migrations

tables = "client thread message invoice document payment allocation reminder uistate job".split()

class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [migrations.RunSQL("""
        CREATE FUNCTION log_action() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          INSERT INTO core_action(entity, object_id, operation, actor_id, created)
          VALUES (TG_TABLE_NAME, COALESCE(NEW.id, OLD.id), TG_OP,
                  NULLIF(current_setting('app.actor', true), '')::bigint, clock_timestamp());
          RETURN NULL;
        END $$;
    """, "DROP FUNCTION log_action()")] + [
        migrations.RunSQL(
            f"CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON core_{table} "
            "FOR EACH ROW EXECUTE FUNCTION log_action()",
            f"DROP TRIGGER audit ON core_{table}",
        ) for table in tables
    ]
