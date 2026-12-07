ALTER TABLE messages ADD COLUMN merge_key TEXT;
CREATE INDEX IF NOT EXISTS idx_messages_merge_key ON messages(merge_key) WHERE merge_key IS NOT NULL;

UPDATE messages SET merge_key = (
  SELECT CASE WHEN at > 0 THEN '<' || substr(core, 1, at - 1) || lower(substr(core, at)) || '>' ELSE '<' || core || '>' END
  FROM (
    SELECT core, instr(core, '@') AS at FROM (
      SELECT trim(
        coalesce(
          nullif(json_extract(messages.metadata_json, '$.email.messageId'), ''),
          CASE WHEN messages.connector_id = 'email-routing' AND instr(messages.external_id, '|') > 0
            THEN substr(messages.external_id, instr(messages.external_id, '|') + 1) END,
          ''
        ), ' <>' || char(9, 10, 13)) AS core
    )
  )
  WHERE core <> ''
)
WHERE direction = 'inbound' AND connector_id IN (SELECT id FROM connector_instances WHERE kind = 'email');

ALTER TABLE mail_accounts ADD COLUMN send_aliases TEXT NOT NULL DEFAULT '[]';
ALTER TABLE mail_accounts ADD COLUMN identity_after INTEGER NOT NULL DEFAULT 0;
UPDATE mail_accounts SET send_aliases = discovered_aliases WHERE provider = 'gmail';
UPDATE mail_accounts SET discovered_aliases = (
  SELECT json_group_array(value) FROM (
    SELECT DISTINCT value FROM (
      SELECT value FROM json_each(mail_accounts.discovered_aliases)
      UNION ALL SELECT value FROM json_each(mail_accounts.aliases)
    )
  )
);
ALTER TABLE mail_accounts DROP COLUMN aliases;
