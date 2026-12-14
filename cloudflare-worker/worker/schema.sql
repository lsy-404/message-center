CREATE TABLE IF NOT EXISTS connector_instances (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  channel_label TEXT NOT NULL DEFAULT '',
  account_label TEXT NOT NULL,
  display_name TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  mode TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'not_configured',
  capabilities_json TEXT NOT NULL DEFAULT '[]',
  configuration_json TEXT NOT NULL DEFAULT '{}',
  last_seen_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  native_desktop TEXT,
  agent_access TEXT NOT NULL DEFAULT 'read' CHECK(agent_access IN ('none', 'read', 'send')),
  provider_send TEXT NOT NULL DEFAULT 'approval' CHECK(provider_send IN ('deny', 'approval', 'allow')),
  filter_settings_json TEXT NOT NULL DEFAULT '{}',
  activity_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_connector_instances_kind ON connector_instances(kind);
CREATE INDEX IF NOT EXISTS idx_connector_instances_state ON connector_instances(state);

CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY,
  connector_id TEXT NOT NULL,
  external_id TEXT NOT NULL,
  title TEXT NOT NULL,
  avatar_label TEXT NOT NULL DEFAULT '?',
  trust_tier TEXT NOT NULL DEFAULT 'untrusted',
  agent_policy_json TEXT NOT NULL DEFAULT '{}',
  unread_count INTEGER NOT NULL DEFAULT 0,
  read_baseline INTEGER NOT NULL DEFAULT 0,
  last_message_preview TEXT NOT NULL DEFAULT '',
  last_message_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY (connector_id) REFERENCES connector_instances(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_conversations_external ON conversations(connector_id, external_id);
CREATE INDEX IF NOT EXISTS idx_conversations_recent ON conversations(last_message_at);

CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  conversation_id TEXT NOT NULL,
  connector_id TEXT NOT NULL,
  external_id TEXT,
  direction TEXT NOT NULL,
  sender_id TEXT,
  sender_name TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  content_type TEXT NOT NULL DEFAULT 'text',
  delivery_state TEXT NOT NULL DEFAULT 'received',
  queue_class TEXT NOT NULL DEFAULT 'immediate',
  metadata_json TEXT NOT NULL DEFAULT '{}',
  occurred_at TEXT NOT NULL,
  created_by TEXT,
  created_at TEXT NOT NULL,
  merge_key TEXT,
  mail_read INTEGER NOT NULL DEFAULT 0,
  mail_starred INTEGER NOT NULL DEFAULT 0,
  mail_box TEXT,
  FOREIGN KEY (conversation_id) REFERENCES conversations(id),
  FOREIGN KEY (connector_id) REFERENCES connector_instances(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_external ON messages(connector_id, external_id);
CREATE INDEX IF NOT EXISTS idx_messages_conversation_time ON messages(conversation_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_messages_inbound_immediate_observed
  ON messages(conversation_id, (CASE WHEN json_valid(metadata_json)
      AND json_type(metadata_json, '$.observedAt') = 'text'
      AND datetime(json_extract(metadata_json, '$.observedAt')) IS NOT NULL
    THEN json_extract(metadata_json, '$.observedAt')
    ELSE occurred_at END))
  WHERE direction = 'inbound' AND queue_class = 'immediate';
CREATE INDEX IF NOT EXISTS idx_messages_agent_feed
  ON messages(queue_class) WHERE queue_class = 'immediate';
CREATE INDEX IF NOT EXISTS idx_messages_filtered
  ON messages(occurred_at) WHERE queue_class = 'filtered';
CREATE INDEX IF NOT EXISTS idx_messages_merge_key ON messages(merge_key) WHERE merge_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_messages_mail_box ON messages(mail_box) WHERE mail_box IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_messages_inbound_immediate
  ON messages(conversation_id, mail_read)
  WHERE direction = 'inbound' AND queue_class = 'immediate';
CREATE INDEX IF NOT EXISTS idx_messages_conversation_sender
  ON messages(conversation_id, direction, sender_name, occurred_at);
CREATE INDEX IF NOT EXISTS idx_messages_owner_outbound ON messages(occurred_at) WHERE direction = 'outbound';
CREATE INDEX IF NOT EXISTS idx_messages_owner_outbound_conversation ON messages(conversation_id, occurred_at) WHERE direction = 'outbound';

CREATE TABLE IF NOT EXISTS attachments (
  id TEXT PRIMARY KEY,
  message_id TEXT,
  connector_id TEXT,
  external_id TEXT,
  conversation_external_id TEXT,
  owner_user_id TEXT,
  object_key TEXT,
  file_name TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'staged',
  outbound_claim_token TEXT,
  outbound_request_fingerprint TEXT,
  outbound_claimed_at TEXT,
  inbound_cleanup_marked_at TEXT,
  created_at TEXT NOT NULL,
  FOREIGN KEY (message_id) REFERENCES messages(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_attachments_object_key ON attachments(object_key) WHERE object_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_attachments_external ON attachments(connector_id, external_id) WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_attachments_message ON attachments(message_id);
CREATE INDEX IF NOT EXISTS idx_attachments_outbound_claim
  ON attachments(state, outbound_claimed_at)
  WHERE message_id IS NULL;

CREATE TABLE IF NOT EXISTS commands (
  id TEXT PRIMARY KEY,
  connector_id TEXT NOT NULL,
  conversation_id TEXT NOT NULL,
  message_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',
  idempotency_key TEXT NOT NULL,
  lease_token TEXT,
  lease_expires_at TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  result_json TEXT,
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  completed_at TEXT,
  FOREIGN KEY (connector_id) REFERENCES connector_instances(id),
  FOREIGN KEY (conversation_id) REFERENCES conversations(id),
  FOREIGN KEY (message_id) REFERENCES messages(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_commands_idempotency ON commands(idempotency_key);
CREATE INDEX IF NOT EXISTS idx_commands_connector_queue ON commands(connector_id, state, created_at);
CREATE INDEX IF NOT EXISTS idx_commands_message ON commands(message_id);

CREATE TABLE IF NOT EXISTS agent_queue (
  message_id TEXT PRIMARY KEY,
  state TEXT NOT NULL DEFAULT 'pending',
  lease_token TEXT,
  lease_expires_at TEXT,
  leased_by TEXT,
  completed_at TEXT,
  outcome TEXT,
  created_at TEXT NOT NULL,
  FOREIGN KEY (message_id) REFERENCES messages(id)
);
CREATE INDEX IF NOT EXISTS idx_agent_queue_state ON agent_queue(state, created_at);

CREATE TABLE IF NOT EXISTS group_text_backups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  connector_id TEXT NOT NULL,
  conversation_external_id TEXT NOT NULL,
  conversation_title TEXT NOT NULL,
  external_id TEXT NOT NULL,
  sender_id TEXT,
  sender_name TEXT NOT NULL,
  body TEXT NOT NULL,
  placement TEXT NOT NULL DEFAULT 'unknown',
  occurred_at TEXT NOT NULL,
  received_at TEXT NOT NULL,
  FOREIGN KEY (connector_id) REFERENCES connector_instances(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_group_text_backups_external
  ON group_text_backups(connector_id, external_id);
CREATE INDEX IF NOT EXISTS idx_group_text_backups_conversation_time
  ON group_text_backups(connector_id, conversation_external_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_group_text_backups_connector_received
  ON group_text_backups(connector_id, received_at);

CREATE TABLE IF NOT EXISTS conversation_profiles (
  connector_id TEXT NOT NULL,
  conversation_external_id TEXT NOT NULL,
  display_name TEXT NOT NULL,
  channel_label TEXT NOT NULL DEFAULT '',
  conversation_type TEXT NOT NULL DEFAULT 'unknown',
  placement TEXT NOT NULL DEFAULT 'unknown',
  is_pinned INTEGER NOT NULL DEFAULT 0 CHECK(is_pinned IN (0, 1)),
  is_muted INTEGER NOT NULL DEFAULT 0 CHECK(is_muted IN (0, 1)),
  native_last_message_preview TEXT,
  native_last_message_at TEXT,
  native_unread_count INTEGER CHECK(native_unread_count IS NULL OR native_unread_count >= 0),
  native_unread_observed_at TEXT,
  avatar_object_key TEXT,
  avatar_mime_type TEXT,
  avatar_size_bytes INTEGER,
  avatar_sha256 TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (connector_id, conversation_external_id),
  FOREIGN KEY (connector_id) REFERENCES connector_instances(id)
);
CREATE INDEX IF NOT EXISTS idx_conversation_profiles_updated
  ON conversation_profiles(updated_at);
CREATE INDEX IF NOT EXISTS idx_conversation_profiles_native_order
  ON conversation_profiles(connector_id, is_pinned, placement);

CREATE TABLE IF NOT EXISTS sender_avatars (
  connector_id TEXT NOT NULL,
  sender_id TEXT NOT NULL,
  object_key TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  size_bytes INTEGER NOT NULL CHECK(size_bytes > 0 AND size_bytes <= 131072),
  sha256 TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (connector_id, sender_id),
  FOREIGN KEY (connector_id) REFERENCES connector_instances(id)
);
CREATE INDEX IF NOT EXISTS idx_sender_avatars_object_key ON sender_avatars(object_key);

CREATE TABLE IF NOT EXISTS contacts (
  id TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contact_conversations (
  conversation_id TEXT PRIMARY KEY,
  contact_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY (contact_id) REFERENCES contacts(id) ON DELETE CASCADE,
  FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_contact_conversations_contact ON contact_conversations(contact_id);

CREATE TABLE IF NOT EXISTS contact_suggestion_dismissals (
  match_key TEXT PRIMARY KEY,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS maintenance_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  occurred_at TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target_id TEXT,
  details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_recent ON audit_log(occurred_at);

CREATE TABLE IF NOT EXISTS oidc_sessions (
  session_hash TEXT PRIMARY KEY,
  subject TEXT NOT NULL,
  token_envelope TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  refresh_owner TEXT,
  refresh_until TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oidc_sessions_expiry ON oidc_sessions(expires_at);

CREATE TABLE IF NOT EXISTS push_subscriptions (
  endpoint TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  p256dh TEXT NOT NULL,
  auth TEXT NOT NULL,
  user_agent TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  last_success_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_push_subscriptions_owner ON push_subscriptions(owner_id);

CREATE TABLE IF NOT EXISTS push_conversation_state (
  conversation_id TEXT PRIMARY KEY,
  last_notified_at TEXT NOT NULL,
  FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sticker_packs (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  position INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sticker_pack_images (
  id TEXT PRIMARY KEY,
  pack_id TEXT NOT NULL,
  object_key TEXT NOT NULL UNIQUE,
  file_name TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  position INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY (pack_id) REFERENCES sticker_packs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_sticker_pack_images_pack ON sticker_pack_images(pack_id, position);

CREATE TABLE IF NOT EXISTS sticker_favorites (
  id TEXT PRIMARY KEY,
  object_key TEXT NOT NULL UNIQUE,
  file_name TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  sha256 TEXT NOT NULL UNIQUE,
  position INTEGER NOT NULL,
  created_at TEXT NOT NULL
);

PRAGMA optimize;

CREATE TABLE IF NOT EXISTS mail_accounts (
  id TEXT PRIMARY KEY REFERENCES connector_instances(id),
  owner_id TEXT NOT NULL,
  provider TEXT NOT NULL CHECK (provider IN ('gmail', 'outlook')),
  address TEXT NOT NULL,
  discovered_aliases TEXT NOT NULL DEFAULT '[]',
  send_aliases TEXT NOT NULL DEFAULT '[]',
  identity_after INTEGER NOT NULL DEFAULT 0,
  credential TEXT,
  access_expires_at INTEGER NOT NULL DEFAULT 0,
  token_lease TEXT,
  token_lease_until INTEGER NOT NULL DEFAULT 0,
  sync_cursor TEXT,
  sync_after INTEGER NOT NULL DEFAULT 0,
  sync_lease TEXT,
  sync_lease_until INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'connected' CHECK (state IN ('connected', 'fault', 'reauthorize', 'disconnected')),
  last_error TEXT,
  push_id TEXT,
  push_secret TEXT,
  push_after INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_mail_accounts_sync ON mail_accounts(state, sync_after);
CREATE INDEX IF NOT EXISTS idx_mail_accounts_push ON mail_accounts(push_id);

CREATE TABLE IF NOT EXISTS mail_oauth_states (
  state TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  provider TEXT NOT NULL CHECK (provider IN ('gmail', 'outlook')),
  verifier TEXT NOT NULL,
  expires_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mail_oauth_states_expiry ON mail_oauth_states(expires_at);

CREATE TABLE IF NOT EXISTS mail_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
