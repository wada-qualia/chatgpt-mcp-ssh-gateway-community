import {
  Bell,
  Box,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  Edit3,
  Filter,
  Folder,
  FolderOpen,
  FolderPlus,
  HelpCircle,
  List,
  ListTree,
  Pencil,
  Tags,
  Laptop,
  Menu,
  MoreVertical,
  PauseCircle,
  PlayCircle,
  Plus,
  RefreshCw,
  Search,
  Server,
  Trash2,
  X,
} from "lucide-react";
import { Fragment, useEffect, useState } from "react";
import type { LucideIcon } from "lucide-react";
import { DataNotice, TableNoticeRow } from "./notices";
import { sshReadinessClass, sshReadinessLabel } from "./deviceReadiness";
import { tr } from "./translation";
import {
  Button,
  CommandBox,
  IconButton,
  ResourceCard,
  SearchField,
  SegmentedControl,
  StatusPill,
  TableFrame,
} from "@gateway/ui";

export type GatewayNavItem = {
  id: string;
  label: string;
  icon: LucideIcon;
};

export type GatewayUserSummary = {
  email: string | null;
  username: string;
};

export type GatewayDevice = {
  auth_type: string;
  host: string;
  id: string;
  name: string;
  port: number;
  status: string;
  username: string;
};

export type GatewayWorkspace = {
  container_id?: string | null;
  description?: string | null;
  id: string;
  image: string;
  name: string;
  status: string;
};

export type GatewayThinClient = {
  directory: string;
  hostname: string;
  id: string;
  meta?: {
    labels?: Record<string, string>;
  } & Record<string, unknown>;
  status: string;
};

export type GatewayAccessGrant = {
  grantee_subject: string;
  id: string;
  resource_id: string;
  resource_type: string;
  scopes: string[];
  status: string;
};

export type GatewayAuditEvent = {
  actor_subject: string;
  created_at: string;
  event_type: string;
  id: string;
  status: string;
};

export type GatewayCommandOutputLine = {
  agent_requested: boolean;
  auto_sent: boolean;
  line: number;
  stream: string;
  text: string;
  timestamp: string | null;
};

export type GatewayCommandSession = {
  chat_context_id?: string | null;
  command: string;
  completed_at: string | null;
  cwd: string;
  exit_code: number | null;
  id: string;
  line_count: number;
  meta?: Record<string, unknown>;
  name: string | null;
  origin: string;
  resource_id?: string | null;
  status: string;
  updated_at: string;
};

export type GatewayCommandSessionOutput = {
  end_line: number;
  lines: GatewayCommandOutputLine[];
  session_id: string;
  start_line: number;
  total_lines: number;
};

export type GatewayAgentToolCall = {
  arguments: Record<string, unknown>;
  chat_context_id?: string | null;
  completed_at: string | null;
  created_at: string;
  error: string | null;
  id: string;
  status: string;
  tool_name: string;
};

export type GatewayFileChangeDiffLine = {
  kind: "context" | "delete" | "insert";
  text: string;
};

export type GatewayFileChangeDiffHunk = {
  old_count: number;
  old_start: number;
  new_count: number;
  new_start: number;
  lines: GatewayFileChangeDiffLine[];
};

export type GatewayFileChangeDiff = {
  added_lines: number;
  format: string;
  hunks: GatewayFileChangeDiffHunk[];
  reason?: string | null;
  removed_lines: number;
  suppressed: boolean;
  truncated: boolean;
};

export type GatewayFileChange = {
  added_lines: number;
  chat_context_id?: string | null;
  bytes_after: number;
  bytes_before: number;
  created_at: string;
  diff_json: GatewayFileChangeDiff;
  id: string;
  operation: string;
  origin: string;
  path: string;
  removed_lines: number;
  replacements: number;
  resource_id: string | null;
  suppressed: boolean;
  tool_call_id: string | null;
  truncated: boolean;
};

