"""Daily publication task ledger, human holds and durable notification outbox."""
from __future__ import annotations

from sqlalchemy import text
from alembic import op

revision = "0078_daily_video"
down_revision = "0077_shop_alias"
branch_labels = None
depends_on = None

# Frozen DDL: never import mutable application models in a migration.
DDL = r"""
CREATE TABLE publishing.daily_batches (
	id UUID NOT NULL,
	workflow_key TEXT NOT NULL,
	business_date DATE NOT NULL,
	timezone TEXT NOT NULL,
	policy_version TEXT NOT NULL,
	policy JSONB NOT NULL,
	phase TEXT NOT NULL,
	revision INTEGER NOT NULL,
	row_version INTEGER NOT NULL,
	control_version INTEGER NOT NULL,
	created_by TEXT NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_batch_day UNIQUE (workflow_key, business_date),
	CONSTRAINT daily_batch_phase_check CHECK (phase IN ('planned','publishing','linking','complete','partial'))
);

CREATE TABLE publishing.daily_store_plans (
	id UUID NOT NULL,
	batch_id UUID NOT NULL,
	shop_pk BIGINT NOT NULL,
	manifest_hash TEXT NOT NULL,
	snapshot JSONB NOT NULL,
	original_count INTEGER NOT NULL,
	revision INTEGER NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_store_plan UNIQUE (batch_id, shop_pk),
	FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT
);

CREATE TABLE publishing.daily_video_tasks (
	id UUID NOT NULL,
	batch_id UUID NOT NULL,
	plan_id UUID NOT NULL,
	shop_pk BIGINT NOT NULL,
	publication_key TEXT NOT NULL,
	device_serial TEXT NOT NULL,
	account_id TEXT NOT NULL,
	product_id TEXT NOT NULL,
	snapshot JSONB NOT NULL,
	publish_status TEXT NOT NULL,
	link_status TEXT NOT NULL,
	music_status TEXT NOT NULL,
	recovery_round INTEGER NOT NULL,
	platform_video_id TEXT,
	submitted_at TIMESTAMP WITH TIME ZONE,
	verified_at TIMESTAMP WITH TIME ZONE,
	last_error TEXT,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_video_intent UNIQUE (plan_id, publication_key),
	CONSTRAINT daily_video_round_check CHECK (recovery_round BETWEEN 0 AND 3),
	FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT,
	FOREIGN KEY(plan_id) REFERENCES publishing.daily_store_plans (id) ON DELETE RESTRICT
);

CREATE INDEX ix_publishing_daily_video_tasks_batch_id ON publishing.daily_video_tasks (batch_id);

CREATE UNIQUE INDEX uq_daily_platform_publication ON publishing.daily_video_tasks (account_id, platform_video_id) WHERE platform_video_id IS NOT NULL;

CREATE TABLE publishing.daily_executor_grants (
	actor TEXT NOT NULL,
	resources JSONB NOT NULL,
	operations JSONB NOT NULL,
	shop_pks JSONB NOT NULL,
	enabled BOOLEAN NOT NULL,
	version INTEGER NOT NULL,
	PRIMARY KEY (actor)
);

CREATE TABLE publishing.daily_execution_sessions (
	id UUID NOT NULL,
	actor TEXT NOT NULL,
	request_id TEXT NOT NULL,
	token_hash TEXT NOT NULL,
	client_instance TEXT NOT NULL,
	protocol_version TEXT NOT NULL,
	resources JSONB NOT NULL,
	operations JSONB NOT NULL,
	shop_pks JSONB NOT NULL,
	grant_version INTEGER NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	last_seen_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_session_request UNIQUE (actor, request_id)
);

CREATE TABLE publishing.daily_actions (
	id UUID NOT NULL,
	batch_id UUID NOT NULL,
	video_task_id UUID,
	logical_key TEXT NOT NULL,
	operation TEXT NOT NULL,
	shop_pk BIGINT NOT NULL,
	device_serial TEXT,
	resources JSONB NOT NULL,
	input JSONB NOT NULL,
	input_hash TEXT NOT NULL,
	status TEXT NOT NULL,
	execution_session_id UUID,
	owner_generation INTEGER NOT NULL,
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	control_version INTEGER NOT NULL,
	last_sequence INTEGER NOT NULL,
	write_intent BOOLEAN NOT NULL,
	permits JSONB NOT NULL,
	result JSONB,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	started_at TIMESTAMP WITH TIME ZONE,
	finished_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_action_logical UNIQUE (logical_key),
	CONSTRAINT daily_action_status_check CHECK (status IN ('queued','leased','inflight','settled','blocked','orphaned','cancelled')),
	FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT,
	FOREIGN KEY(video_task_id) REFERENCES publishing.daily_video_tasks (id) ON DELETE RESTRICT,
	FOREIGN KEY(execution_session_id) REFERENCES publishing.daily_execution_sessions (id) ON DELETE RESTRICT
);

CREATE INDEX ix_publishing_daily_actions_batch_id ON publishing.daily_actions (batch_id);

CREATE UNIQUE INDEX uq_daily_session_active_slot ON publishing.daily_actions (execution_session_id) WHERE status IN ('leased','inflight');

CREATE TABLE publishing.daily_resource_leases (
	resource_key TEXT NOT NULL,
	action_id UUID,
	execution_session_id UUID,
	generation INTEGER NOT NULL,
	state TEXT NOT NULL,
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (resource_key),
	CONSTRAINT daily_resource_state_check CHECK (state IN ('idle','leased','quarantined')),
	FOREIGN KEY(action_id) REFERENCES publishing.daily_actions (id) ON DELETE RESTRICT,
	FOREIGN KEY(execution_session_id) REFERENCES publishing.daily_execution_sessions (id) ON DELETE RESTRICT
);

CREATE TABLE publishing.daily_holds (
	id UUID NOT NULL,
	batch_id UUID,
	source_action_id UUID,
	kind TEXT NOT NULL,
	scope_type TEXT NOT NULL,
	scope_key TEXT NOT NULL,
	status TEXT NOT NULL,
	version INTEGER NOT NULL,
	recheck_action_id UUID,
	created_by TEXT NOT NULL,
	acknowledged_by TEXT,
	requested_by TEXT,
	resolved_by TEXT,
	facts JSONB NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	last_seen_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	resolved_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id),
	FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT,
	FOREIGN KEY(source_action_id) REFERENCES publishing.daily_actions (id) ON DELETE RESTRICT,
	FOREIGN KEY(recheck_action_id) REFERENCES publishing.daily_actions (id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX uq_daily_active_hold ON publishing.daily_holds (kind, scope_type, scope_key) WHERE status <> 'resolved';

CREATE TABLE publishing.daily_events (
	id BIGINT GENERATED BY DEFAULT AS IDENTITY,
	batch_id UUID,
	action_id UUID,
	incident_id UUID,
	event_key TEXT NOT NULL,
	sequence INTEGER,
	kind TEXT NOT NULL,
	actor TEXT NOT NULL,
	payload JSONB NOT NULL,
	notification_state TEXT NOT NULL,
	notification_retry_at TIMESTAMP WITH TIME ZONE,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_event_sequence UNIQUE (action_id, sequence),
	CONSTRAINT uq_daily_event_key UNIQUE (event_key),
	FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT,
	FOREIGN KEY(action_id) REFERENCES publishing.daily_actions (id) ON DELETE RESTRICT,
	FOREIGN KEY(incident_id) REFERENCES publishing.daily_holds (id) ON DELETE RESTRICT
);

CREATE TABLE publishing.daily_commands (
	id UUID NOT NULL,
	actor TEXT NOT NULL,
	operation TEXT NOT NULL,
	request_id TEXT NOT NULL,
	payload_hash TEXT NOT NULL,
	response JSONB NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_command_request UNIQUE (actor, operation, request_id)
);

CREATE TABLE publishing.daily_recovery_rounds (
	id UUID NOT NULL,
	batch_id UUID NOT NULL,
	device_serial TEXT NOT NULL,
	round_no INTEGER NOT NULL,
	video_ids JSONB NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_recovery_round UNIQUE (batch_id, device_serial, round_no),
	CONSTRAINT daily_recovery_round_check CHECK (round_no BETWEEN 1 AND 3),
	FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT
);

CREATE TABLE publishing.daily_notifications (
	id UUID NOT NULL,
	event_id BIGINT NOT NULL,
	incident_id UUID NOT NULL,
	channel_id TEXT NOT NULL,
	config_version TEXT NOT NULL,
	dedupe_key TEXT NOT NULL,
	status TEXT NOT NULL,
	attempt_count INTEGER NOT NULL,
	next_attempt_at TIMESTAMP WITH TIME ZONE,
	lease_owner TEXT,
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	last_error TEXT,
	payload JSONB NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	delivered_at TIMESTAMP WITH TIME ZONE,
	last_attempt_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id),
	CONSTRAINT uq_daily_notification_dedupe UNIQUE (dedupe_key),
	FOREIGN KEY(event_id) REFERENCES publishing.daily_events (id) ON DELETE RESTRICT,
	FOREIGN KEY(incident_id) REFERENCES publishing.daily_holds (id) ON DELETE RESTRICT
);
INSERT INTO security.permissions(code, kind, name) VALUES ('page:daily-video','page','每日发布') ON CONFLICT DO NOTHING;
INSERT INTO security.role_permissions(role_code, permission_code)
 SELECT code, 'page:daily-video' FROM security.roles WHERE code = 'admin' ON CONFLICT DO NOTHING;
"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(text(statement))


def downgrade() -> None:
    # Publication evidence, human holds and retry budgets are operational facts.
    # Application rollback is supported; deleting the ledger is not automatic.
    raise RuntimeError("Daily ledger downgrade requires a separately reviewed retention migration")
