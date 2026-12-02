CREATE TABLE IF NOT EXISTS mail_accounts (
  id TEXT PRIMARY KEY REFERENCES connector_instances(id),
  owner_id TEXT NOT NULL,
  provider TEXT NOT NULL CHECK (provider IN ('gmail', 'outlook')),
  address TEXT NOT NULL,
  discovered_aliases TEXT NOT NULL DEFAULT '[]',
  aliases TEXT NOT NULL DEFAULT '[]',
  credential TEXT,
  access_expires_at INTEGER NOT NULL DEFAULT 0,
  token_lease TEXT,
  token_lease_until INTEGER NOT NULL DEFAULT 0,
  sync_cursor TEXT,
  sync_after INTEGER NOT NULL DEFAULT 0,
  sync_lease TEXT,
  sync_lease_until INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'connected' CHECK (state IN ('connected', 'fault', 'reauthorize', 'disconnected')),
  last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_mail_accounts_sync ON mail_accounts(state, sync_after);

CREATE TABLE IF NOT EXISTS mail_oauth_states (
  state TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  provider TEXT NOT NULL CHECK (provider IN ('gmail', 'outlook')),
  verifier TEXT NOT NULL,
  expires_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mail_oauth_states_expiry ON mail_oauth_states(expires_at);
