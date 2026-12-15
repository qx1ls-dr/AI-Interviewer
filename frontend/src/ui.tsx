import { useEffect, useRef } from "react";
import type { ReactNode } from "react";
import type { SurveyState } from "./api";

const icons = {
  logo: "M3 9v6m4-10v14m5-16v18m5-16v14m4-10v6",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  list: "M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01",
  plus: "M12 5v14M5 12h14",
  search: "M20 20l-4.2-4.2M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Z",
  back: "M19 12H5m7 7-7-7 7-7",
  next: "m9 18 6-6-6-6",
  chart: "M3 3v18h18M8 16v-3m5 3V9m5 7V5",
  copy: "M8 8h12v12H8zM16 4H4v12",
  close: "m6 6 12 12M18 6 6 18",
  logout: "M10 5H4v14h6m-2-7h13m-4-4 4 4-4 4",
  shield: "M12 22S4 18 4 11V5l8-3 8 3v6c0 7-8 11-8 11Zm-4-10 3 3 5-6",
  doc: "M6 3h9l4 4v14H6zM14 3v5h5M9 12h7m-7 4h7",
  spark: "M12 2c0 6 4 10 10 10-6 0-10 4-10 10 0-6-4-10-10-10 6 0 10-4 10-10Z",
  chat: "M4 5h16v12h-9l-5 4v-4H4zM8 9h8m-8 4h5",
  send: "m3 11 18-8-8 18-2-8-8-2Zm8 2L21 3",
  users: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2m20 0v-2a4 4 0 0 0-3-4m-6-7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Zm4-4a4 4 0 0 1 0 8",
  download: "M12 3v12m-5-5 5 5 5-5m-13 6v5h16v-5",
  clock: "M12 7v5l3 2m7-2a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z",
  check: "m4 12 5 5L20 6",
  link: "m10 13 4-4m-7 7-1 1a3 3 0 0 1-4-4l4-4a3 3 0 0 1 4 0m4 2a3 3 0 0 0 4 0l4-4a3 3 0 0 0-4-4l-1 1",
  qr: "M3 3h6v6H3zM15 3h6v6h-6zM3 15h6v6H3zM15 15h3v3h3v3m-6 0h.01M21 15h.01",
  trash: "M4 6h16M9 6V3h6v3m3 0-1 15H7L6 6m4 4v7m4-7v7",
  info: "M12 11v5m0-8h.01m10 4a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z",
} as const;

export function Icon({ name, size = 20 }: { name: keyof typeof icons; size?: number }) {
  return <svg aria-hidden="true" focusable="false" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={icons[name]} /></svg>;
}

export function Brand({ href }: { href?: string }) {
  const label = <><span className="brand-mark"><Icon name="logo" size={22} /></span><span>AI-интервьюер<small>Опросы и обратная связь</small></span></>;
  return href ? <a href={href} className="brand">{label}</a> : <div className="brand">{label}</div>;
}

export const stateLabels: Record<SurveyState, string> = {
  draft: "Черновик",
  published: "Сбор ответов",
  closed: "Сбор закрыт",
  analyzing: "Анализ",
  ready: "Готов анализ",
  archived: "Архив",
  error: "Ошибка анализа",
};

export function Status({ state }: { state: SurveyState }) {
  return <span className={"status status-" + state}>{stateLabels[state]}</span>;
}

export function Notice({ children, error = false }: { children: ReactNode; error?: boolean }) {
  return <div className={error ? "notice notice-error" : "notice"} role={error ? "alert" : "status"}><Icon name="info" size={19} /><div>{children}</div></div>;
}

export function Empty({ icon = "doc", title, children }: { icon?: keyof typeof icons; title: string; children?: ReactNode }) {
  return <div className="empty"><span className="feature-icon"><Icon name={icon} size={25} /></span><h2>{title}</h2>{children}</div>;
}

export function Back({ href, children }: { href: string; children: ReactNode }) {
  return <a className="back" href={href}><Icon name="back" size={17} />{children}</a>;
}

export function Dialog({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    const opener = document.activeElement;
    dialog?.showModal();
    return () => {
      dialog?.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);
  return <dialog ref={ref} aria-label={title} onCancel={(event) => { event.preventDefault(); onClose(); }}>
    <div className="dialog-head"><h2>{title}</h2><button className="button button-quiet icon-button" type="button" aria-label="Закрыть окно" onClick={onClose}><Icon name="close" /></button></div>
    {children}
  </dialog>;
}

export function formatDate(value: string) {
  const date = new Date(value);
  return new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short" }).format(date);
}

export async function copyText(value: string) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(value);
      return;
    } catch { /* Используем выделение, если браузер не разрешил доступ к буферу. */ }
  }
  const input = document.createElement("textarea");
  const active = document.activeElement;
  input.value = value;
  input.style.position = "fixed";
  input.style.left = "-9999px";
  (document.querySelector("dialog[open]") ?? document.body).append(input);
  try {
    input.select();
    if (!document.execCommand("copy")) throw new Error("Выделите ссылку и скопируйте её вручную.");
  } finally {
    input.remove();
    if (active instanceof HTMLElement) active.focus();
  }
}
