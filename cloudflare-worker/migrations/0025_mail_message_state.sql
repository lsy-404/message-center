ALTER TABLE messages ADD COLUMN mail_read INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN mail_starred INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN mail_box TEXT;
CREATE INDEX IF NOT EXISTS idx_messages_mail_box ON messages(mail_box) WHERE mail_box IS NOT NULL;

UPDATE messages SET mail_read = 1
WHERE direction = 'inbound' AND queue_class = 'immediate'
  AND connector_id IN (SELECT id FROM connector_instances WHERE kind = 'email')
  AND (
    SELECT COUNT(*) FROM messages n
    WHERE n.conversation_id = messages.conversation_id AND n.direction = 'inbound' AND n.queue_class = 'immediate'
      AND (n.created_at > messages.created_at OR (n.created_at = messages.created_at AND n.id > messages.id))
  ) >= (
    SELECT CASE WHEN c.unread_count < c.read_baseline THEN c.unread_count ELSE c.unread_count - c.read_baseline END
    FROM conversations c WHERE c.id = messages.conversation_id
  );
