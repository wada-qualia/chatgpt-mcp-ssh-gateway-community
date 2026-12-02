import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Activity, ArrowDownRight, ArrowUpRight, Hash, Layers3, RefreshCw } from 'lucide-react';
import {
  api,
  type McpUsageChat,
  type McpUsageDay,
  type McpUsageMetrics,
} from '@gateway/generated/client';
import i18n from '@gateway/shared/i18n';
import './mcpUsage.css';

const periods = [
  { days: 7, en: '7 days', ru: '7 дней' },
  { days: 30, en: '30 days', ru: '30 дней' },
  { days: 90, en: '90 days', ru: '90 дней' },
  { days: 0, en: 'All time', ru: 'Всё время' },
];

const strings = {
  en: {
    title: 'MCP token analytics',
    description: 'Estimated request and response traffic from Gateway tool calls, grouped by ChatGPT conversation when session metadata is available.',
    estimates: 'Heuristic estimates · not model billing or reasoning tokens',
    calls: 'Tool calls',
    tokens: 'Estimated tokens',
    input: 'Input tokens',
    output: 'Output tokens',
    unattributed: 'Without chat identity',
    chats: 'Conversations',
    tools: 'Tools',
    timeline: 'Daily usage',
    breakdown: 'Tool breakdown',
    everyChat: 'All conversations',
    chooseChat: 'Select a chat to filter the tool and daily breakdown.',
    noSessions: 'No attributed conversations in this period. Calls without supported session metadata still count toward the overall totals.',
    noData: 'No MCP usage was recorded for this period.',
    unavailable: 'Usage data could not be loaded.',
    retry: 'Refresh',
    identifier: 'Anonymous session',
    lastSeen: 'Last activity',
    errors: 'Errors',
    collection: 'MCP calls only',
    selected: 'Selected conversation',
  },
  ru: {
    title: 'Аналитика токенов MCP',
    description: 'Оценка входящего и исходящего трафика инструментов Gateway с группировкой по чатам при наличии метаданных сессии ChatGPT.',
    estimates: 'Эвристическая оценка · не биллинг модели и не reasoning tokens',
    calls: 'Вызовы инструментов',
    tokens: 'Оценка токенов',
    input: 'Входящие токены',
    output: 'Исходящие токены',
    unattributed: 'Без идентификатора чата',
    chats: 'Чаты',
    tools: 'Инструменты',
    timeline: 'Расход по дням',
    breakdown: 'Распределение по инструментам',
    everyChat: 'Все чаты',
    chooseChat: 'Выберите чат, чтобы отфильтровать инструменты и динамику.',
    noSessions: 'За этот период нет идентифицированных чатов. Вызовы без метаданных сессии остаются в общей статистике.',
    noData: 'За выбранный период нет данных о вызовах MCP.',
    unavailable: 'Не удалось загрузить статистику.',
    retry: 'Обновить',
    identifier: 'Анонимная сессия',
    lastSeen: 'Последняя активность',
    errors: 'Ошибки',
    collection: 'Только вызовы MCP',
    selected: 'Выбранный чат',
  },
};

function tokenNumber(value: number, locale: string): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(value);
}

function percent(part: number, total: number): number {
  return total > 0 ? Math.round((part / total) * 100) : 0;
}

function shortRef(value: string): string {
  return `${value.slice(0, 10)}…${value.slice(-6)}`;
}

function metric(
  title: string,
  value: number,
  locale: string,
  icon: typeof Hash,
  detail?: string,
) {
  const Icon = icon;
  return (
    <div className="mcp-usage-metric" key={title}>
      <span className="mcp-usage-metric-title"><Icon size={16} />{title}</span>
      <strong>{tokenNumber(value, locale)}</strong>
      {detail ? <small>{detail}</small> : null}
    </div>
  );
}

function dayBars(
  rows: McpUsageDay[],
  locale: string,
  empty: string,
) {
  if (rows.length === 0) return <p className="mcp-usage-muted">{empty}</p>;
  const chronological = [...rows].reverse();
  const maximum = Math.max(1, ...chronological.map((row) => row.total_tokens));
  return (
    <div className="mcp-usage-chart" role="img" aria-label={chronological.map((row) => `${row.day}: ${row.total_tokens}`).join(', ')}>
      {chronological.map((row) => (
        <div className="mcp-usage-chart-day" key={row.day} title={`${row.day}: ${tokenNumber(row.total_tokens, locale)}`}>
          <div className="mcp-usage-chart-bar" style={{ height: `${Math.max(5, percent(row.total_tokens, maximum))}%` }} />
          <span>{row.day.slice(5)}</span>
        </div>
      ))}
    </div>
  );
}

function listItem(
  row: McpUsageChat,
  selected: boolean,
  onClick: () => void,
  locale: string,
  labels: typeof strings.en,
) {
  return (
    <button
      type="button"
      key={row.chat_session_ref}
      className={`mcp-usage-chat ${selected ? 'is-selected' : ''}`}
      onClick={onClick}
      title={row.chat_session_ref}
      aria-pressed={selected}
    >
      <span className="mcp-usage-chat-text">
        <strong>{shortRef(row.chat_session_ref)}</strong>
        <small>{labels.lastSeen}: {new Date(row.last_seen_at).toLocaleString(locale)}</small>
      </span>
      <span className="mcp-usage-chat-stats">
        <strong>{tokenNumber(row.total_tokens, locale)}</strong>
        <small>{row.calls} {labels.calls.toLowerCase()}</small>
      </span>
    </button>
  );
}

