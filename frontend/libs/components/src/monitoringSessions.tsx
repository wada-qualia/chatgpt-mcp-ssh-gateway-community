import { ChevronLeft, ChevronRight, PauseCircle, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Button, IconButton, StatusPill, TableFrame } from "@gateway/ui";
import type {
  GatewayAgentToolCall,
  GatewayChatContextSummary,
  GatewayCommandSession,
  GatewayCommandSessionOutput,
  GatewayDataStateProps,
  GatewayFileChange,
  GatewayFileChangeDiffLine,
} from "./index";
import { DataNotice, TableNoticeRow } from "./notices";
import { tr } from "./translation";

export function MonitoringSessionsPanel({
  chatContexts,
  emptyMessage = tr("monitoring.empty"),
  errorMessage,
  fileChanges,
  fileChangesErrorMessage,
  fileChangesIsLoading = false,
  isLoading = false,
  onForceTerminate,
  onSelect,
  onTerminate,
  output,
  outputErrorMessage,
  outputIsLoading = false,
  selectedId,
  sessions,
  toolCalls,
}: {
  chatContexts: GatewayChatContextSummary[];
  fileChanges: GatewayFileChange[];
  fileChangesErrorMessage?: string | null;
  fileChangesIsLoading?: boolean;
  onForceTerminate: (sessionId: string) => void;
  onSelect: (sessionId: string) => void;
  onTerminate: (sessionId: string) => void;
  output?: GatewayCommandSessionOutput;
  outputErrorMessage?: string | null;
  outputIsLoading?: boolean;
  selectedId?: string;
  sessions: GatewayCommandSession[];
  toolCalls: GatewayAgentToolCall[];
} & GatewayDataStateProps) {
  const [chatContextFilter, setChatContextFilter] = useState("all");
  const filteredSessions = sessions.filter((session) =>
    chatContextFilter === "all"
      ? true
      : chatContextFilter === "unscoped"
        ? !session.chat_context_id
        : session.chat_context_id === chatContextFilter,
  );
  const filteredFileChanges = fileChanges.filter((change) =>
    chatContextFilter === "all"
      ? true
      : chatContextFilter === "unscoped"
        ? !change.chat_context_id
        : change.chat_context_id === chatContextFilter,
  );
  const selected = selectedId
    ? filteredSessions.find((session) => session.id === selectedId)
    : undefined;
  const rowsPerPage = 10;
  const [page, setPage] = useState(1);
  const totalPages = Math.max(1, Math.ceil(filteredSessions.length / rowsPerPage));
  const safePage = Math.min(page, totalPages);
  const pageStart = filteredSessions.length === 0 ? 0 : (safePage - 1) * rowsPerPage;
  const pageEnd = Math.min(pageStart + rowsPerPage, filteredSessions.length);
  const visibleSessions = filteredSessions.slice(pageStart, pageEnd);

  useEffect(() => {
    setPage((current) => Math.min(Math.max(current, 1), totalPages));
  }, [totalPages]);

  return (
    <div className={`monitoring-layout ${selected ? "has-selected-session" : ""}`}>
      <div className="monitoring-main-column">
        <div className="monitoring-sessions-panel">
          <div className="monitoring-panel-title">
            <div>
              <strong>{tr("monitoring.sessions")}</strong>
              <span className="muted">{tr("monitoring.sessionCount", { count: filteredSessions.length })}</span>
            </div>
            <label className="monitoring-chat-filter">
              <span>{tr("monitoring.chatFilter")}</span>
              <select value={chatContextFilter} onChange={(event) => { setChatContextFilter(event.target.value); setPage(1); }}>
                <option value="all">{tr("monitoring.allChats")}</option>
                {chatContexts.map((context) => (
                  <option key={context.context_id} value={context.context_id}>
                    {context.title || (context.chat_context ? "#" + context.chat_context : tr("chats.untitled"))} {context.model_id ? "· " + context.model_id : ""}
                  </option>
                ))}
                <option value="unscoped">{tr("monitoring.unscoped")}</option>
              </select>
            </label>
          </div>
          <TableFrame compact>
            <table>
              <thead>
                <tr>
                  <th>{tr("common.fields.status")}</th>
                  <th>{tr("common.fields.origin")}</th>
                  <th>{tr("common.fields.resource")}</th>
                  <th>{tr("monitoring.chat")}</th>
                  <th>{tr("common.fields.command")}</th>
                  <th>{tr("common.fields.lines")}</th>
                  <th>{tr("common.fields.updated")}</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {isLoading ? (
                  <TableNoticeRow colSpan={8} state="loading" title={tr("monitoring.loadingSessions")} />
                ) : errorMessage ? (
                  <TableNoticeRow colSpan={8} state="error" title={tr("monitoring.sessionsUnavailable")} description={errorMessage} />
                ) : filteredSessions.length === 0 ? (
                  <TableNoticeRow colSpan={8} state="empty" title={emptyMessage} />
                ) : (
                  visibleSessions.map((session) => (
                    <tr
                      className={session.id === selected?.id ? "selected-row" : ""}
                      key={session.id}
                      onClick={() => onSelect(session.id)}
                    >
                      <td><StatusPill status={session.status} /></td>
                      <td>
                        <span className={`origin-badge ${originBadgeClass(session.origin)}`}>
                          {originLabel(session.origin)}
                        </span>
                      </td>
                      <td className="resource-cell">{sessionResourceLabel(session)}</td>
                      <td><ChatContextBadge contextId={session.chat_context_id} contexts={chatContexts} /></td>
                      <td className="command-cell">
                        <strong>{session.name ?? session.command}</strong>
                        <span>{session.cwd}</span>
                      </td>
                      <td>{session.line_count}</td>
                      <td>{new Date(session.updated_at).toLocaleTimeString()}</td>
                      <td className="session-actions">
                        <Button disabled={!isRunningStatus(session.status)} onClick={(event) => { event.stopPropagation(); onTerminate(session.id); }} type="button">
                          <PauseCircle size={16} /> {tr("common.actions.stop")}
                        </Button>
                        <Button disabled={!isRunningStatus(session.status)} onClick={(event) => { event.stopPropagation(); onForceTerminate(session.id); }} type="button" variant="danger">
                          <Trash2 size={16} /> {tr("common.actions.kill")}
                        </Button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </TableFrame>
          {!isLoading && !errorMessage && filteredSessions.length > 0 ? (
            <div className="pager monitoring-pager">
              <span>{tr("common.rowsPerPage")}</span>
              <Button type="button">{rowsPerPage}</Button>
              <span className="spacer" />
              <span>{tr("common.range", { start: pageStart + 1, end: pageEnd, total: filteredSessions.length })}</span>
              <IconButton aria-label={tr("monitoring.previousSessionsPage")} disabled={safePage <= 1} onClick={() => setPage((current) => Math.max(1, current - 1))} type="button">
                <ChevronLeft size={16} />
              </IconButton>
              {Array.from({ length: totalPages }, (_, index) => index + 1).map((pageNumber) => (
                <Button className={`page ${pageNumber === safePage ? "active" : ""}`} key={pageNumber} onClick={() => setPage(pageNumber)} type="button">
                  {pageNumber}
                </Button>
              ))}
              <IconButton aria-label={tr("monitoring.nextSessionsPage")} disabled={safePage >= totalPages} onClick={() => setPage((current) => Math.min(totalPages, current + 1))} type="button">
                <ChevronRight size={16} />
              </IconButton>
            </div>
          ) : null}
        </div>
      </div>

      {selected ? (
      <div className="monitoring-output-panel terminal-output-panel">
        <div className="panel-heading session-heading">
          <div className="session-title-block">
            <strong>{selected ? selected.name ?? selected.command : tr("monitoring.sessionOutput")}</strong>
            {selected ? (
              <>
                <span className="muted">
                  {originLabel(selected.origin)} · {sessionResourceLabel(selected)}
                </span>
                <ChatContextBadge contextId={selected.chat_context_id} contexts={chatContexts} />
              </>
            ) : null}
          </div>
          {selected ? <StatusPill status={selected.status} /> : null}
        </div>
        {outputIsLoading ? (
          <DataNotice state="loading" title={tr("monitoring.loadingOutput")} />
        ) : outputErrorMessage ? (
          <DataNotice state="error" title={tr("monitoring.outputUnavailable")} description={outputErrorMessage} />
        ) : !output || output.lines.length === 0 ? (
          <DataNotice title={tr("monitoring.noOutput")} />
        ) : (
          <div className="session-output selectable">
            {output.lines.map((line) => (
              <div className={`output-line ${line.stream}`} key={line.line}>
                <span className="line-number">{line.line}</span>
                <span className="line-markers">
                  {line.auto_sent ? <span className="context-badge auto">{tr("monitoring.auto")}</span> : null}
                  {line.agent_requested ? <span className="context-badge requested">{tr("monitoring.agent")}</span> : null}
                </span>
                <code>{line.text}</code>
              </div>
            ))}
          </div>
        )}
        <div className="tool-history">
          <strong>{tr("monitoring.agentToolHistory")}</strong>
          {toolCalls.length === 0 ? (
            <span className="muted">{tr("monitoring.noToolCalls")}</span>
          ) : (
            toolCalls.map((call) => (
              <div className="tool-call-row" key={call.id}>
                <StatusPill status={call.status} />
                <span>{call.tool_name}</span>
                <ChatContextBadge contextId={call.chat_context_id} contexts={chatContexts} />
                <code>{JSON.stringify(call.arguments)}</code>
              </div>
            ))
          )}
        </div>
      </div>
      ) : null}

      <div className="file-changes-panel">
        <div className="panel-heading">
          <strong>{tr("monitoring.recentFileChanges")}</strong>
          <span className="muted">{tr("monitoring.changeCount", { count: filteredFileChanges.length })}</span>
        </div>
        {fileChangesIsLoading ? (
          <DataNotice state="loading" title={tr("monitoring.loadingChanges")} />
        ) : fileChangesErrorMessage ? (
          <DataNotice state="error" title={tr("monitoring.changesUnavailable")} description={fileChangesErrorMessage} />
        ) : filteredFileChanges.length === 0 ? (
          <DataNotice title={tr("monitoring.noChanges")} />
        ) : (
          <div className="file-change-list">
            {filteredFileChanges.map((change) => (
              <article className="file-change-card" key={change.id}>
                <header>
                  <div>
                    <strong>{change.path}</strong>
                    <span>{change.operation} · {change.origin}</span>
                    <ChatContextBadge contextId={change.chat_context_id} contexts={chatContexts} />
                  </div>
                  <div className="diff-stats" aria-label={tr("monitoring.diffStats", { path: change.path })}>
                    <span className="diff-added">+{change.added_lines}</span>
                    <span className="diff-removed">-{change.removed_lines}</span>
                    {change.truncated ? <span className="context-badge requested">{tr("monitoring.truncated")}</span> : null}
                    {change.suppressed ? <span className="context-badge auto">{tr("monitoring.suppressed")}</span> : null}
                  </div>
                </header>
                <FileDiffView change={change} />
              </article>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function ChatContextBadge({ contextId, contexts }: { contextId?: string | null; contexts: GatewayChatContextSummary[] }) {
  if (!contextId) {
    return <span className="context-badge chat unscoped">{tr("monitoring.unscopedBadge")}</span>;
  }
  const context = contexts.find((item) => item.context_id === contextId);
  const label = context?.chat_context ? "#" + context.chat_context : tr("monitoring.identifiedChat");
  return <span className="context-badge chat identified" title={context?.context_id}>{label}</span>;
}

function FileDiffView({ change }: { change: GatewayFileChange }) {
  const diff = change.diff_json;
  if (!diff || diff.suppressed) {
    return (
      <div className="diff-suppressed">
        {tr("monitoring.diffSuppressed", { reason: diff?.reason ? `: ${diff.reason}` : "." })}
      </div>
    );
  }
  if (!diff.hunks.length) {
    return <div className="diff-suppressed">{tr("monitoring.noVisibleChanges")}</div>;
  }
  return (
    <pre className="diff-view selectable" aria-label={tr("monitoring.diffFor", { path: change.path })}>
      {diff.hunks.map((hunk, hunkIndex) => (
        <div className="diff-hunk" key={`${change.id}-${hunkIndex}`}>
          <div className="diff-line diff-header">
            @@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@
          </div>
          {hunk.lines.map((line, lineIndex) => (
            <div className={`diff-line ${line.kind}`} key={`${hunkIndex}-${lineIndex}`}>
              <span className="diff-prefix">{diffPrefix(line.kind)}</span>
              <code>{line.text || " "}</code>
            </div>
          ))}
        </div>
      ))}
    </pre>
  );
}

function diffPrefix(kind: GatewayFileChangeDiffLine["kind"]) {
  if (kind === "insert") return "+";
  if (kind === "delete") return "-";
  return " ";
}

function originLabel(origin: string) {
  if (origin === "ssh") return tr("monitoring.origins.sshHost");
  if (origin === "thin_client") return tr("monitoring.origins.thinClient");
  if (origin === "docker") return tr("monitoring.origins.docker");
  if (origin === "server") return tr("monitoring.origins.server");
  return origin;
}

function originBadgeClass(origin: string) {
  if (origin === "ssh") return "ssh";
  if (origin === "thin_client") return "thin";
  if (origin === "docker") return "docker";
  return "server";
}

function sessionResourceLabel(session: GatewayCommandSession) {
  if (session.origin === "ssh") {
    const host = stringMeta(session, "host");
    const username = stringMeta(session, "username");
    if (host && username) return `${username}@${host}`;
    if (host) return host;
  }
  if (session.origin === "thin_client") {
    const hostname = stringMeta(session, "hostname");
    if (hostname) return hostname;
  }
  return session.resource_id ?? "—";
}

function stringMeta(session: GatewayCommandSession, key: string) {
  const value = session.meta?.[key];
  return typeof value === "string" && value ? value : null;
}

function isRunningStatus(status: string) {
  return status === "running" || status === "disconnecting";
}