export type GatewayChatContextSummary = {
  title: string | null;
  model_id: string | null;
  alias_expires_at: string | null;
  bound: boolean;
  chat_context: string | null;
  command_session_count: number;
  context_id: string;
  created_at: string;
  file_change_count: number;
  generation: number;
  host_kind: string;
  last_seen_at: string;
  project_ref: string | null;
  state: string;
  tool_call_count: number;
  updated_at: string;
};

export type GatewayDataStateProps = {
  emptyMessage?: string;
  errorMessage?: string | null;
  isLoading?: boolean;
};

export function GatewaySidebar({
  active,
  items,
  onSelect,
}: {
  active: string;
  items: GatewayNavItem[];
  onSelect: (id: string) => void;
}) {
  return (
    <aside className="sidebar">
      <div className="brand-row">
        <strong>{tr("brand")}</strong>
      </div>
      <nav>
        {items.map((item) => {
          const Icon = item.icon;
          return (
            <Button
              key={item.id}
              className={`nav-item ${active === item.id ? "active" : ""}`}
              onClick={() => onSelect(item.id)}
              type="button"
            >
              <Icon size={20} />
              <span>{item.label}</span>
            </Button>
          );
        })}
      </nav>
      <Button className="collapse-button" type="button">
        <ChevronLeft size={18} />
        <span>{tr("nav.collapse")}</span>
      </Button>
    </aside>
  );
}

export function GatewayTopbar({
  errorMessage,
  isLoading = false,
  user,
}: {
  errorMessage?: string | null;
  isLoading?: boolean;
  user?: GatewayUserSummary;
}) {
  const username = isLoading
    ? tr("auth.loadingUser")
    : (user?.username ?? tr("auth.noSession"));
  const nextPath = typeof window === "undefined" ? "/" : window.location.pathname;
  return (
    <header className="topbar">
      {!isLoading && !user ? (
        <a className="login-link" href={`/auth/login?next=${encodeURIComponent(nextPath)}`}>
          {tr("auth.signIn")}
        </a>
      ) : null}
      <div className="avatar">{username.slice(0, 2).toUpperCase()}</div>
      <div className="user-block">
        <strong>{username}</strong>
        <span>{errorMessage ?? user?.email ?? tr("auth.noEmail")}</span>
      </div>
    </header>
  );
}

