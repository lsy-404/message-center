ALTER TABLE mail_accounts ADD COLUMN push_id TEXT;
ALTER TABLE mail_accounts ADD COLUMN push_secret TEXT;
ALTER TABLE mail_accounts ADD COLUMN push_after INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_mail_accounts_push ON mail_accounts(push_id);
