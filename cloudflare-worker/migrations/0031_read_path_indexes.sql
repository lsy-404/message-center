CREATE INDEX IF NOT EXISTS idx_group_text_backups_connector_received
  ON group_text_backups(connector_id, received_at);
DROP INDEX IF EXISTS idx_group_text_backups_received;
CREATE INDEX IF NOT EXISTS idx_messages_inbound_immediate
  ON messages(conversation_id, mail_read)
  WHERE direction = 'inbound' AND queue_class = 'immediate';
CREATE INDEX IF NOT EXISTS idx_messages_conversation_sender
  ON messages(conversation_id, direction, sender_name, occurred_at);
CREATE INDEX IF NOT EXISTS idx_commands_message ON commands(message_id);
