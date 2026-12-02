import { LoaderCircle, Server } from "lucide-react";

export function TableNoticeRow({
  colSpan,
  description,
  state = "empty",
  title,
}: {
  colSpan: number;
  description?: string;
  state?: "empty" | "error" | "loading";
  title: string;
}) {
  return (
    <tr className="notice-row">
      <td colSpan={colSpan}>
        <DataNotice
          compact
          description={description}
          state={state}
          title={title}
        />
      </td>
    </tr>
  );
}

export function DataNotice({
  compact = false,
  description,
  state = "empty",
  title,
}: {
  compact?: boolean;
  description?: string;
  state?: "empty" | "error" | "loading";
  title: string;
}) {
  return (
    <div
      className={`data-notice ${compact ? "compact" : ""} ${state}`}
      role={state === "error" ? "alert" : "status"}
    >
      {state === "loading" ? (
        <LoaderCircle className="notice-spinner" size={22} />
      ) : (
        <Server size={22} />
      )}
      <strong>{title}</strong>
      {description ? <span>{description}</span> : null}
    </div>
  );
}
