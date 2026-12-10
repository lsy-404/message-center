ALTER TABLE connector_instances ADD COLUMN provider_send TEXT NOT NULL DEFAULT 'approval' CHECK(provider_send IN ('deny', 'approval', 'allow'));
