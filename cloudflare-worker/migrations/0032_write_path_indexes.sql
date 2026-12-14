CREATE INDEX IF NOT EXISTS idx_messages_inbound_immediate_observed
  ON messages(conversation_id, (CASE WHEN json_valid(metadata_json)
      AND json_type(metadata_json, '$.observedAt') = 'text'
      AND datetime(json_extract(metadata_json, '$.observedAt')) IS NOT NULL
    THEN json_extract(metadata_json, '$.observedAt')
    ELSE occurred_at END))
  WHERE direction = 'inbound' AND queue_class = 'immediate';
CREATE INDEX IF NOT EXISTS idx_messages_agent_feed
  ON messages(queue_class) WHERE queue_class = 'immediate';
DROP INDEX IF EXISTS idx_messages_queue_class;
CREATE INDEX IF NOT EXISTS idx_messages_filtered
  ON messages(occurred_at) WHERE queue_class = 'filtered';
