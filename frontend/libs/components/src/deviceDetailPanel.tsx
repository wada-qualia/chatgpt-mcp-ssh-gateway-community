import { CheckCircle2, Copy, Edit3, RefreshCw, Server, Trash2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Button, IconButton, SegmentedControl, StatusPill } from "@gateway/ui";
import type { GatewayDevice } from "./index";
import { DataNotice } from "./notices";
import { sshReadinessClass, sshReadinessLabel, sshMcpToolSummary } from "./deviceReadiness";
import { tr } from "./translation";

export function DeviceDetailPanel({
  isDeleting = false,
  isTesting = false,
  isUpdating = false,
  onClose,
  onDelete,
  onTestConnection,
  onUpdate,
  selected,
  thinClients,
  workspaces,
}: {
  isDeleting?: boolean;
  isTesting?: boolean;
  isUpdating?: boolean;
  onClose: () => void;
  onDelete: (deviceId: string) => void;
  onTestConnection: (deviceId: string) => void;
  onUpdate: (
    deviceId: string,
    payload: {
      auth_type?: string;
      name?: string;
      password?: string;
      private_key?: string;
      sudo_password?: string | null;
      target?: string;
    },
  ) => void;
  selected?: GatewayDevice;
  thinClients: number;
  workspaces: number;
}) {
  const [activeTab, setActiveTab] = useState<"overview" | "workspaces" | "thin" | "audit">("overview");
  const [isEditing, setIsEditing] = useState(false);
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [editName, setEditName] = useState("");
  const [editTarget, setEditTarget] = useState("");
  const [editAuthType, setEditAuthType] = useState<"password" | "private_key">("password");
  const [editSecret, setEditSecret] = useState("");
  const [editSudoPassword, setEditSudoPassword] = useState("");
  const [clearSudoPassword, setClearSudoPassword] = useState(false);

  useEffect(() => {
    if (!selected) return;
    setActiveTab("overview");
    setIsEditing(false);
    setShowDeleteConfirm(false);
    setEditName(selected.name);
    setEditTarget(`${selected.username}@${selected.host}:${selected.port}`);
    setEditAuthType(selected.auth_type === "private_key" ? "private_key" : "password");
    setEditSecret("");
    setEditSudoPassword("");
    setClearSudoPassword(false);
  }, [selected?.id]);

  if (!selected) {
    return (
      <aside className="detail-panel">
        <DataNotice
          description={tr("devices.detail.noneDescription")}
          title={tr("devices.detail.noneTitle")}
        />
      </aside>
    );
  }

  const logs = [
    { label: tr("devices.logs.ssoLogin"), actor: "jane.kim@k-lab.io", status: "ok", time: "10:13:07" },
    { label: tr("devices.logs.sshSession"), actor: selected.username, status: "ok", time: "10:12:07" },
    { label: tr("devices.logs.sshSession"), actor: selected.username, status: "ok", time: "10:11:07" },
    { label: tr("devices.logs.authFailed"), actor: selected.username, status: "bad", time: "10:10:07" },
    { label: tr("devices.logs.sshSession"), actor: selected.username, status: "ok", time: "10:09:07" },
  ];

  const saveEdit = () => {
    const trimmedSecret = editSecret.trim();
    onUpdate(selected.id, {
      auth_type: editAuthType,
      name: editName.trim(),
      target: editTarget.trim(),
      password: editAuthType === "password" && trimmedSecret ? trimmedSecret : undefined,
      private_key: editAuthType === "private_key" && trimmedSecret ? trimmedSecret : undefined,
      sudo_password: clearSudoPassword ? null : editSudoPassword || undefined,
    });
    setEditSudoPassword("");
    setClearSudoPassword(false);
    setIsEditing(false);
  };

  return (
    <aside className="detail-panel">
      <div className="detail-head">
        <Server size={22} />
        <h2>{selected.name}</h2>
        <StatusPill status={selected.status} />
        <IconButton aria-label={tr("devices.detail.close")} onClick={onClose}>
          <X size={18} />
        </IconButton>
      </div>
      <div className="tabs" role="tablist" aria-label={tr("devices.detail.aria")}>
        <Button
          className={activeTab === "overview" ? "active" : ""}
          onClick={() => setActiveTab("overview")}
          role="tab"
          type="button"
        >
          {tr("devices.detail.overview")}
        </Button>
        <Button
          className={activeTab === "workspaces" ? "active" : ""}
          onClick={() => setActiveTab("workspaces")}
          role="tab"
          type="button"
        >
          {tr("devices.detail.workspaces", { count: workspaces })}
        </Button>
        <Button
          className={activeTab === "thin" ? "active" : ""}
          onClick={() => setActiveTab("thin")}
          role="tab"
          type="button"
        >
          {tr("devices.detail.thinClients", { count: thinClients })}
        </Button>
        <Button
          className={activeTab === "audit" ? "active" : ""}
          onClick={() => setActiveTab("audit")}
          role="tab"
          type="button"
        >
          {tr("nav.audit")}
        </Button>
      </div>

      {activeTab === "overview" ? (
        isEditing ? (
          <div className="detail-edit-form">
            <label>
              {tr("devices.detail.deviceName")}
              <input
                aria-label={tr("devices.detail.deviceName")}
                onChange={(event) => setEditName(event.target.value)}
                value={editName}
              />
            </label>
            <label>
              {tr("devices.detail.sshTarget")}
              <input
                aria-label={tr("devices.detail.sshTarget")}
                onChange={(event) => setEditTarget(event.target.value)}
                value={editTarget}
              />
            </label>
            <label>
              {tr("devices.auth.method")}
              <SegmentedControl
                options={[
                  { label: tr("devices.auth.password"), value: "password" },
                  { label: tr("devices.auth.shortKey"), value: "private_key" },
                ]}
                onChange={(value) => setEditAuthType(value as "password" | "private_key")}
                value={editAuthType}
              />
            </label>
            <label>
              {tr("devices.detail.newSecret")}
              <input
                aria-label={tr("devices.detail.newSecret")}
                onChange={(event) => setEditSecret(event.target.value)}
                placeholder={tr("devices.detail.keepSecret")}
                type={editAuthType === "password" ? "password" : "text"}
                value={editSecret}
              />
            </label>
            <label>
              {tr("devices.sudoPassword")}
              <input aria-label={tr("devices.sudoPassword")} type="password" autoComplete="new-password"
                placeholder={tr("devices.sudoKeep")}
                disabled={clearSudoPassword} value={editSudoPassword}
                onChange={(event) => setEditSudoPassword(event.target.value)} />
            </label>
            <label>
              <input type="checkbox" checked={clearSudoPassword}
                onChange={(event) => setClearSudoPassword(event.target.checked)} />
              {tr("devices.sudoClear")}
            </label>
            <div className="edit-actions">
              <Button disabled={isUpdating} onClick={saveEdit} type="button" variant="solid">
                {isUpdating ? tr("common.actions.saving") : tr("common.actions.save")}
              </Button>
              <Button onClick={() => setIsEditing(false)} type="button">
                {tr("common.actions.cancel")}
              </Button>
            </div>
          </div>
        ) : (
          <>
            <dl className="details">
              <dt>{tr("common.fields.hostname")}</dt>
              <dd>
                {selected.name} <Copy size={15} />
              </dd>
              <dt>{tr("common.fields.ipAddress")}</dt>
              <dd>
                {selected.host} <Copy size={15} />
              </dd>
              <dt>{tr("common.fields.user")}</dt>
              <dd>{selected.username}</dd>
              <dt>{tr("common.fields.port")}</dt>
              <dd>{selected.port}</dd>
              <dt>{tr("devices.detail.os")}</dt>
              <dd>Ubuntu 22.04 LTS</dd>
              <dt>{tr("common.fields.status")}</dt>
              <dd>
                <StatusPill status={selected.status} />
              </dd>
              <dt>{tr("devices.detail.sshReadiness")}</dt>
              <dd>
                <span className={`readiness-badge ${sshReadinessClass(selected.status)}`}>
                  {sshReadinessLabel(selected.status)}
                </span>
              </dd>
              <dt>{tr("devices.detail.mcpTools")}</dt>
              <dd>{sshMcpToolSummary(selected.status)}</dd>
              <dt>{tr("devices.detail.authMethod")}</dt>
              <dd>{selected.auth_type === "private_key" ? tr("devices.auth.key") : tr("devices.auth.password")}</dd>
              <dt>{tr("common.fields.directory")}</dt>
              <dd>/home/{selected.username}</dd>
              <dt>{tr("devices.detail.accessScope")}</dt>
              <dd>
                <span className="scope-chip">
                  {tr("devices.form.engineers")} <Copy size={14} />
                </span>
              </dd>
              <dt>{tr("devices.detail.ssoLinked")}</dt>
              <dd>
                <span className="linked">{tr("common.linked")}</span>
              </dd>
            </dl>
            <div className="recent-head">
              <h3>{tr("devices.detail.recentLogs")}</h3>
              <Button onClick={() => setActiveTab("audit")} type="button">
                {tr("common.actions.viewAll")}
              </Button>
            </div>
            <ConnectionLogList logs={logs} />
          </>
        )
      ) : null}

      {activeTab === "workspaces" ? (
        <DataNotice
          description={tr("devices.detail.workspaceDescription")}
          title={workspaces > 0 ? tr("devices.detail.workspaceCount", { count: workspaces }) : tr("devices.detail.workspaceNone")}
        />
      ) : null}

      {activeTab === "thin" ? (
        <DataNotice
          description={tr("devices.detail.thinDescription")}
          title={thinClients > 0 ? tr("devices.detail.thinCount", { count: thinClients }) : tr("devices.detail.thinNone")}
        />
      ) : null}

      {activeTab === "audit" ? (
        <>
          <div className="recent-head no-border">
            <h3>{tr("devices.detail.audit")}</h3>
          </div>
          <ConnectionLogList logs={logs} />
        </>
      ) : null}

      <div className="detail-actions">
        <Button disabled={isTesting} onClick={() => onTestConnection(selected.id)} type="button">
          <RefreshCw size={17} /> {isTesting ? tr("common.actions.testing") : tr("devices.detail.testConnection")}
        </Button>
        <Button
          onClick={() => {
            setActiveTab("overview");
            setIsEditing(true);
          }}
          type="button"
        >
          <Edit3 size={17} /> {tr("common.actions.edit")}
        </Button>
        <Button disabled={isDeleting} onClick={() => setShowDeleteConfirm(true)} variant="danger" type="button">
          <Trash2 size={17} /> {tr("common.actions.delete")}
        </Button>
      </div>

      {showDeleteConfirm ? (
        <div className="modal-backdrop" role="presentation">
          <div aria-modal="true" className="confirm-modal" role="dialog" aria-labelledby="delete-device-title">
            <h3 id="delete-device-title">{tr("devices.detail.deleteTitle")}</h3>
            <p>
              {tr("devices.detail.deleteDescription", { name: selected.name })}
            </p>
            <div className="confirm-actions">
              <Button onClick={() => setShowDeleteConfirm(false)} type="button">
                {tr("common.actions.cancel")}
              </Button>
              <Button
                disabled={isDeleting}
                onClick={() => {
                  onDelete(selected.id);
                  setShowDeleteConfirm(false);
                }}
                type="button"
                variant="danger"
              >
                {isDeleting ? tr("devices.detail.deleting") : tr("devices.detail.deleteDevice")}
              </Button>
            </div>
          </div>
        </div>
      ) : null}
    </aside>
  );
}

type ConnectionLog = {
  actor: string;
  label: string;
  status: string;
  time: string;
};

function ConnectionLogList({ logs }: { logs: ConnectionLog[] }) {
  return (
    <div className="log-list">
      {logs.map((item) => (
        <div className="log-row" key={`${item.time}-${item.label}`}>
          {item.status === "bad" ? (
            <X className="log-bad" size={16} />
          ) : (
            <CheckCircle2 className="log-good" size={16} />
          )}
          <span>{item.time}</span>
          <strong>{item.label}</strong>
          <span>{item.actor}</span>
        </div>
      ))}
    </div>
  );
}