export function DeviceTable({
  devices,
  emptyMessage = tr("devices.empty"),
  errorMessage,
  isDeleting = false,
  isLoading = false,
  isTesting = false,
  groups,
  groupsLoading = false,
  groupsUnavailable = false,
  onCreateGroup,
  onEditGroup,
  onManageDeviceGroups,
  onRefresh,
  onDelete,
  onSearch,
  onSelect,
  onTestConnection,
  search,
  selectedId,
  total,
}: {
  devices: GatewayDevice[];
} & GatewayDataStateProps & {
    groups?: Array<{ id: string; name: string; description: string | null; device_ids: string[] }>;
    groupsLoading?: boolean;
    groupsUnavailable?: boolean;
    onCreateGroup?: () => void;
    onEditGroup?: (id: string) => void;
    onManageDeviceGroups?: (deviceId: string) => void;
    onRefresh?: () => void;
    isDeleting?: boolean;
    isTesting?: boolean;
    onDelete: (id: string) => void;
    onSearch: (value: string) => void;
    onSelect: (id: string) => void;
    onTestConnection: (id: string) => void;
    search: string;
    selectedId?: string;
    total: number;
  }) {
  const rowsPerPage = 10;
  const [currentPage, setCurrentPage] = useState(1);
  const [openMenuId, setOpenMenuId] = useState("");
  const [displayMode, setDisplayMode] = useState<"tree" | "list">("tree");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const treeView = groups !== undefined && displayMode === "tree" && !groupsUnavailable;
  const groupedIds = new Set((groups ?? []).flatMap((group) => group.device_ids));
  const groupedRows = [
    ...(groups ?? []).map((group) => ({
      id: group.id,
      name: group.name,
      description: group.description,
      memberCount: group.device_ids.length,
      rows: devices.filter((device) => group.device_ids.includes(device.id)),
      isVirtual: false,
    })),
    ...(() => {
      const ungrouped = devices.filter((device) => !groupedIds.has(device.id));
      return ungrouped.length ? [{
        id: "__ungrouped__", name: tr("devices.groups.ungrouped", { defaultValue: "Ungrouped" }),
        description: null, memberCount: ungrouped.length, rows: ungrouped, isVirtual: true,
      }] : [];
    })(),
  ];
  const pageCount = Math.max(1, Math.ceil(devices.length / rowsPerPage));
  const safeCurrentPage = Math.min(currentPage, pageCount);
  const pageStartIndex = devices.length === 0 ? 0 : (safeCurrentPage - 1) * rowsPerPage;
  const pageEndIndex = Math.min(pageStartIndex + rowsPerPage, devices.length);
  const pagedDevices = devices.slice(pageStartIndex, pageEndIndex);
  const rangeStart = devices.length === 0 ? 0 : pageStartIndex + 1;
  const rangeEnd = pageEndIndex;

  useEffect(() => {
    setCurrentPage((page) => Math.min(Math.max(page, 1), pageCount));
  }, [pageCount]);

  useEffect(() => {
    if (!openMenuId) return;
    const closeMenu = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Element && target.closest(`[data-device-actions="${openMenuId}"]`)) return;
      setOpenMenuId("");
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenMenuId("");
    };
    document.addEventListener("pointerdown", closeMenu);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeMenu);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [openMenuId]);

  const renderDeviceRow = (device: GatewayDevice, rowKey: string, nested = false) => (
    <tr
                  key={rowKey}
                  className={`${selectedId === device.id ? "selected" : ""} ${nested ? "device-tree-leaf" : ""}`}
                  onClick={() => onSelect(device.id)}
                >
                  <td className="check-cell">
                    <input
                      type="checkbox"
                      checked={selectedId === device.id}
                      readOnly
                      aria-label={tr("devices.select", { name: device.name })}
                    />
                  </td>
                  <td>
                    <StatusPill status={device.status} />
                  </td>
                  <td>
  <div className={`device-tree-name ${nested ? "is-nested" : ""}`}>
    {nested ? <span className="device-tree-connector" aria-hidden="true" /> : null}
    <span className="device-tree-label">{device.name}</span>
    {onManageDeviceGroups ? (
      <Button
        aria-label={`Assign groups for ${device.name}`}
        className="device-tree-assign"
        onClick={(event) => { event.stopPropagation(); onManageDeviceGroups(device.id); }}
        type="button"
      ><Tags size={14} /> {tr("devices.groups.assign", { defaultValue: "Groups" })}</Button>
    ) : null}
  </div>
</td>
                  <td>{device.username}</td>
                  <td>{device.host}</td>
                  <td>
                    {device.auth_type === "private_key"
                      ? tr("devices.auth.key")
                      : tr("devices.auth.password")}
                  </td>
                  <td>
                    <span className={`readiness-badge ${sshReadinessClass(device.status)}`}>
                      {sshReadinessLabel(device.status)}
                    </span>
                  </td>
                  <td>{tr("devices.lastSeenTwoMinutes")}</td>
                  <td>
                    <span className="linked">{tr("common.linked")}</span>
                  </td>
                  <td className="menu-cell">
                    <div className="device-actions" data-device-actions={rowKey}>
                      <IconButton
                        aria-expanded={openMenuId === rowKey}
                        aria-haspopup="menu"
                        aria-label={tr("devices.actions.openMenu", { name: device.name })}
                        className="device-actions-trigger"
                        onClick={(event) => {
                          event.stopPropagation();
                          setOpenMenuId((current) => current === rowKey ? "" : rowKey);
                        }}
                        type="button"
                      >
                        <MoreVertical size={18} />
                      </IconButton>
                      {openMenuId === rowKey ? (
                        <div className="device-actions-menu" role="menu">
  {onManageDeviceGroups ? (
    <Button onClick={(event) => {
      event.stopPropagation();
      onManageDeviceGroups(device.id);
      setOpenMenuId("");
    }} role="menuitem" type="button">
      <Tags size={16} /> {tr("devices.groups.assign", { defaultValue: "Groups" })}
    </Button>
  ) : null}
                          <Button
                            onClick={(event) => {
                              event.stopPropagation();
                              onSelect(device.id);
                              setOpenMenuId("");
                            }}
                            role="menuitem"
                            type="button"
                          >
                            <Server size={16} /> {tr("devices.actions.details")}
                          </Button>
                          <Button
                            disabled={isTesting}
                            onClick={(event) => {
                              event.stopPropagation();
                              onSelect(device.id);
                              onTestConnection(device.id);
                              setOpenMenuId("");
                            }}
                            role="menuitem"
                            type="button"
                          >
                            <RefreshCw size={16} /> {tr("devices.detail.testConnection")}
                          </Button>
                          <Button
                            className="device-actions-delete"
                            disabled={isDeleting}
                            onClick={(event) => {
                              event.stopPropagation();
                              if (window.confirm(tr("devices.detail.deleteDescription", { name: device.name }))) {
                                onDelete(device.id);
                                setOpenMenuId("");
                              }
                            }}
                            role="menuitem"
                            type="button"
                          >
                            <Trash2 size={16} /> {tr("common.actions.delete")}
                          </Button>
                        </div>
                      ) : null}
                    </div>
                  </td>
                </tr>
  );


  return (
    <>
      <div className="list-controls">
        <SearchField
          icon={<Search size={18} />}
          onChange={onSearch}
          placeholder={tr("devices.search")}
          value={search}
        />
        <Button type="button">
          <Filter size={18} /> {tr("devices.filters")}
        </Button>
        {groups !== undefined ? (
          <div className="device-tree-view-switch" role="group" aria-label="Device display mode">
            <Button aria-pressed={displayMode === "tree"} className={displayMode === "tree" ? "active" : ""} disabled={groupsUnavailable} onClick={() => setDisplayMode("tree")} type="button"><ListTree size={16} />{tr("devices.groups.treeView", { defaultValue: "Groups" })}</Button>
            <Button aria-pressed={displayMode === "list"} className={displayMode === "list" ? "active" : ""} onClick={() => setDisplayMode("list")} type="button"><List size={16} />{tr("devices.groups.listView", { defaultValue: "List" })}</Button>
          </div>
        ) : null}
        <span className="spacer" />
        <span className="muted">{tr("devices.count", { count: total })}</span>
        {onCreateGroup ? <Button className="device-tree-new-group" onClick={onCreateGroup} type="button" variant="solid"><FolderPlus size={16} />{tr("devices.groups.create", { defaultValue: "New group" })}</Button> : null}
        <IconButton aria-label={tr("common.actions.refresh")} onClick={onRefresh} type="button"><RefreshCw size={18} /></IconButton>
      </div>
      <TableFrame className="device-table-frame device-tree-frame">
        <table>
          <thead>
            <tr>
              <th className="check-cell">
                <input type="checkbox" aria-label={tr("devices.selectAll")} />
              </th>
              <th>{tr("common.fields.status")}</th>
              <th>{tr("common.fields.hostname")}</th>
              <th>{tr("common.fields.user")}</th>
              <th>{tr("common.fields.ipAddress")}</th>
              <th>{tr("common.fields.auth")}</th>
              <th>{tr("devices.table.sshReady")}</th>
              <th>{tr("devices.table.lastSeen")}</th>
              <th>{tr("devices.table.ssoLinked")}</th>
              <th className="menu-cell" />
            </tr>
          </thead>
          <tbody>
            {isLoading || (treeView && groupsLoading) ? (
              <TableNoticeRow colSpan={10} state="loading" title={tr("devices.loading")} />
            ) : errorMessage ? (
              <TableNoticeRow colSpan={10} state="error" title={tr("devices.unavailable")} description={errorMessage} />
            ) : treeView ? (
              groupedRows.length === 0 ? (
                <TableNoticeRow colSpan={10} state="empty" title={emptyMessage} />
              ) : groupedRows.map((group) => (
                <Fragment key={group.id}>
                  <tr className={`device-tree-group-row ${group.isVirtual ? "is-ungrouped" : ""}`}>
                    <td colSpan={10} className="device-tree-group-cell">
                      <div className="device-tree-group-content">
                        <button
                          aria-expanded={!collapsed[group.id]}
                          className="device-tree-group-toggle"
                          onClick={() => setCollapsed((previous) => ({ ...previous, [group.id]: !previous[group.id] }))}
                          type="button"
                        >
                          {collapsed[group.id] ? <ChevronRight size={16} /> : <ChevronDown size={16} />}
                          <span className="device-tree-folder">{collapsed[group.id] ? <Folder size={18} /> : <FolderOpen size={18} />}</span>
                          <strong>{group.name}</strong>
                          <span className="device-tree-count">{group.memberCount}</span>
                          {group.description ? <span className="device-tree-group-description">{group.description}</span> : null}
                        </button>
                        {!group.isVirtual && onEditGroup ? (
                          <IconButton aria-label={`Edit group ${group.name}`} className="device-tree-edit-group" onClick={() => onEditGroup(group.id)} type="button"><Pencil size={16} /></IconButton>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                  {!collapsed[group.id] ? (
                    group.rows.length
                      ? group.rows.map((device) => renderDeviceRow(device, `${group.id}:${device.id}`, true))
                      : <tr className="device-tree-empty-group"><td colSpan={10}>{tr("devices.groups.empty", { defaultValue: "No matching devices in this group" })}</td></tr>
                  ) : null}
                </Fragment>
              ))
            ) : devices.length === 0 ? (
              <TableNoticeRow colSpan={10} state="empty" title={emptyMessage} />
            ) : (
              pagedDevices.map((device) => renderDeviceRow(device, device.id))
            )}
          </tbody>
        </table>
      </TableFrame>
      {treeView ? (
        <div className="device-tree-footer">
          <span>{tr("devices.count", { count: total })} · {groups?.length ?? 0} {tr("devices.groups.groupsLabel", { defaultValue: "groups" })}</span>
          <span>{tr("devices.groups.multiHint", { defaultValue: "Devices can appear in multiple groups" })}</span>
        </div>
      ) : (
      <div className="pager">
        <span>{tr("common.rowsPerPage")}</span>
        <Button type="button">
          10 <ChevronDown size={14} />
        </Button>
        <span className="spacer" />
        <span>
          {tr("common.range", { start: rangeStart, end: rangeEnd, total: devices.length })}
        </span>
        <IconButton
          aria-label={tr("common.previousPage")}
          disabled={safeCurrentPage <= 1}
          onClick={() => setCurrentPage((page) => Math.max(1, page - 1))}
        >
          <ChevronLeft size={16} />
        </IconButton>
        {Array.from({ length: pageCount }, (_, index) => {
          const page = index + 1;
          return (
            <Button
              className={`page ${page === safeCurrentPage ? "active" : ""}`}
              key={page}
              onClick={() => setCurrentPage(page)}
              type="button"
            >
              {page}
            </Button>
          );
        })}
        <IconButton
          aria-label={tr("common.nextPage")}
          disabled={safeCurrentPage >= pageCount}
          onClick={() => setCurrentPage((page) => Math.min(pageCount, page + 1))}
        >
          <ChevronRight size={16} />
        </IconButton>
      </div>
      )}
    </>
  );
}

export function DeviceForm({
  sudoPassword,
  setSudoPassword,
  authType,
  onCreate,
  secret,
  setAuthType,
  setSecret,
  setTarget,
  target,
}: {
  sudoPassword: string;
  setSudoPassword: (value: string) => void;
  authType: "password" | "private_key";
  onCreate: () => void;
  secret: string;
  setAuthType: (value: "password" | "private_key") => void;
  setSecret: (value: string) => void;
  setTarget: (value: string) => void;
  target: string;
}) {
  return (
    <div className="inline-panel">
      <div className="panel-heading">
        <h2>{tr("devices.form.title")}</h2>
        <IconButton aria-label={tr("devices.form.close")}>
          <X size={18} />
        </IconButton>
      </div>
      <div className="form-grid">
        <label>
          user@host
          <input
            placeholder="user@host:22"
            value={target}
            onChange={(event) => setTarget(event.target.value)}
          />
        </label>
        <label>
          {tr("devices.form.secret")}
          <input
            value={secret}
            onChange={(event) => setSecret(event.target.value)}
            placeholder={authType === "password" ? tr("devices.auth.password") : tr("devices.form.privateKey")}
            type="password"
          />
        </label>
        <label>
          {tr("devices.auth.method")}
          <SegmentedControl
            onChange={setAuthType}
            options={[
              { label: tr("devices.auth.password"), value: "password" },
              { label: tr("devices.auth.shortKey"), value: "private_key" },
            ]}
            value={authType}
          />
        </label>
        <label>
          {tr("devices.sudoOptional")}
          <input type="password" autoComplete="new-password" value={sudoPassword}
            onChange={(event) => setSudoPassword(event.target.value)} />
          <small>{tr("devices.sudoHint")}</small>
        </label>
        <label>
          {tr("common.fields.directory")}
          <input placeholder="/home/user" />
        </label>
        <label>
          {tr("devices.form.accessScope")}
          <select defaultValue="engineers">
            <option value="engineers">{tr("devices.form.engineers")}</option>
            <option value="chatgpt">{tr("devices.form.connector")}</option>
          </select>
        </label>
        <div className="form-actions">
          <Button type="button">{tr("common.actions.cancel")}</Button>
          <Button variant="solid" onClick={onCreate} type="button">
            {tr("devices.form.add")}
          </Button>
        </div>
      </div>
    </div>
  );
}

export { DeviceDetailPanel } from "./deviceDetailPanel";

export function DockerWorkspaceGrid({
  editDescription,
  editName,
  editingWorkspaceId,
  emptyMessage = tr("workspaces.empty"),
  errorMessage,
  isLoading = false,
  onBeginEdit,
  onCancelEdit,
  onClone,
  onDelete,
  onEditDescription,
  onEditName,
  onSaveEdit,
  onStart,
  onStop,
  workspaces,
}: {
  editDescription: string;
  editName: string;
  editingWorkspaceId?: string;
  onBeginEdit: (workspace: GatewayWorkspace) => void;
  onCancelEdit: () => void;
  onClone: (workspaceId: string) => void;
  onDelete: (workspaceId: string) => void;
  onEditDescription: (value: string) => void;
  onEditName: (value: string) => void;
  onSaveEdit: (workspaceId: string) => void;
  onStart: (workspaceId: string) => void;
  onStop: (workspaceId: string) => void;
  workspaces: GatewayWorkspace[];
} & GatewayDataStateProps) {
  if (isLoading) {
    return <DataNotice state="loading" title={tr("workspaces.loading")} />;
  }
  if (errorMessage) {
    return (
      <DataNotice
        description={errorMessage}
        state="error"
        title={tr("workspaces.unavailable")}
      />
    );
  }
  if (workspaces.length === 0) {
    return <DataNotice title={emptyMessage} />;
  }
  return (
    <div className="cards-grid">
      {workspaces.map((workspace) => {
        const isRunning = workspace.status === "running";
        const isEditing = editingWorkspaceId === workspace.id;
        return (
          <ResourceCard key={workspace.id}>
            <Box size={22} />
            {isEditing ? (
              <input
                aria-label={tr("workspaces.name")}
                className="workspace-title-input"
                onChange={(event) => onEditName(event.target.value)}
                value={editName}
              />
            ) : (
              <h2>{workspace.name}</h2>
            )}
            <p>{workspace.image}</p>
            {isEditing ? (
              <textarea
                aria-label={tr("workspaces.description")}
                className="workspace-description-input"
                onChange={(event) => onEditDescription(event.target.value)}
                placeholder={tr("workspaces.optionalDescription")}
                rows={3}
                value={editDescription}
              />
            ) : workspace.description ? (
              <p className="workspace-description">{workspace.description}</p>
            ) : null}
            {workspace.container_id ? (
              <p className="resource-meta">
                {workspace.container_id.slice(0, 12)}
              </p>
            ) : null}
            <StatusPill status={workspace.status} />
            <div className={`workspace-actions ${isEditing ? "editing" : ""}`}>
              {isEditing ? (
                <>
                  <Button
                    onClick={() => onSaveEdit(workspace.id)}
                    type="button"
                    variant="solid"
                  >
                    {tr("common.actions.save")}
                  </Button>
                  <Button onClick={onCancelEdit} type="button">
                    {tr("common.actions.cancel")}
                  </Button>
                </>
              ) : (
                <>
                  <Button onClick={() => onBeginEdit(workspace)} type="button">
                    <Edit3 size={16} /> {tr("common.actions.edit")}
                  </Button>
                  <Button onClick={() => onClone(workspace.id)} type="button">
                    <Copy size={16} /> {tr("common.actions.clone")}
                  </Button>
                  {isRunning ? (
                    <Button onClick={() => onStop(workspace.id)} type="button">
                      <PauseCircle size={16} /> {tr("common.actions.freeze")}
                    </Button>
                  ) : (
                    <Button onClick={() => onStart(workspace.id)} type="button">
                      <PlayCircle size={16} /> {tr("common.actions.resume")}
                    </Button>
                  )}
                  <Button
                    onClick={() => onDelete(workspace.id)}
                    type="button"
                    variant="danger"
                  >
                    <Trash2 size={16} /> {tr("common.actions.delete")}
                  </Button>
                </>
              )}
            </div>
          </ResourceCard>
        );
      })}
    </div>
  );
}

export function ThinClientPanel({
  clientCommand,
  emptyMessage = tr("thinClients.empty"),
  errorMessage,
  isLoading = false,
  onDelete,
  thinClients,
}: {
  clientCommand: string;
  onDelete: (clientId: string) => void;
  thinClients: GatewayThinClient[];
} & GatewayDataStateProps) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">(
    "idle",
  );
  const copyLabel =
    copyState === "copied"
      ? tr("common.actions.copied")
      : copyState === "failed"
        ? tr("common.actions.copyFailed")
        : tr("common.actions.copy");

  async function copyClientCommand() {
    try {
      await copyTextToClipboard(clientCommand);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  }

  return (
    <>
      <div className="command-panel">
        <div className="command-panel-head">
          <strong>{tr("thinClients.installCommand")}</strong>
          <Button
            aria-label={tr("thinClients.copyCommand", { action: copyLabel })}
            onClick={copyClientCommand}
            type="button"
          >
            <Copy size={16} /> {copyLabel}
          </Button>
        </div>
        <CommandBox selectable>{clientCommand}</CommandBox>
      </div>
      {isLoading ? (
        <DataNotice state="loading" title={tr("thinClients.loading")} />
      ) : errorMessage ? (
        <DataNotice
          description={errorMessage}
          state="error"
          title={tr("thinClients.unavailable")}
        />
      ) : thinClients.length === 0 ? (
        <DataNotice title={emptyMessage} />
      ) : (
        <div className="cards-grid">
          {thinClients.map((client) => {
            const version = client.meta?.labels?.version;
            return (
              <ResourceCard key={client.id}>
                <Laptop size={22} />
                <h2>{client.hostname}</h2>
                <p>{client.directory}</p>
                {version ? (
                  <p className="resource-meta">gateway-cli {version}</p>
                ) : null}
                <StatusPill status={client.status} />
                <div className="workspace-actions">
                  <Button
                    aria-label={tr("thinClients.deleteClient", { hostname: client.hostname })}
                    onClick={() => onDelete(client.id)}
                    type="button"
                    variant="danger"
                  >
                    <Trash2 size={16} /> {tr("common.actions.delete")}
                  </Button>
                </div>
              </ResourceCard>
            );
          })}
        </div>
      )}
    </>
  );
}

