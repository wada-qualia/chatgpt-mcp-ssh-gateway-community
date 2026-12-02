import i18n from "@gateway/shared/i18n";

export function tr(key: string, options?: Record<string, unknown>): string {
  return String(i18n.t(key, options));
}