export function McpUsagePage() {
  const locale = i18n.language.startsWith('ru') ? 'ru' : 'en';
  const labels = strings[locale];
  const [period, setPeriod] = useState(30);
  const [selectedSession, setSelectedSession] = useState<string | null>(null);
  const since = useMemo(
    () => (period === 0 ? undefined : new Date(Date.now() - period * 86_400_000).toISOString()),
    [period],
  );
  const summary = useQuery({
    queryKey: ['mcpUsageSummary', since],
    queryFn: () => api.mcpUsageSummary(since),
  });
  const chats = useQuery({
    queryKey: ['mcpUsageChats', since],
    queryFn: () => api.mcpUsageChats(since),
  });
  const tools = useQuery({
    queryKey: ['mcpUsageTools', since, selectedSession],
    queryFn: () => api.mcpUsageTools(since, selectedSession ?? undefined),
  });
  const daily = useQuery({
    queryKey: ['mcpUsageDaily', since, selectedSession],
    queryFn: () => api.mcpUsageDaily(since, selectedSession ?? undefined),
  });
  const isLoading = summary.isPending || chats.isPending || tools.isPending || daily.isPending;
  const hasError = summary.isError || chats.isError || tools.isError || daily.isError;
  const selection = chats.data?.items.find((item) => item.chat_session_ref === selectedSession);
  const total = (selectedSession && selection ? selection.total_tokens : summary.data?.total_tokens) ?? 0;
  const byTool = tools.data?.items ?? [];
  const totalToolTokens = byTool.reduce((sum, item) => sum + item.total_tokens, 0);

  const refresh = () => {
    void Promise.all([summary.refetch(), chats.refetch(), tools.refetch(), daily.refetch()]);
  };

  return (
    <div className="mcp-usage">
      <header className="mcp-usage-header">
        <div>
          <span className="mcp-usage-eyebrow"><Activity size={14} /> {labels.collection}</span>
          <h1>{labels.title}</h1>
          <p>{labels.description}</p>
        </div>
        <div className="mcp-usage-actions">
          <div className="mcp-usage-period" role="group" aria-label="Reporting period">
            {periods.map((choice) => (
              <button key={choice.days} type="button" className={choice.days === period ? 'is-active' : ''} onClick={() => { setPeriod(choice.days); setSelectedSession(null); }}>
                {choice[locale]}
              </button>
            ))}
          </div>
          <button type="button" className="mcp-usage-refresh" onClick={refresh} aria-label={labels.retry} title={labels.retry}><RefreshCw size={17} /></button>
        </div>
      </header>
      <p className="mcp-usage-disclaimer">{labels.estimates}</p>
      {hasError ? <div role="alert" className="mcp-usage-error">{labels.unavailable}</div> : null}
      <div className="mcp-usage-metrics">
        {metric(labels.tokens, summary.data?.total_tokens ?? 0, locale, Layers3)}
        {metric(labels.calls, summary.data?.calls ?? 0, locale, Activity)}
        {metric(labels.input, summary.data?.input_tokens ?? 0, locale, ArrowDownRight)}
        {metric(labels.output, summary.data?.output_tokens ?? 0, locale, ArrowUpRight)}
        {metric(labels.unattributed, summary.data?.unattributed_calls ?? 0, locale, Hash, `${percent(summary.data?.unattributed_calls ?? 0, summary.data?.calls ?? 0)}% ${labels.calls.toLowerCase()}`)}
      </div>
      <div className="mcp-usage-body">
        <section className="mcp-usage-panel">
          <div className="mcp-usage-panel-heading"><h2>{labels.chats}</h2><span>{chats.data?.items.length ?? 0}</span></div>
          <button type="button" className={`mcp-usage-chat mcp-usage-all ${selectedSession === null ? 'is-selected' : ''}`} onClick={() => setSelectedSession(null)} aria-pressed={selectedSession === null}>
            <strong>{labels.everyChat}</strong><strong>{tokenNumber(summary.data?.total_tokens ?? 0, locale)}</strong>
          </button>
          <div className="mcp-usage-chat-list">
            {(chats.data?.items ?? []).map((chat) => listItem(chat, chat.chat_session_ref === selectedSession, () => setSelectedSession(chat.chat_session_ref), locale, labels))}
            {!isLoading && chats.data?.items.length === 0 ? <p className="mcp-usage-muted">{summary.data?.calls ? labels.noSessions : labels.noData}</p> : null}
          </div>
        </section>
        <div className="mcp-usage-right">
          <section className="mcp-usage-panel">
            <div className="mcp-usage-panel-heading">
              <h2>{labels.timeline}</h2>
              <span>{tokenNumber(total, locale)}</span>
            </div>
            {dayBars(daily.data?.items ?? [], locale, isLoading ? '…' : labels.noData)}
          </section>
          <section className="mcp-usage-panel">
            <div className="mcp-usage-panel-heading"><h2>{labels.breakdown}</h2><span>{byTool.length} {labels.tools.toLowerCase()}</span></div>
            {byTool.length === 0 && !isLoading ? <p className="mcp-usage-muted">{labels.noData}</p> : null}
            <div className="mcp-usage-tools">
              {byTool.map((tool) => (
                <div className="mcp-usage-tool" key={tool.tool_name}>
                  <div className="mcp-usage-tool-head">
                    <strong title={tool.tool_name}>{tool.tool_name}</strong>
                    <span>{tokenNumber(tool.total_tokens, locale)} · {tool.calls} {labels.calls.toLowerCase()}{tool.errors ? ` · ${tool.errors} ${labels.errors.toLowerCase()}` : ''}</span>
                  </div>
                  <div className="mcp-usage-tool-track"><div style={{ width: `${percent(tool.total_tokens, Math.max(totalToolTokens, 1))}%` }} /></div>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
