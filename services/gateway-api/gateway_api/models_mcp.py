from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models_shared import utcnow


class McpCredentialBinding(Base):
    __tablename__ = "mcp_credential_bindings"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "idempotency_key",
            name="uq_mcp_credential_binding_owner_idempotency",
        ),
        CheckConstraint(
            "binding_type in ('oauth', 'service_account', 'thin_client_local')",
            name="ck_mcp_credential_binding_type",
        ),
        Index("ix_mcp_credential_binding_owner_status", "owner_subject", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    binding_type: Mapped[str] = mapped_column(String(40), index=True)
    provider: Mapped[str | None] = mapped_column(String(120), nullable=True)
    secret_blob_id: Mapped[str | None] = mapped_column(
        ForeignKey("secret_blobs.id"), nullable=True, index=True
    )
    audience: Mapped[str | None] = mapped_column(String(512), nullable=True)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(40), default="active", index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    rotated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class McpServer(Base):
    __tablename__ = "mcp_servers"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject", "normalized_slug", name="uq_mcp_server_owner_slug"
        ),
        UniqueConstraint(
            "owner_subject", "idempotency_key", name="uq_mcp_server_owner_idempotency"
        ),
        CheckConstraint(
            "origin in ('gateway', 'thin_client')", name="ck_mcp_server_origin"
        ),
        CheckConstraint(
            "transport in ('streamable_http', 'legacy_sse', 'stdio', 'private_http')",
            name="ck_mcp_server_transport",
        ),
        CheckConstraint(
            "trust_level in ('unreviewed', 'restricted', 'approved', 'quarantined', 'revoked')",
            name="ck_mcp_server_trust_level",
        ),
        Index("ix_mcp_server_owner_status", "owner_subject", "status"),
        Index("ix_mcp_server_owner_trust", "owner_subject", "trust_level"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    origin: Mapped[str] = mapped_column(String(40), index=True)
    thin_client_id: Mapped[str | None] = mapped_column(
        ForeignKey("thin_clients.id"), nullable=True, index=True
    )
    runtime_id: Mapped[str | None] = mapped_column(
        String(160), nullable=True, index=True
    )
    local_server_id: Mapped[str | None] = mapped_column(
        String(160), nullable=True, index=True
    )
    display_name: Mapped[str] = mapped_column(String(180))
    normalized_slug: Mapped[str] = mapped_column(String(120))
    transport: Mapped[str] = mapped_column(String(40), index=True)
    endpoint_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_binding_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_credential_bindings.id"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(40), default="draft", index=True)
    trust_level: Mapped[str] = mapped_column(
        String(40), default="unreviewed", index=True
    )
    quarantine_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    negotiated_protocol_version: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    capabilities: Mapped[dict] = mapped_column(JSON, default=dict)
    sanitized_instructions: Mapped[str] = mapped_column(Text, default="")
    instructions_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    catalog_generation: Mapped[int] = mapped_column(Integer, default=0)
    policy_generation: Mapped[int] = mapped_column(Integer, default=1)
    version: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    last_connected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_catalog_refreshed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    disabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpTool(Base):
    __tablename__ = "mcp_tools"
    __table_args__ = (
        UniqueConstraint("server_id", "upstream_name", name="uq_mcp_tool_server_name"),
        Index("ix_mcp_tool_owner_state", "owner_subject", "lifecycle_state"),
        Index(
            "ix_mcp_tool_server_current_revision", "server_id", "current_revision_id"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    upstream_name: Mapped[str] = mapped_column(String(255))
    normalized_name: Mapped[str] = mapped_column(String(255), index=True)
    lifecycle_state: Mapped[str] = mapped_column(
        String(40), default="active", index=True
    )
    current_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_tool_revisions.id"), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    first_observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    last_observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpToolRevision(Base):
    __tablename__ = "mcp_tool_revisions"
    __table_args__ = (
        UniqueConstraint(
            "tool_id", "revision_number", name="uq_mcp_tool_revision_number"
        ),
        UniqueConstraint(
            "tool_id", "schema_hash", name="uq_mcp_tool_revision_schema_hash"
        ),
        CheckConstraint(
            "action_class in ('unknown', 'read', 'write', 'destructive', 'production')",
            name="ck_mcp_tool_revision_action_class",
        ),
        CheckConstraint(
            "read_only_status in ('unverified', 'verified', 'rejected')",
            name="ck_mcp_tool_revision_read_only_status",
        ),
        Index("ix_mcp_tool_revision_owner_hash", "owner_subject", "schema_hash"),
        Index(
            "ix_mcp_tool_revision_server_generation", "server_id", "catalog_generation"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    tool_id: Mapped[str] = mapped_column(ForeignKey("mcp_tools.id"), index=True)
    revision_number: Mapped[int] = mapped_column(Integer)
    input_schema: Mapped[dict] = mapped_column(JSON)
    output_schema: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sanitized_title: Mapped[str | None] = mapped_column(String(240), nullable=True)
    sanitized_description: Mapped[str] = mapped_column(Text, default="")
    search_text: Mapped[str] = mapped_column(Text, default="")
    annotations: Mapped[dict] = mapped_column(JSON, default=dict)
    icons: Mapped[list] = mapped_column(JSON, default=list)
    execution: Mapped[dict] = mapped_column(JSON, default=dict)
    component_meta: Mapped[dict] = mapped_column(JSON, default=dict)
    schema_hash: Mapped[str] = mapped_column(String(64), index=True)
    protocol_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    catalog_generation: Mapped[int] = mapped_column(Integer)
    action_class: Mapped[str] = mapped_column(String(40), default="unknown", index=True)
    read_only_status: Mapped[str] = mapped_column(
        String(40), default="unverified", index=True
    )
    risk_evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    classified_by_subject: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    classified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    superseded_by_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_tool_revisions.id"), nullable=True, index=True
    )
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpToolExposure(Base):
    __tablename__ = "mcp_tool_exposures"
    __table_args__ = (
        UniqueConstraint(
            "revision_id",
            "projection_generation",
            name="uq_mcp_tool_exposure_revision_generation",
        ),
        CheckConstraint(
            "mode in ('hidden', 'catalog_only', 'native_projected')",
            name="ck_mcp_tool_exposure_mode",
        ),
        CheckConstraint(
            "approval_class in ('none', 'operator', 'quorum', 'production')",
            name="ck_mcp_tool_exposure_approval_class",
        ),
        Index("ix_mcp_tool_exposure_owner_enabled", "owner_subject", "enabled"),
        Index("ix_mcp_tool_exposure_tool_mode", "tool_id", "mode"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    tool_id: Mapped[str] = mapped_column(ForeignKey("mcp_tools.id"), index=True)
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_tool_revisions.id"), index=True
    )
    mode: Mapped[str] = mapped_column(String(40), default="hidden", index=True)
    projected_name: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    required_role: Mapped[str | None] = mapped_column(String(120), nullable=True)
    required_scope: Mapped[str | None] = mapped_column(String(160), nullable=True)
    approval_class: Mapped[str] = mapped_column(String(40), default="none")
    projection_generation: Mapped[int] = mapped_column(Integer, default=0)
    policy_generation: Mapped[int] = mapped_column(Integer, default=1)
    version: Mapped[int] = mapped_column(Integer, default=1)
    reviewed_by_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpCatalogIndexGeneration(Base):
    __tablename__ = "mcp_catalog_index_generations"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "scope_server_id",
            "model_key",
            "model_version",
            "generation",
            name="uq_mcp_catalog_index_generation_model_generation",
        ),
        CheckConstraint(
            "status in ('building', 'ready', 'active', 'retired', 'failed')",
            name="ck_mcp_catalog_index_generation_status",
        ),
        Index(
            "ix_mcp_catalog_index_generation_owner_status",
            "owner_subject",
            "status",
        ),
        Index(
            "ix_mcp_catalog_index_generation_model",
            "owner_subject",
            "model_key",
            "model_version",
        ),
        Index(
            "uq_mcp_catalog_index_generation_global",
            "owner_subject",
            "model_key",
            "model_version",
            "generation",
            unique=True,
            postgresql_where=text("scope_server_id IS NULL"),
            sqlite_where=text("scope_server_id IS NULL"),
        ),
        Index(
            "uq_mcp_catalog_index_generation_active_owner",
            "owner_subject",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    scope_server_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_servers.id", ondelete="CASCADE"), nullable=True, index=True
    )
    model_key: Mapped[str] = mapped_column(String(120))
    model_version: Mapped[str] = mapped_column(String(120))
    dimensions: Mapped[int] = mapped_column(Integer)
    generation: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(40), default="building", index=True)
    source_catalog_sha256: Mapped[str] = mapped_column(String(64))
    document_count: Mapped[int] = mapped_column(Integer, default=0)
    supersedes_generation_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_catalog_index_generations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_by_subject: Mapped[str] = mapped_column(String(255))
    version: Mapped[int] = mapped_column(Integer, default=1)
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpCatalogEmbedding(Base):
    __tablename__ = "mcp_catalog_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "generation_id",
            "revision_id",
            name="uq_mcp_catalog_embedding_generation_revision",
        ),
        Index(
            "ix_mcp_catalog_embedding_owner_generation",
            "owner_subject",
            "generation_id",
        ),
        Index(
            "ix_mcp_catalog_embedding_owner_revision",
            "owner_subject",
            "revision_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    generation_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_catalog_index_generations.id", ondelete="CASCADE"), index=True
    )
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_tool_revisions.id", ondelete="CASCADE"), index=True
    )
    schema_hash: Mapped[str] = mapped_column(String(64))
    document_sha256: Mapped[str] = mapped_column(String(64))
    dimensions: Mapped[int] = mapped_column(Integer)
    vector: Mapped[list[float]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpProjectionGeneration(Base):
    __tablename__ = "mcp_projection_generations"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "profile_id",
            "generation_number",
            name="uq_mcp_projection_owner_profile_generation",
        ),
        CheckConstraint(
            "profile_id in ('chatgpt-stable', 'developer-dynamic', 'agent-restricted')",
            name="ck_mcp_projection_profile",
        ),
        CheckConstraint(
            "status in ('candidate', 'active', 'superseded', 'retired')",
            name="ck_mcp_projection_status",
        ),
        CheckConstraint(
            "tools_list_changed_state in ('not_required', 'pending', 'notified')",
            name="ck_mcp_projection_list_changed_state",
        ),
        CheckConstraint(
            "chatgpt_refresh_state in ('not_required', 'pending', 'verified')",
            name="ck_mcp_projection_chatgpt_refresh_state",
        ),
        Index(
            "ix_mcp_projection_owner_profile_status",
            "owner_subject",
            "profile_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    profile_id: Mapped[str] = mapped_column(String(40), index=True)
    generation_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="candidate", index=True)
    previous_generation_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_projection_generations.id"), nullable=True, index=True
    )
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    schema_hash: Mapped[str] = mapped_column(String(64), index=True)
    change_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    tools_list_changed_state: Mapped[str] = mapped_column(
        String(32), default="not_required"
    )
    chatgpt_refresh_state: Mapped[str] = mapped_column(
        String(32), default="not_required"
    )
    created_by_subject: Mapped[str] = mapped_column(String(255))
    published_by_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpProjectionTool(Base):
    __tablename__ = "mcp_projection_tools"
    __table_args__ = (
        UniqueConstraint(
            "generation_id", "public_name", name="uq_mcp_projection_tool_public_name"
        ),
        UniqueConstraint(
            "generation_id", "position", name="uq_mcp_projection_tool_position"
        ),
        CheckConstraint(
            "action_class in ('read', 'write', 'destructive', 'production')",
            name="ck_mcp_projection_tool_action_class",
        ),
        CheckConstraint(
            "change_classification in ('new', 'metadata_only', 'backward_compatible_additive', 'behavior_risk', 'breaking_schema', 'removed_unavailable')",
            name="ck_mcp_projection_tool_change",
        ),
        Index("ix_mcp_projection_tool_revision", "revision_id"),
        Index(
            "ix_mcp_projection_tool_generation_position", "generation_id", "position"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    generation_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_projection_generations.id"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    public_name: Mapped[str] = mapped_column(String(255), index=True)
    source_exposure_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_tool_exposures.id"), index=True
    )
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    tool_id: Mapped[str] = mapped_column(ForeignKey("mcp_tools.id"), index=True)
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_tool_revisions.id"), index=True
    )
    source_schema_hash: Mapped[str] = mapped_column(String(64), index=True)
    input_schema: Mapped[dict] = mapped_column(JSON)
    output_schema: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sanitized_title: Mapped[str | None] = mapped_column(String(240), nullable=True)
    sanitized_description: Mapped[str] = mapped_column(Text, default="")
    annotations: Mapped[dict] = mapped_column(JSON, default=dict)
    action_class: Mapped[str] = mapped_column(String(40), index=True)
    required_role: Mapped[str | None] = mapped_column(String(120), nullable=True)
    required_scope: Mapped[str | None] = mapped_column(String(160), nullable=True)
    approval_class: Mapped[str] = mapped_column(String(40), default="none")
    change_classification: Mapped[str] = mapped_column(String(40), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpProjectionVerification(Base):
    __tablename__ = "mcp_projection_verifications"
    __table_args__ = (
        CheckConstraint(
            "verification_kind in ('generic_tools_list_changed', 'chatgpt_actions', 'chatgpt_frozen_snapshot', 'chatgpt_enterprise_refresh', 'chatgpt_business_republish')",
            name="ck_mcp_projection_verification_kind",
        ),
        Index(
            "ix_mcp_projection_verification_generation",
            "generation_id",
            "verification_kind",
            "verified_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    generation_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_projection_generations.id"), index=True
    )
    verification_kind: Mapped[str] = mapped_column(String(40), index=True)
    observed_schema_hash: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    verified_by_subject: Mapped[str] = mapped_column(String(255))
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpFederationPolicy(Base):
    __tablename__ = "mcp_federation_policies"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject", "server_id", name="uq_mcp_federation_policy_owner_server"
        ),
        UniqueConstraint(
            "owner_subject",
            "idempotency_key",
            name="uq_mcp_federation_policy_owner_idempotency",
        ),
        CheckConstraint(
            "trust_level in ('unreviewed', 'restricted', 'approved', 'quarantined', 'revoked')",
            name="ck_mcp_federation_policy_trust_level",
        ),
        Index("ix_mcp_federation_policy_owner_status", "owner_subject", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_servers.id"), nullable=True, index=True
    )
    trust_level: Mapped[str] = mapped_column(
        String(40), default="unreviewed", index=True
    )
    allowed_action_classes: Mapped[list[str]] = mapped_column(JSON, default=list)
    required_roles: Mapped[list[str]] = mapped_column(JSON, default=list)
    required_scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    approval_mapping: Mapped[dict] = mapped_column(JSON, default=dict)
    tool_allowlist: Mapped[list[str]] = mapped_column(JSON, default=list)
    tool_denylist: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(40), default="active", index=True)
    generation: Mapped[int] = mapped_column(Integer, default=1)
    version: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_by_subject: Mapped[str] = mapped_column(String(255))
    updated_by_subject: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpRuntimeConnection(Base):
    __tablename__ = "mcp_runtime_connections"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "server_id",
            "connection_instance_id",
            name="uq_mcp_runtime_connection_instance",
        ),
        Index("ix_mcp_runtime_connection_server_state", "server_id", "state"),
        Index("ix_mcp_runtime_connection_owner_seen", "owner_subject", "last_seen_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    thin_client_id: Mapped[str | None] = mapped_column(
        ForeignKey("thin_clients.id"), nullable=True, index=True
    )
    runtime_id: Mapped[str | None] = mapped_column(
        String(160), nullable=True, index=True
    )
    connection_instance_id: Mapped[str] = mapped_column(String(160), index=True)
    supported_transports: Mapped[list[str]] = mapped_column(JSON, default=list)
    supported_protocol_versions: Mapped[list[str]] = mapped_column(JSON, default=list)
    state: Mapped[str] = mapped_column(String(40), default="online", index=True)
    acknowledged_catalog_generation: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    connected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    disconnected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class McpOAuthAuthorizationState(Base):
    __tablename__ = "mcp_oauth_authorization_states"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "state_sha256",
            name="uq_mcp_oauth_authorization_owner_state",
        ),
        UniqueConstraint(
            "owner_subject",
            "server_id",
            "idempotency_key",
            name="uq_mcp_oauth_authorization_owner_server_key",
        ),
        Index(
            "ix_mcp_oauth_authorization_server_expires",
            "server_id",
            "expires_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    binding_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_credential_bindings.id"), index=True
    )
    state_sha256: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    secret_blob_id: Mapped[str] = mapped_column(
        ForeignKey("secret_blobs.id"), index=True
    )
    redirect_uri: Mapped[str] = mapped_column(Text)
    authorization_endpoint: Mapped[str] = mapped_column(Text)
    token_endpoint: Mapped[str] = mapped_column(Text)
    audience: Mapped[str] = mapped_column(Text)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(40), default="pending", index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpOAuthDiscoverySnapshot(Base):
    __tablename__ = "mcp_oauth_discovery_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "server_id",
            "metadata_hash",
            name="uq_mcp_oauth_discovery_server_hash",
        ),
        Index(
            "ix_mcp_oauth_discovery_owner_created",
            "owner_subject",
            "created_at",
        ),
        Index(
            "ix_mcp_oauth_discovery_server_issuer",
            "server_id",
            "authorization_server",
        ),
        Index(
            "ix_mcp_oauth_discovery_server_expires",
            "server_id",
            "expires_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    resource: Mapped[str] = mapped_column(Text)
    resource_metadata_url: Mapped[str] = mapped_column(Text)
    authorization_server: Mapped[str] = mapped_column(Text)
    authorization_server_metadata_url: Mapped[str] = mapped_column(Text)
    discovery_mechanism: Mapped[str] = mapped_column(String(60), index=True)
    authorization_endpoint: Mapped[str] = mapped_column(Text)
    token_endpoint: Mapped[str] = mapped_column(Text)
    registration_endpoint: Mapped[str | None] = mapped_column(Text, nullable=True)
    protected_resource_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    authorization_server_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    requested_scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    proposed_scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    metadata_hash: Mapped[str] = mapped_column(String(64), index=True)
    created_by_subject: Mapped[str] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpCapabilitySnapshot(Base):
    __tablename__ = "mcp_capability_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "server_id",
            "runtime_connection_id",
            name="uq_mcp_capability_snapshot_server_runtime",
        ),
        Index(
            "ix_mcp_capability_snapshot_owner_created",
            "owner_subject",
            "created_at",
        ),
        Index(
            "ix_mcp_capability_snapshot_server_generation",
            "server_id",
            "catalog_generation",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    runtime_connection_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_runtime_connections.id"), index=True
    )
    source: Mapped[str] = mapped_column(String(60), index=True)
    protocol_version: Mapped[str] = mapped_column(String(32), index=True)
    catalog_generation: Mapped[int] = mapped_column(Integer, default=0)
    server_capabilities: Mapped[dict] = mapped_column(JSON, default=dict)
    client_capabilities: Mapped[dict] = mapped_column(JSON, default=dict)
    negotiated_features: Mapped[dict] = mapped_column(JSON, default=dict)
    capability_hash: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpCapabilityEntity(Base):
    __tablename__ = "mcp_capability_entities"
    __table_args__ = (
        UniqueConstraint(
            "server_id",
            "entity_kind",
            "upstream_key",
            name="uq_mcp_capability_entity_server_kind_key",
        ),
        CheckConstraint(
            "entity_kind in ('resource', 'resource_template', 'prompt')",
            name="ck_mcp_capability_entity_kind",
        ),
        CheckConstraint(
            "lifecycle_state in ('active', 'missing', 'disabled')",
            name="ck_mcp_capability_entity_lifecycle",
        ),
        Index(
            "ix_mcp_capability_entity_owner_kind",
            "owner_subject",
            "entity_kind",
        ),
        Index(
            "ix_mcp_capability_entity_server_state",
            "server_id",
            "lifecycle_state",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    entity_kind: Mapped[str] = mapped_column(String(40), index=True)
    upstream_key: Mapped[str] = mapped_column(Text)
    normalized_key: Mapped[str] = mapped_column(String(512), index=True)
    lifecycle_state: Mapped[str] = mapped_column(
        String(40), default="active", index=True
    )
    current_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_capability_entity_revisions.id"), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    first_observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    last_observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpCapabilityEntityRevision(Base):
    __tablename__ = "mcp_capability_entity_revisions"
    __table_args__ = (
        UniqueConstraint(
            "entity_id",
            "revision_number",
            name="uq_mcp_capability_entity_revision_number",
        ),
        UniqueConstraint(
            "entity_id",
            "schema_hash",
            name="uq_mcp_capability_entity_revision_hash",
        ),
        CheckConstraint(
            "entity_kind in ('resource', 'resource_template', 'prompt')",
            name="ck_mcp_capability_entity_revision_kind",
        ),
        Index(
            "ix_mcp_capability_entity_revision_server_generation",
            "server_id",
            "catalog_generation",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    entity_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_capability_entities.id"), index=True
    )
    entity_kind: Mapped[str] = mapped_column(String(40), index=True)
    revision_number: Mapped[int] = mapped_column(Integer)
    descriptor: Mapped[dict] = mapped_column(JSON, default=dict)
    argument_schema: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    content_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    schema_hash: Mapped[str] = mapped_column(String(64), index=True)
    protocol_version: Mapped[str] = mapped_column(String(32), index=True)
    catalog_generation: Mapped[int] = mapped_column(Integer)
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpCapabilityExposure(Base):
    __tablename__ = "mcp_capability_exposures"
    __table_args__ = (
        UniqueConstraint(
            "revision_id",
            "projection_generation",
            name="uq_mcp_capability_exposure_revision_generation",
        ),
        CheckConstraint(
            "entity_kind in ('resource', 'resource_template', 'prompt')",
            name="ck_mcp_capability_exposure_kind",
        ),
        CheckConstraint(
            "mode in ('hidden', 'catalog_only', 'native_projected')",
            name="ck_mcp_capability_exposure_mode",
        ),
        CheckConstraint(
            "approval_class in ('none', 'operator', 'quorum', 'production')",
            name="ck_mcp_capability_exposure_approval_class",
        ),
        Index(
            "ix_mcp_capability_exposure_owner_enabled",
            "owner_subject",
            "enabled",
        ),
        Index(
            "ix_mcp_capability_exposure_entity_mode",
            "entity_id",
            "mode",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    entity_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_capability_entities.id"), index=True
    )
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_capability_entity_revisions.id"), index=True
    )
    entity_kind: Mapped[str] = mapped_column(String(40), index=True)
    mode: Mapped[str] = mapped_column(String(40), default="hidden", index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    required_role: Mapped[str | None] = mapped_column(String(120), nullable=True)
    required_scope: Mapped[str | None] = mapped_column(String(160), nullable=True)
    approval_class: Mapped[str] = mapped_column(String(40), default="none")
    projection_generation: Mapped[int] = mapped_column(Integer, default=0)
    policy_generation: Mapped[int] = mapped_column(Integer, default=1)
    version: Mapped[int] = mapped_column(Integer, default=1)
    reviewed_by_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpCapabilitySubscription(Base):
    __tablename__ = "mcp_capability_subscriptions"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "server_id",
            "subscription_key",
            name="uq_mcp_capability_subscription_owner_server_key",
        ),
        CheckConstraint(
            "capability_kind in ('resource', 'resource_template')",
            name="ck_mcp_capability_subscription_kind",
        ),
        CheckConstraint(
            "status in ('active', 'paused', 'revoked')",
            name="ck_mcp_capability_subscription_status",
        ),
        Index(
            "ix_mcp_capability_subscription_server_status",
            "server_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    entity_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_capability_entities.id"), nullable=True, index=True
    )
    capability_kind: Mapped[str] = mapped_column(String(40), index=True)
    subscription_key: Mapped[str] = mapped_column(String(160))
    uri_sha256: Mapped[str] = mapped_column(String(64), index=True)
    uri_hint: Mapped[str | None] = mapped_column(String(240), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="active", index=True)
    list_generation: Mapped[int] = mapped_column(Integer, default=0)
    cursor: Mapped[str | None] = mapped_column(String(512), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    last_event_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpRootGrant(Base):
    __tablename__ = "mcp_root_grants"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "server_id",
            "root_uri_sha256",
            name="uq_mcp_root_grant_owner_server_uri",
        ),
        CheckConstraint(
            "status in ('pending', 'approved', 'revoked', 'expired')",
            name="ck_mcp_root_grant_status",
        ),
        Index("ix_mcp_root_grant_server_status", "server_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    runtime_connection_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_runtime_connections.id"), nullable=True, index=True
    )
    root_uri_sha256: Mapped[str] = mapped_column(String(64), index=True)
    root_uri_hint: Mapped[str | None] = mapped_column(String(240), nullable=True)
    root_name: Mapped[str | None] = mapped_column(String(240), nullable=True)
    grant_scope: Mapped[str] = mapped_column(String(80), default="read")
    status: Mapped[str] = mapped_column(String(40), default="pending", index=True)
    policy_generation: Mapped[int] = mapped_column(Integer, default=1)
    version: Mapped[int] = mapped_column(Integer, default=1)
    granted_by_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    granted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpInteractionConsent(Base):
    __tablename__ = "mcp_interaction_consents"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "server_id",
            "capability",
            "request_kind",
            "policy_generation",
            name="uq_mcp_interaction_consent_policy",
        ),
        CheckConstraint(
            "capability in ('sampling', 'elicitation')",
            name="ck_mcp_interaction_consent_capability",
        ),
        CheckConstraint(
            "status in ('pending', 'approved', 'denied', 'expired', 'revoked')",
            name="ck_mcp_interaction_consent_status",
        ),
        Index(
            "ix_mcp_interaction_consent_server_status",
            "server_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    capability: Mapped[str] = mapped_column(String(40), index=True)
    request_kind: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(40), default="pending", index=True)
    required_role: Mapped[str | None] = mapped_column(String(120), nullable=True)
    required_scope: Mapped[str | None] = mapped_column(String(160), nullable=True)
    policy_generation: Mapped[int] = mapped_column(Integer, default=1)
    version: Mapped[int] = mapped_column(Integer, default=1)
    decided_by_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpFederatedTask(Base):
    __tablename__ = "mcp_federated_tasks"
    __table_args__ = (
        UniqueConstraint(
            "server_id",
            "upstream_task_id",
            name="uq_mcp_federated_task_server_upstream",
        ),
        CheckConstraint(
            "status in ('working', 'input_required', 'completed', 'failed', 'cancelled')",
            name="ck_mcp_federated_task_status",
        ),
        Index("ix_mcp_federated_task_owner_status", "owner_subject", "status"),
        Index("ix_mcp_federated_task_server_updated", "server_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    runtime_connection_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_runtime_connections.id"), nullable=True, index=True
    )
    upstream_task_id: Mapped[str] = mapped_column(String(255), index=True)
    task_kind: Mapped[str] = mapped_column(String(120), index=True)
    request_method: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(40), default="working", index=True)
    correlation_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    result_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpCapabilityEvent(Base):
    __tablename__ = "mcp_capability_events"
    __table_args__ = (
        CheckConstraint(
            "direction in ('upstream_to_gateway', 'gateway_to_upstream', 'internal')",
            name="ck_mcp_capability_event_direction",
        ),
        Index(
            "ix_mcp_capability_event_owner_created",
            "owner_subject",
            "created_at",
        ),
        Index(
            "ix_mcp_capability_event_server_kind",
            "server_id",
            "event_kind",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    runtime_connection_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_runtime_connections.id"), nullable=True, index=True
    )
    capability: Mapped[str] = mapped_column(String(40), index=True)
    event_kind: Mapped[str] = mapped_column(String(120), index=True)
    direction: Mapped[str] = mapped_column(String(40), index=True)
    correlation_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    task_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_federated_tasks.id"), nullable=True, index=True
    )
    entity_id: Mapped[str | None] = mapped_column(
        ForeignKey("mcp_capability_entities.id"), nullable=True, index=True
    )
    payload_redacted: Mapped[dict] = mapped_column(JSON, default=dict)
    payload_sha256: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpMutationReceipt(Base):
    __tablename__ = "mcp_mutation_receipts"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "operation",
            "idempotency_key",
            name="uq_mcp_mutation_receipt_owner_operation_key",
        ),
        Index(
            "ix_mcp_mutation_receipt_owner_created",
            "owner_subject",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    operation: Mapped[str] = mapped_column(String(120), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    request_hash: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(80))
    resource_id: Mapped[str] = mapped_column(String(36), index=True)
    response_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class McpActionPreparation(Base):
    __tablename__ = "mcp_action_preparations"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "idempotency_key",
            name="uq_mcp_action_preparation_owner_key",
        ),
        CheckConstraint(
            "action_class in ('write', 'destructive', 'production')",
            name="ck_mcp_action_preparation_action_class",
        ),
        CheckConstraint(
            "status in ('pending_approval', 'approved', 'executing', 'succeeded', 'failed', 'expired', 'revoked')",
            name="ck_mcp_action_preparation_status",
        ),
        Index("ix_mcp_action_preparation_owner_status", "owner_subject", "status"),
        Index("ix_mcp_action_preparation_server_created", "server_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    actor_subject: Mapped[str] = mapped_column(String(255), index=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    tool_id: Mapped[str] = mapped_column(ForeignKey("mcp_tools.id"), index=True)
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_tool_revisions.id"), index=True
    )
    schema_hash: Mapped[str] = mapped_column(String(64), index=True)
    action_class: Mapped[str] = mapped_column(String(40), index=True)
    arguments_secret_id: Mapped[str] = mapped_column(
        ForeignKey("secret_blobs.id"), index=True
    )
    arguments_redacted: Mapped[dict] = mapped_column(JSON, default=dict)
    arguments_sha256: Mapped[str] = mapped_column(String(64), index=True)
    justification: Mapped[str] = mapped_column(Text)
    preview: Mapped[dict] = mapped_column(JSON, default=dict)
    approval_class: Mapped[str] = mapped_column(String(40))
    exposure_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_tool_exposures.id"), index=True
    )
    exposure_version: Mapped[int] = mapped_column(Integer)
    federation_policy_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_federation_policies.id"), index=True
    )
    federation_policy_generation: Mapped[int] = mapped_column(Integer)
    autonomy_policy_id: Mapped[str] = mapped_column(String(36), index=True)
    autonomy_policy_generation: Mapped[int] = mapped_column(Integer)
    command_id: Mapped[str] = mapped_column(String(36), index=True)
    executor_agent_id: Mapped[str] = mapped_column(String(36), index=True)
    approval_request_id: Mapped[str] = mapped_column(
        String(36), unique=True, index=True
    )
    status: Mapped[str] = mapped_column(
        String(40), default="pending_approval", index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(160))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    executed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class McpInvocation(Base):
    __tablename__ = "mcp_invocations"
    __table_args__ = (
        UniqueConstraint(
            "owner_subject",
            "idempotency_key",
            name="uq_mcp_invocation_owner_idempotency",
        ),
        CheckConstraint(
            "action_class in ('unknown', 'read', 'write', 'destructive', 'production')",
            name="ck_mcp_invocation_action_class",
        ),
        Index("ix_mcp_invocation_owner_started", "owner_subject", "started_at"),
        Index("ix_mcp_invocation_server_started", "server_id", "started_at"),
        Index("ix_mcp_invocation_outcome_started", "outcome", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_subject: Mapped[str] = mapped_column(String(255), index=True)
    actor_subject: Mapped[str] = mapped_column(String(255), index=True)
    gateway_tool_call_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    correlation_id: Mapped[str | None] = mapped_column(
        String(160), nullable=True, index=True
    )
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id"), index=True)
    tool_id: Mapped[str] = mapped_column(ForeignKey("mcp_tools.id"), index=True)
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_tool_revisions.id"), index=True
    )
    schema_hash: Mapped[str] = mapped_column(String(64), index=True)
    action_class: Mapped[str] = mapped_column(String(40), index=True)
    arguments_redacted: Mapped[dict] = mapped_column(JSON, default=dict)
    arguments_sha256: Mapped[str] = mapped_column(String(64))
    preparation_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    approval_request_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    execution_permit_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    runtime_connection_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    connection_instance_id: Mapped[str | None] = mapped_column(
        String(160), nullable=True, index=True
    )
    thin_client_request_id: Mapped[str | None] = mapped_column(
        String(160), nullable=True, index=True
    )
    outcome: Mapped[str] = mapped_column(String(40), default="running", index=True)
    unknown_outcome: Mapped[bool] = mapped_column(Boolean, default=False)
    normalized_error_code: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    normalized_error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    response_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