async function copyTextToClipboard(text: string) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
  } catch {
    // Fall back below for browser contexts that expose Clipboard API but deny it.
  }

  const textArea = document.createElement("textarea");
  textArea.value = text;
  textArea.setAttribute("readonly", "");
  textArea.style.left = "-9999px";
  textArea.style.position = "fixed";
  textArea.style.top = "0";
  document.body.appendChild(textArea);
  textArea.focus();
  textArea.select();
  const copied = document.execCommand("copy");
  textArea.remove();
  if (!copied) {
    throw new Error("Copy command was rejected.");
  }
}

export function AccessGrantsTable({
  emptyMessage = tr("access.empty"),
  errorMessage,
  isLoading = false,
  grants,
}: {
  grants: GatewayAccessGrant[];
} & GatewayDataStateProps) {
  return (
    <TableFrame compact>
      <table>
        <thead>
          <tr>
            <th>{tr("access.grantee")}</th>
            <th>{tr("common.fields.resource")}</th>
            <th>{tr("common.fields.scopes")}</th>
            <th>{tr("common.fields.status")}</th>
          </tr>
        </thead>
        <tbody>
          {isLoading ? (
            <TableNoticeRow
              colSpan={4}
              state="loading"
              title={tr("access.loading")}
            />
          ) : errorMessage ? (
            <TableNoticeRow
              colSpan={4}
              state="error"
              title={tr("access.unavailable")}
              description={errorMessage}
            />
          ) : grants.length === 0 ? (
            <TableNoticeRow colSpan={4} state="empty" title={emptyMessage} />
          ) : (
            grants.map((grant) => (
              <tr key={grant.id}>
                <td>{grant.grantee_subject}</td>
                <td>
                  {grant.resource_type}:{grant.resource_id}
                </td>
                <td>{grant.scopes.join(", ")}</td>
                <td>
                  <StatusPill status={grant.status} />
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </TableFrame>
  );
}

export function AuditEventsTable({
  audit,
  emptyMessage = tr("audit.empty"),
  errorMessage,
  isLoading = false,
}: {
  audit: GatewayAuditEvent[];
} & GatewayDataStateProps) {
  return (
    <TableFrame compact>
      <table>
        <thead>
          <tr>
            <th>{tr("common.fields.time")}</th>
            <th>{tr("common.fields.event")}</th>
            <th>{tr("common.fields.actor")}</th>
            <th>{tr("common.fields.status")}</th>
          </tr>
        </thead>
        <tbody>
          {isLoading ? (
            <TableNoticeRow
              colSpan={4}
              state="loading"
              title={tr("audit.loading")}
            />
          ) : errorMessage ? (
            <TableNoticeRow
              colSpan={4}
              state="error"
              title={tr("audit.unavailable")}
              description={errorMessage}
            />
          ) : audit.length === 0 ? (
            <TableNoticeRow colSpan={4} state="empty" title={emptyMessage} />
          ) : (
            audit.map((event) => (
              <tr key={event.id}>
                <td>{new Date(event.created_at).toLocaleTimeString()}</td>
                <td>{event.event_type}</td>
                <td>{event.actor_subject}</td>
                <td>
                  <StatusPill status={event.status} />
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </TableFrame>
  );
}

export { MonitoringSessionsPanel } from "./monitoringSessions";
